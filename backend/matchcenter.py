"""Tournament match center.

One CricHeroes tournament id becomes the JSON a Match Center page needs:
tournament details, stats, batting/bowling/fielding leaderboards, the points
table, the squads, and the match list with full scorecards.

The assembled payload is cached and rebuilt every MATCHCENTER_REFRESH_SECONDS
(default 5 minutes). Completed scorecards are kept for a day so a refresh
only re-fetches matches that are still live.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

REFRESH_SECONDS_DEFAULT = 300
TERMINAL_SCORECARD_TTL = 24 * 60 * 60
WATCH_TTL = 6 * 60 * 60
MAX_SCORECARDS = 200
SCORECARD_WORKERS = 5
MAX_PAGES = 40
SCORECARD_MODES = ("all", "live", "none")

Client = Callable[[str], dict]
ScorecardLoader = Callable[[str], dict]


class MatchCenterError(Exception):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


# tournament_id -> (monotonic built_at, wall-clock UTC, body without meta)
_center_cache: dict[str, tuple[float, datetime, dict]] = {}
# match_id -> (monotonic fetched_at, scorecard) for matches that can no longer change
_terminal_cards: dict[str, tuple[float, dict]] = {}
# tournament_id -> monotonic time it was last requested by a caller
_watched: dict[str, float] = {}
_locks: dict[str, asyncio.Lock] = {}
_refresh_task: Optional[asyncio.Task] = None


def refresh_seconds() -> int:
    raw = os.environ.get("MATCHCENTER_REFRESH_SECONDS", str(REFRESH_SECONDS_DEFAULT))
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        return REFRESH_SECONDS_DEFAULT
    if seconds < 1:
        return REFRESH_SECONDS_DEFAULT
    return seconds


def clear_caches() -> None:
    _center_cache.clear()
    _terminal_cards.clear()
    _watched.clear()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _num(value, *, integer: bool = False):
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return int(number) if integer else number


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def match_status(raw: dict) -> str:
    """Map a CricHeroes match row onto live / upcoming / completed / abandoned."""
    status = _text(raw.get("status")).lower().replace("_", " ")
    result = _text(raw.get("match_result")).lower()
    if status in {"live", "ongoing", "inprogress", "in progress", "inplay", "in play"}:
        return "live"
    if "abandon" in status or "abandon" in result or result in {"no result", "no_result", "washed out"}:
        return "abandoned"
    if status in {"upcoming", "scheduled", "future", "pending", "not started", "notstarted"}:
        return "upcoming"
    if status in {"past", "completed", "complete", "finished", "result", "ended"}:
        return "completed"
    if result in {"resulted", "tie", "tied"} or raw.get("winning_team") or raw.get("team_a_summary"):
        return "completed"
    return "upcoming"


def _default_client(path: str) -> dict:
    from cricheroes_client import CricHeroesError, cricheroes_get

    try:
        return cricheroes_get(path, require_proxy=False)
    except CricHeroesError as e:
        raise MatchCenterError(str(e), status_code=422) from e


def _default_scorecard(match_id: str) -> dict:
    from scrapers import fetch_cricheroes_scorecard

    return fetch_cricheroes_scorecard(match_id)


def _get(client: Client, path: str, *, required: bool, warnings: list, label: str) -> dict:
    try:
        body = client(path)
    except MatchCenterError:
        if required:
            raise
        warnings.append(f"{label} could not be loaded.")
        return {}
    except Exception as e:
        if required:
            raise MatchCenterError(f"{label} failed: {e}") from e
        warnings.append(f"{label} could not be loaded.")
        logger.info("match center optional fetch failed for %s: %s", label, e)
        return {}
    if not isinstance(body, dict) or not body.get("status"):
        err = ""
        if isinstance(body, dict):
            err = _text((body.get("error") or {}).get("message"))
        message = err or f"{label} was not available."
        if required:
            raise MatchCenterError(message)
        warnings.append(message)
        return {}
    return body


def _collect(client: Client, path: str, *, required: bool, warnings: list, label: str) -> list:
    rows: list = []
    seen: set = set()
    current = path
    for page in range(MAX_PAGES):
        body = _get(client, current, required=required and page == 0, warnings=warnings, label=label)
        if not body:
            break
        batch = body.get("data")
        if isinstance(batch, dict):
            batch = batch.get("data") or batch.get("matches") or []
        if not isinstance(batch, list) or not batch:
            break
        added = 0
        for item in batch:
            if not isinstance(item, dict):
                continue
            key = item.get("match_id") or item.get("player_id") or item.get("team_id")
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            rows.append(item)
            added += 1
        nxt = ""
        page_info = body.get("page")
        if isinstance(page_info, dict):
            nxt = _text(page_info.get("next"))
        if not nxt or added == 0:
            break
        current = nxt if nxt.startswith("/") else "/" + nxt.lstrip("/")
    return rows


def _tournament(data: dict, team_count: int, match_count: int) -> dict:
    logo = _text(data.get("tournament_logo")) or _text(data.get("logo"))
    return {
        "id": str(data.get("tournament_id") or ""),
        "name": _text(data.get("name")),
        "from_date": data.get("from_date") or None,
        "to_date": data.get("to_date") or None,
        "ball_type": _text(data.get("ball_type")),
        "city": _text(data.get("city_name")),
        "about": _text(data.get("about_us")),
        "category": _text(data.get("tournament_category")),
        "logo": logo,
        "cover": _text(data.get("tournament_cover")),
        "teams": team_count,
        "matches": match_count,
    }


def _players(raw_players) -> list:
    players = []
    if not isinstance(raw_players, list):
        return players
    for player in raw_players:
        if not isinstance(player, dict):
            continue
        name = _text(player.get("player_name") or player.get("name"))
        player_id = player.get("player_id")
        if not name and not player_id:
            continue
        players.append({
            "player_id": str(player_id or ""),
            "name": name,
            "profile_photo": _text(player.get("profile_photo")),
        })
    return players


def _teams(squad_payload: dict, list_payload: dict) -> list:
    logos: dict[str, str] = {}
    cities: dict[str, str] = {}
    listed = list_payload.get("data") if isinstance(list_payload, dict) else None
    if isinstance(listed, list):
        for team in listed:
            if not isinstance(team, dict):
                continue
            tid = str(team.get("team_id") or "")
            if not tid:
                continue
            logos[tid] = _text(team.get("logo") or team.get("team_logo"))
            cities[tid] = _text(team.get("city_name"))

    squads = squad_payload.get("data") if isinstance(squad_payload, dict) else None
    teams = []
    seen: set[str] = set()
    if isinstance(squads, list):
        for team in squads:
            if not isinstance(team, dict):
                continue
            tid = str(team.get("team_id") or "")
            seen.add(tid)
            teams.append({
                "team_id": tid,
                "name": _text(team.get("team_name") or team.get("name")),
                "logo": _text(team.get("team_logo") or team.get("logo")) or logos.get(tid, ""),
                "city": cities.get(tid, ""),
                "players": _players(team.get("players")),
            })
    if isinstance(listed, list):
        for team in listed:
            if not isinstance(team, dict):
                continue
            tid = str(team.get("team_id") or "")
            if not tid or tid in seen:
                continue
            teams.append({
                "team_id": tid,
                "name": _text(team.get("team_name") or team.get("name")),
                "logo": logos.get(tid, ""),
                "city": cities.get(tid, ""),
                "players": [],
            })
    teams.sort(key=lambda t: t["name"].lower())
    return teams


def _batting_row(row: dict) -> dict:
    return {
        "rank": _num(row.get("rank"), integer=True),
        "player_id": str(row.get("player_id") or ""),
        "name": _text(row.get("name")),
        "profile_photo": _text(row.get("profile_photo")),
        "team_id": str(row.get("team_id") or ""),
        "team_name": _text(row.get("team_name")),
        "matches": _num(row.get("total_match"), integer=True),
        "innings": _num(row.get("innings"), integer=True),
        "runs": _num(row.get("total_runs"), integer=True),
        "balls": _num(row.get("ball_faced"), integer=True),
        "highest": _num(row.get("highest_run"), integer=True),
        "highest_not_out": _text(row.get("highest_run_with_not_out")) == "*",
        "not_outs": _num(row.get("not_out"), integer=True),
        "average": _num(row.get("average")),
        "strike_rate": _num(row.get("strike_rate")),
        "fours": _num(row.get("4s"), integer=True),
        "sixes": _num(row.get("6s"), integer=True),
        "fifties": _num(row.get("50s"), integer=True),
        "hundreds": _num(row.get("100s"), integer=True),
        "batting_hand": _text(row.get("batting_hand")),
    }


def _bowling_row(row: dict) -> dict:
    return {
        "rank": _num(row.get("rank"), integer=True),
        "player_id": str(row.get("player_id") or ""),
        "name": _text(row.get("name")),
        "profile_photo": _text(row.get("profile_photo")),
        "team_id": str(row.get("team_id") or ""),
        "team_name": _text(row.get("team_name")),
        "matches": _num(row.get("total_match"), integer=True),
        "innings": _num(row.get("innings"), integer=True),
        "wickets": _num(row.get("total_wickets"), integer=True),
        "runs": _num(row.get("runs"), integer=True),
        "overs": _text(row.get("overs")),
        "balls": _num(row.get("balls"), integer=True),
        "maidens": _num(row.get("maidens"), integer=True),
        "economy": _num(row.get("economy")),
        "average": _num(row.get("avg")),
        "strike_rate": _num(row.get("SR")),
        "best": _num(row.get("highest_wicket"), integer=True),
        "dot_balls": _num(row.get("dot_balls"), integer=True),
        "bowling_style": _text(row.get("bowling_style")),
    }


def _fielding_row(row: dict) -> dict:
    return {
        "rank": _num(row.get("rank"), integer=True),
        "player_id": str(row.get("player_id") or ""),
        "name": _text(row.get("name")),
        "profile_photo": _text(row.get("profile_photo")),
        "team_id": str(row.get("team_id") or ""),
        "team_name": _text(row.get("team_name")),
        "matches": _num(row.get("total_match"), integer=True),
        "catches": _num(row.get("catches"), integer=True),
        "caught_behind": _num(row.get("caught_behind"), integer=True),
        "caught_and_bowled": _num(row.get("caught_and_bowl"), integer=True),
        "run_outs": _num(row.get("run_outs"), integer=True),
        "assist_run_outs": _num(row.get("assist_run_outs"), integer=True),
        "stumpings": _num(row.get("stumpings"), integer=True),
        "dismissals": _num(row.get("total_dismissal"), integer=True),
    }


def _highlight(row: Optional[dict], fields: tuple) -> Optional[dict]:
    if not row:
        return None
    return {key: row.get(key) for key in fields}


def _stats(teams: list, matches: list, batting: list, bowling: list, fielding: list) -> dict:
    def count(status: str) -> int:
        return sum(1 for match in matches if match["status"] == status)

    by_highest = [row for row in batting if row.get("highest") is not None]
    best_score = max(by_highest, key=lambda row: row["highest"]) if by_highest else None
    by_best = [row for row in bowling if row.get("best") is not None]
    best_bowling = max(by_best, key=lambda row: (row["best"], -(row.get("economy") or 0))) if by_best else None
    bat_fields = ("player_id", "name", "team_name", "runs", "highest", "average", "strike_rate")
    bowl_fields = ("player_id", "name", "team_name", "wickets", "overs", "economy", "best", "average")
    field_fields = ("player_id", "name", "team_name", "dismissals", "catches", "run_outs", "stumpings")
    return {
        "teams": len(teams),
        "matches": {
            "total": len(matches),
            "live": count("live"),
            "upcoming": count("upcoming"),
            "completed": count("completed"),
            "abandoned": count("abandoned"),
        },
        "most_runs": _highlight(batting[0] if batting else None, bat_fields),
        "highest_score": _highlight(best_score, bat_fields),
        "most_wickets": _highlight(bowling[0] if bowling else None, bowl_fields),
        "best_bowling": _highlight(best_bowling, bowl_fields),
        "most_dismissals": _highlight(fielding[0] if fielding else None, field_fields),
    }


def _points_table(payload: dict, logos: dict) -> list:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    groups: list = []
    index: dict = {}
    for block in data:
        if not isinstance(block, dict):
            continue
        rows = block.get("standing") if isinstance(block.get("standing"), list) else None
        if rows is None and block.get("team_name"):
            rows = [block]
        for row in rows or []:
            if not isinstance(row, dict) or not (row.get("team_name") or row.get("team_id")):
                continue
            group_name = _text(row.get("group") or block.get("group")) or "Standings"
            round_name = _text(row.get("round_name")) or None
            key = (group_name, round_name or "", row.get("group_id"))
            bucket = index.get(key)
            if bucket is None:
                bucket = {"group": group_name, "round": round_name, "teams": []}
                index[key] = bucket
                groups.append(bucket)
            team_id = str(row.get("team_id") or "")
            bucket["teams"].append({
                "position": len(bucket["teams"]) + 1,
                "team_id": team_id,
                "team_name": _text(row.get("team_name")),
                "logo": logos.get(team_id, ""),
                "played": _num(row.get("matches"), integer=True),
                "won": _num(row.get("won"), integer=True),
                "lost": _num(row.get("lost"), integer=True),
                "tied": _num(row.get("tied"), integer=True),
                "drawn": _num(row.get("drawn"), integer=True),
                "no_result": _num(row.get("no_result"), integer=True),
                "points": _num(row.get("points"), integer=True),
                "net_rr": _num(row.get("net_rr")),
                "win_percentage": _num(row.get("win_per")),
                "for": _text(row.get("for")),
                "against": _text(row.get("against")),
                "last_five": _text(row.get("last_5")),
            })
    return groups


def _side(raw: dict, prefix: str) -> dict:
    innings = raw.get(f"{prefix}_innings") or []
    first = innings[0] if isinstance(innings, list) and innings and isinstance(innings[0], dict) else {}
    summary = first.get("summary") if isinstance(first.get("summary"), dict) else {}
    return {
        "team_id": str(raw.get(f"{prefix}_id") or ""),
        "name": _text(raw.get(prefix) if isinstance(raw.get(prefix), str) else raw.get(f"{prefix}_name")),
        "logo": _text(raw.get(f"{prefix}_logo")),
        "score": _text(raw.get(f"{prefix}_summary") or summary.get("score")),
        "overs": _text(first.get("overs_played")),
        "run_rate": _text(summary.get("rr")),
    }


def _match_result(raw: dict) -> str:
    summary = raw.get("match_summary")
    if isinstance(summary, dict) and _text(summary.get("summary")):
        return _text(summary.get("summary"))
    winner = _text(raw.get("winning_team"))
    margin = _text(raw.get("win_by"))
    if winner and margin:
        return f"{winner} won by {margin}"
    return _text(raw.get("match_result"))


def _match_row(raw: dict) -> dict:
    status = match_status(raw)
    match_id = str(raw.get("match_id") or "")
    return {
        "match_id": match_id,
        "status": status,
        "round": _text(raw.get("tournament_round_name")) or None,
        "start_time": raw.get("match_start_time") or None,
        "end_time": raw.get("match_end_time") or None,
        "overs": _num(raw.get("overs"), integer=True),
        "ball_type": _text(raw.get("ball_type")),
        "venue": _text(raw.get("ground_name")),
        "city": _text(raw.get("city_name")),
        "toss": _text(raw.get("toss_details")),
        "result": _match_result(raw),
        "win_by": _text(raw.get("win_by")),
        "is_super_over": bool(raw.get("is_super_over")),
        "team_a": _side(raw, "team_a"),
        "team_b": _side(raw, "team_b"),
        "scorecard_url": f"https://cricheroes.com/scorecard/{match_id}/individual/match/live" if match_id else "",
        "scorecard": None,
    }


def _scorecard_targets(matches: list) -> list:
    live = [match for match in matches if match["status"] == "live" and match["match_id"]]
    done = [match for match in matches if match["status"] in {"completed", "abandoned"} and match["match_id"]]
    done.sort(key=lambda match: match.get("start_time") or "", reverse=True)
    return (live + done)[:MAX_SCORECARDS]


def _attach_scorecards(matches: list, loader: ScorecardLoader, warnings: list, terminal_cache: dict) -> None:
    wanted = _scorecard_targets(matches)
    eligible = [
        match for match in matches
        if match["status"] in {"live", "completed", "abandoned"} and match["match_id"]
    ]
    if len(eligible) > len(wanted):
        warnings.append(
            f"Full scorecards are limited to {MAX_SCORECARDS} matches per refresh. "
            "Every match is still listed with its summary score."
        )

    def load(match: dict):
        match_id = match["match_id"]
        status = match["status"]
        if status in {"completed", "abandoned"}:
            cached = terminal_cache.get(match_id)
            if cached and (time.monotonic() - cached[0]) < TERMINAL_SCORECARD_TTL:
                return match_id, cached[1], None
        try:
            card = loader(match_id)
        except Exception as e:
            logger.info("scorecard failed for match %s: %s", match_id, e)
            return match_id, None, str(e)
        if not isinstance(card, dict):
            return match_id, None, "Scorecard response was empty."
        if status in {"completed", "abandoned"}:
            terminal_cache[match_id] = (time.monotonic(), card)
        return match_id, card, None

    loaded: dict[str, tuple] = {}
    if wanted:
        workers = min(SCORECARD_WORKERS, len(wanted))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for match_id, card, error in pool.map(load, wanted):
                loaded[match_id] = (card, error)
    for match in matches:
        card, error = loaded.get(match["match_id"], (None, None))
        match["scorecard"] = card
        if error:
            match["scorecard_error"] = error


def assemble_match_center(
    tournament_id: str,
    *,
    client: Optional[Client] = None,
    scorecard_loader: Optional[ScorecardLoader] = None,
    include_scorecards: str = "all",
    terminal_cache: Optional[dict] = None,
) -> dict:
    """Build a match-center payload. Does not read or write the response cache."""
    if include_scorecards not in SCORECARD_MODES:
        raise MatchCenterError(
            "include_scorecards must be one of: all, live, none",
            status_code=400,
        )
    client = client or _default_client
    scorecard_loader = scorecard_loader or _default_scorecard
    cache = _terminal_cards if terminal_cache is None else terminal_cache
    warnings: list = []

    detail_body = _get(
        client,
        f"/tournament/get-tournament-detail/{tournament_id}",
        required=True,
        warnings=warnings,
        label="Tournament",
    )
    detail = detail_body.get("data")
    if not isinstance(detail, dict):
        raise MatchCenterError("Tournament details were empty.")

    standing_body = _get(
        client,
        f"/tournament/get-tournament-standing/{tournament_id}",
        required=False,
        warnings=warnings,
        label="Points table",
    )
    squad_body = _get(
        client,
        f"/tournament/get-tournament-teams-and-players/{tournament_id}",
        required=False,
        warnings=warnings,
        label="Squads",
    )
    team_body = _get(
        client,
        f"/tournament/get-tournament-teams/{tournament_id}",
        required=False,
        warnings=warnings,
        label="Teams",
    )
    raw_matches = _collect(
        client,
        f"/match/get-tournament-matches/-1/-1/-1?tournamentid={tournament_id}&pagesize=50&pageno=1",
        required=True,
        warnings=warnings,
        label="Match list",
    )
    batting = [
        _batting_row(row) for row in _collect(
            client,
            f"/leaderboard/get-batting-leaderboard?tournamentId={tournament_id}&pagesize=100&pageno=1",
            required=False,
            warnings=warnings,
            label="Batting leaderboard",
        )
    ]
    bowling = [
        _bowling_row(row) for row in _collect(
            client,
            f"/leaderboard/get-bowling-leaderboard?tournamentId={tournament_id}&pagesize=100&pageno=1",
            required=False,
            warnings=warnings,
            label="Bowling leaderboard",
        )
    ]
    fielding = [
        _fielding_row(row) for row in _collect(
            client,
            f"/leaderboard/get-fielding-leaderboard?tournamentId={tournament_id}&pagesize=100&pageno=1",
            required=False,
            warnings=warnings,
            label="Fielding leaderboard",
        )
    ]

    teams = _teams(squad_body, team_body)
    logos = {team["team_id"]: team["logo"] for team in teams}
    matches = [_match_row(row) for row in raw_matches if row.get("match_id")]
    if include_scorecards == "live":
        _attach_scorecards(
            [match for match in matches if match["status"] == "live"],
            scorecard_loader,
            warnings,
            cache,
        )
    elif include_scorecards == "all":
        _attach_scorecards(matches, scorecard_loader, warnings, cache)

    body = {
        "source": "cricheroes",
        "tournament_id": str(tournament_id),
        "tournament": _tournament(detail, len(teams), len(matches)),
        "stats": _stats(teams, matches, batting, bowling, fielding),
        "leaderboard": {
            "batting": batting,
            "bowling": bowling,
            "fielding": fielding,
        },
        "points_table": _points_table(standing_body, logos),
        "teams": teams,
        "matches": matches,
        "warnings": warnings,
    }
    return body


def _present(body: dict, include_scorecards: str) -> dict:
    """Copy the cached body and drop scorecards the caller did not ask for."""
    out = {key: value for key, value in body.items() if key != "matches"}
    matches = []
    for match in body.get("matches") or []:
        if include_scorecards == "all":
            matches.append(match)
            continue
        if include_scorecards == "live" and match.get("status") == "live":
            matches.append(match)
            continue
        slim = dict(match)
        slim["scorecard"] = None
        slim.pop("scorecard_error", None)
        matches.append(slim)
    out["matches"] = matches
    return out


def _with_meta(body: dict, *, built_at: datetime, cache_hit: bool, include_scorecards: str) -> dict:
    interval = refresh_seconds()
    age = max(0, int((_now() - built_at).total_seconds()))
    presented = _present(body, include_scorecards)
    presented["meta"] = {
        "refreshed_at": built_at.isoformat(),
        "refresh_interval_seconds": interval,
        "next_refresh_at": (built_at + timedelta(seconds=interval)).isoformat(),
        "age_seconds": age,
        "cache_hit": cache_hit,
        "include_scorecards": include_scorecards,
        "poll_every_seconds": interval,
    }
    return presented


async def _lock_for(tournament_id: str) -> asyncio.Lock:
    lock = _locks.get(tournament_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[tournament_id] = lock
    return lock


async def get_cached_match_center(
    tournament_id: str,
    *,
    include_scorecards: str = "all",
    force: bool = False,
    touch: bool = True,
    client: Optional[Client] = None,
    scorecard_loader: Optional[ScorecardLoader] = None,
) -> dict:
    """Return the match center, rebuilding it when the 5-minute cache is stale."""
    if include_scorecards not in SCORECARD_MODES:
        raise MatchCenterError(
            "include_scorecards must be one of: all, live, none",
            status_code=400,
        )
    if touch:
        _watched[str(tournament_id)] = time.monotonic()
    lock = await _lock_for(str(tournament_id))
    async with lock:
        cached = _center_cache.get(str(tournament_id))
        fresh = (
            cached is not None
            and not force
            and (_now() - cached[1]).total_seconds() < refresh_seconds()
        )
        if fresh:
            return _with_meta(
                cached[2],
                built_at=cached[1],
                cache_hit=True,
                include_scorecards=include_scorecards,
            )
        body = await asyncio.to_thread(
            assemble_match_center,
            str(tournament_id),
            client=client,
            scorecard_loader=scorecard_loader,
            include_scorecards="all",
        )
        built_at = _now()
        _center_cache[str(tournament_id)] = (time.monotonic(), built_at, body)
        return _with_meta(
            body,
            built_at=built_at,
            cache_hit=False,
            include_scorecards=include_scorecards,
        )


def start_refresh_loop() -> None:
    """Refresh tournaments a caller has asked for, every refresh interval."""
    global _refresh_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _refresh_task is not None and not _refresh_task.done():
        return

    async def _loop():
        while True:
            await asyncio.sleep(refresh_seconds())
            now = time.monotonic()
            stale = [tid for tid, seen in list(_watched.items()) if now - seen >= WATCH_TTL]
            for tid in stale:
                _watched.pop(tid, None)
                _center_cache.pop(tid, None)
            for tid in list(_watched):
                try:
                    await get_cached_match_center(tid, force=True, touch=False)
                except Exception:
                    logger.exception("match center refresh failed for tournament %s", tid)

    _refresh_task = loop.create_task(_loop())
