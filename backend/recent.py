"""Leather-ball performance for one player between 01/03/2025 and 01/01/2027.

Career totals stay on the existing player payload. This module adds the same
kind of batting, bowling, fielding, and captain figures for leather matches
inside that window. Match dates are compared in Asia/Kolkata.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

Client = Callable[[str], dict]

RANGE_START = date(2025, 3, 1)
RANGE_END = date(2027, 1, 1)
IST = timezone(timedelta(hours=5, minutes=30))
RECENT_CACHE_DEFAULT = 1800
SCORECARD_CACHE_SECONDS = 6 * 60 * 60
SCORECARD_WORKERS = 8
MAX_MATCH_PAGES = 40

_recent_memory: dict[str, tuple[float, dict]] = {}


def recent_cache_seconds() -> int:
    raw = os.environ.get("PLAYER_RECENT_CACHE_SECONDS", str(RECENT_CACHE_DEFAULT))
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        return RECENT_CACHE_DEFAULT
    if seconds < 1:
        return RECENT_CACHE_DEFAULT
    return seconds


def recent_dir() -> Path:
    from players import store_dir

    return store_dir().parent / "player_recent"


def scorecard_dir() -> Path:
    from players import store_dir

    return store_dir().parent / "scorecards"


def clear_recent_store() -> None:
    _recent_memory.clear()


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _round(value: Optional[float], digits: int = 2) -> Optional[float]:
    if value is None:
        return None
    return round(value, digits)


def _read_json(path: Path) -> Optional[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        logger.info("could not store %s: %s", path.name, e)


def _age_seconds(fetched_at: str) -> Optional[float]:
    try:
        fetched = datetime.fromisoformat(str(fetched_at or ""))
    except ValueError:
        return None
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - fetched).total_seconds()


def _client_payload(client: Client, path: str, label: str) -> dict:
    from players import PlayerError

    try:
        body = client(path)
    except PlayerError:
        raise
    except Exception as e:
        raise PlayerError(f"{label} failed: {e}") from e
    if not isinstance(body, dict) or not body.get("status"):
        err = ""
        if isinstance(body, dict):
            err = _text((body.get("error") or {}).get("message"))
        raise PlayerError(err or f"{label} was not available.")
    return body


def _match_date(match: dict) -> Optional[date]:
    raw = _text(match.get("match_start_time"))
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(IST).date()


def _next_path(next_page: str) -> str:
    text = _text(next_page)
    marker = "/api/v1"
    if marker in text:
        return text.split(marker, 1)[1]
    return text


def leather_matches_in_range(player_id: str, client: Client) -> list[dict]:
    """Leather matches from 01/03/2025 through 01/01/2027, newest first."""
    selected = []
    seen = set()
    path = f"/player/get-player-match/{player_id}?pagesize=50&pageno=1"
    for _ in range(MAX_MATCH_PAGES):
        payload = _client_payload(client, path, "Player matches")
        rows = payload.get("data") or []
        if not isinstance(rows, list) or not rows:
            break
        reached_older = False
        new_ids = 0
        for match in rows:
            if not isinstance(match, dict):
                continue
            match_id = match.get("match_id")
            if match_id in seen:
                continue
            if match_id:
                seen.add(match_id)
                new_ids += 1
            match_day = _match_date(match)
            if match_day is None:
                continue
            if match_day < RANGE_START:
                reached_older = True
                continue
            if match_day > RANGE_END:
                continue
            if _text(match.get("ball_type")).upper() != "LEATHER":
                continue
            selected.append(
                {
                    "match_id": match_id,
                    "winning_team_id": match.get("winning_team_id"),
                    "match_start_time": match.get("match_start_time"),
                    "status": match.get("status"),
                }
            )
        next_page = (payload.get("page") or {}).get("next")
        # Repeating page 1 means the datetime cursor was dropped.
        if reached_older or not next_page or new_ids == 0:
            break
        path = _next_path(str(next_page))
    return selected


def _scorecard(match_id, client: Client, status: str = "") -> dict:
    path = scorecard_dir() / f"{match_id}.json"
    cached = _read_json(path)
    if cached and isinstance(cached.get("data"), dict):
        age = _age_seconds(str(cached.get("fetched_at") or ""))
        max_age = SCORECARD_CACHE_SECONDS if _text(status).lower() == "past" else 300
        if age is not None and 0 <= age < max_age:
            return cached["data"]
    last_error = None
    payload = None
    for attempt in range(3):
        try:
            payload = _client_payload(client, f"/scorecard/get-scorecard/{match_id}", "Scorecard")
            break
        except Exception as e:
            last_error = e
            time.sleep(0.4 * (attempt + 1))
    if payload is None:
        raise last_error
    data = payload.get("data")
    if not isinstance(data, dict):
        from players import PlayerError

        raise PlayerError("Scorecard returned no data.")
    _write_json(path, {"fetched_at": datetime.now(timezone.utc).isoformat(), "data": data})
    return data


def _norm_name(value: str) -> str:
    text = _text(value).replace("†", " ")
    text = re.sub(r"\((?:c|wk|c & wk)\)", " ", text, flags=re.I)
    return " ".join(text.lower().split())


def _overs_to_balls(overs) -> int:
    text = _text(overs)
    if not text:
        return 0
    if "." in text:
        whole, frac = text.split(".", 1)
        balls = int(frac[:1] or 0)
        if balls > 5:
            balls = 5
        return _as_int(whole) * 6 + balls
    return _as_int(text) * 6


def _balls_to_overs(balls: int) -> str:
    return f"{balls // 6}.{balls % 6}"


def _not_out(how: str) -> bool:
    text = _text(how).lower()
    return text in ("", "not out", "retired hurt", "retired not out") or text.startswith("not out")


def _dismissal_fielder(how: str) -> tuple[str, str]:
    """Return (kind, fielder name) from a CricHeroes dismissal string."""
    text = _text(how)
    lower = text.lower()
    if lower.startswith("c&b "):
        return "catch", text[4:]
    if lower.startswith("c "):
        rest = text[2:]
        caught_behind = "†" in rest
        name = rest.split(" b ", 1)[0]
        return ("caught_behind" if caught_behind else "catch"), name
    if lower.startswith("st "):
        rest = text[3:]
        name = rest.split(" b ", 1)[0]
        return "stumping", name
    if lower.startswith("run out"):
        match = re.search(r"\(([^)]+)\)", text)
        return "run_out", match.group(1) if match else ""
    return "", ""


def summarize_recent(player_id: str, player_name: str, matches: list[dict], scorecards: dict) -> dict:
    player_key = str(player_id)
    name_key = _norm_name(player_name)

    bat_innings = bat_not_outs = runs = balls = fours = sixes = 0
    thirties = fifties = hundreds = ducks = 0
    highest_runs = None
    highest_not_out = False

    bowl_innings = bowl_balls = maidens = bowl_runs = wickets = 0
    wides = noballs = dots = bowl_fours = bowl_sixes = 0
    best_wickets = None
    best_runs = None

    catches = caught_behind = stumpings = run_outs = 0

    captain_matches = captain_won = captain_lost = captain_none = 0

    for match in matches:
        scorecard = scorecards.get(str(match.get("match_id"))) or {}
        captained_team = None
        for side in ("team_a", "team_b"):
            team = scorecard.get(side) or {}
            captain = team.get("captain_info") or {}
            if str(captain.get("player_id") or "") == player_key:
                captained_team = team.get("id")
            for innings in team.get("scorecard") or []:
                for batter in innings.get("batting") or []:
                    if str(batter.get("player_id") or "") != player_key:
                        if name_key:
                            kind, fielder = _dismissal_fielder(batter.get("how_to_out") or "")
                            if kind and _norm_name(fielder) == name_key:
                                if kind == "catch":
                                    catches += 1
                                elif kind == "caught_behind":
                                    caught_behind += 1
                                elif kind == "stumping":
                                    stumpings += 1
                                elif kind == "run_out":
                                    run_outs += 1
                        continue
                    bat_innings += 1
                    scored = _as_int(batter.get("runs"))
                    faced = _as_int(batter.get("balls"))
                    runs += scored
                    balls += faced
                    fours += _as_int(batter.get("4s"))
                    sixes += _as_int(batter.get("6s"))
                    not_out = _not_out(batter.get("how_to_out") or "")
                    if not_out:
                        bat_not_outs += 1
                    if scored >= 100:
                        hundreds += 1
                    elif scored >= 50:
                        fifties += 1
                    elif scored >= 30:
                        thirties += 1
                    if scored == 0 and not not_out:
                        ducks += 1
                    if (
                        highest_runs is None
                        or scored > highest_runs
                        or (scored == highest_runs and not_out and not highest_not_out)
                    ):
                        highest_runs = scored
                        highest_not_out = not_out
                for bowler in innings.get("bowling") or []:
                    if str(bowler.get("player_id") or "") != player_key:
                        continue
                    bowl_innings += 1
                    bowled_balls = _overs_to_balls(bowler.get("overs"))
                    conceded = _as_int(bowler.get("runs"))
                    taken = _as_int(bowler.get("wickets"))
                    bowl_balls += bowled_balls
                    bowl_runs += conceded
                    wickets += taken
                    maidens += _as_int(bowler.get("maidens"))
                    wides += _as_int(bowler.get("wide"))
                    noballs += _as_int(bowler.get("noball"))
                    dots += _as_int(bowler.get("0s"))
                    bowl_fours += _as_int(bowler.get("4s"))
                    bowl_sixes += _as_int(bowler.get("6s"))
                    if best_wickets is None or taken > best_wickets or (
                        taken == best_wickets and (best_runs is None or conceded < best_runs)
                    ):
                        best_wickets = taken
                        best_runs = conceded
        if captained_team is not None:
            captain_matches += 1
            winning = match.get("winning_team_id")
            if winning and _as_int(winning) == _as_int(captained_team):
                captain_won += 1
            elif winning:
                captain_lost += 1
            else:
                captain_none += 1

    dismissals = bat_innings - bat_not_outs
    average = _round(runs / dismissals) if dismissals else None
    strike_rate = _round((runs / balls) * 100) if balls else None
    overs_decimal = bowl_balls / 6 if bowl_balls else 0
    economy = _round(bowl_runs / overs_decimal) if bowl_balls else None
    bowl_average = _round(bowl_runs / wickets) if wickets else None
    bowl_sr = _round(bowl_balls / wickets) if wickets else None
    decided = captain_won + captain_lost
    win_pct = _round((captain_won / decided) * 100) if decided else None
    loss_pct = _round((captain_lost / decided) * 100) if decided else None
    highest_display = ""
    if highest_runs is not None:
        highest_display = f"{highest_runs}*" if highest_not_out else str(highest_runs)

    batting = {
        "matches": len(matches),
        "innings": bat_innings,
        "not_outs": bat_not_outs,
        "runs": runs,
        "highest": {"display": highest_display, "runs": highest_runs, "not_out": highest_not_out},
        "average": average,
        "strike_rate": strike_rate,
        "thirties": thirties,
        "fifties": fifties,
        "hundreds": hundreds,
        "fours": fours,
        "sixes": sixes,
        "ducks": ducks,
    }
    bowling = {
        "matches": len(matches),
        "innings": bowl_innings,
        "overs": _balls_to_overs(bowl_balls) if bowl_balls else "0.0",
        "maidens": maidens,
        "wickets": wickets,
        "runs": bowl_runs,
        "best": f"{best_wickets}/{best_runs}" if best_wickets is not None else "",
        "economy": economy,
        "strike_rate": bowl_sr,
        "average": bowl_average,
        "wides": wides,
        "no_balls": noballs,
        "dot_balls": dots,
        "fours": bowl_fours,
        "sixes": bowl_sixes,
    }
    fielding = {
        "matches": len(matches),
        "catches": catches + caught_behind,
        "caught_behind": caught_behind,
        "run_outs": run_outs,
        "stumpings": stumpings,
    }
    captain = {
        "matches": captain_matches,
        "won": captain_won,
        "lost": captain_lost,
        "no_result": captain_none,
        "win_percentage": win_pct,
        "loss_percentage": loss_pct,
    }
    return {
        "ok": True,
        "label": "Leather ball, 01/03/2025 to 01/01/2027",
        "from": RANGE_START.isoformat(),
        "to": RANGE_END.isoformat(),
        "timezone": "Asia/Kolkata",
        "ball_type": "LEATHER",
        "batting": batting,
        "bowling": bowling,
        "fielding": fielding,
        "captain": captain,
        "headline": {
            "matches": len(matches),
            "runs": runs,
            "batting_average": average,
            "strike_rate": strike_rate,
            "highest": highest_display,
            "wickets": wickets,
            "economy": economy,
            "best_bowling": bowling["best"],
            "catches": fielding["catches"],
            "captain_matches": captain_matches,
            "captain_wins": captain_won,
            "captain_win_percentage": win_pct,
        },
    }


def _recent_path(player_id: str) -> Path:
    return recent_dir() / f"{player_id}.json"


def _cached_recent(player_id: str) -> Optional[dict]:
    cached = _recent_memory.get(player_id)
    if cached and (time.monotonic() - cached[0]) < recent_cache_seconds():
        return dict(cached[1])
    payload = _read_json(_recent_path(player_id))
    if not payload or not payload.get("ok"):
        return None
    age = _age_seconds(str(payload.get("fetched_at") or ""))
    if age is None or age < 0 or age >= recent_cache_seconds():
        return None
    _recent_memory[player_id] = (time.monotonic(), payload)
    return dict(payload)


def _stale_recent(player_id: str) -> Optional[dict]:
    payload = _read_json(_recent_path(player_id))
    if not payload or not payload.get("ok"):
        return None
    stored = dict(payload)
    stored["cache_hit"] = True
    stored["stale"] = True
    return stored


def fetch_recent(player_id: str, player_name: str, client: Client) -> dict:
    matches = leather_matches_in_range(player_id, client)
    scorecards = {}
    if matches:
        workers = min(SCORECARD_WORKERS, len(matches))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_scorecard, match.get("match_id"), client, _text(match.get("status"))): match
                for match in matches
                if match.get("match_id")
            }
            for future in as_completed(futures):
                match = futures[future]
                scorecards[str(match.get("match_id"))] = future.result()
    summary = summarize_recent(player_id, player_name, matches, scorecards)
    summary["fetched_at"] = datetime.now(timezone.utc).isoformat()
    summary["cache_hit"] = False
    summary["stale"] = False
    _write_json(_recent_path(player_id), summary)
    _recent_memory[player_id] = (time.monotonic(), summary)
    return dict(summary)


def attach_recent(payload: dict, *, client: Client, refresh: bool = False) -> dict:
    """Add recent leather stats. Career fields on payload are left unchanged."""
    from players import PlayerError

    player_id = str(payload.get("player_id") or "")
    player_name = _text((payload.get("profile") or {}).get("name"))
    if not refresh:
        cached = _cached_recent(player_id)
        if cached:
            cached["cache_hit"] = True
            cached["stale"] = False
            payload["recent_leather"] = cached
            return payload
    try:
        try:
            payload["recent_leather"] = fetch_recent(player_id, player_name, client)
        except PlayerError:
            time.sleep(0.6)
            payload["recent_leather"] = fetch_recent(player_id, player_name, client)
    except PlayerError as e:
        logger.info("recent stats failed for %s: %s", player_id, e)
        stale = _stale_recent(player_id)
        if stale:
            logger.info("serving stored recent stats for %s after a live fetch failed", player_id)
            payload["recent_leather"] = stale
        else:
            payload["recent_leather"] = {
                "ok": False,
                "label": "Leather ball, 01/03/2025 to 01/01/2027",
                "from": RANGE_START.isoformat(),
                "to": RANGE_END.isoformat(),
                "timezone": "Asia/Kolkata",
                "ball_type": "LEATHER",
                "error": str(e),
            }
    except Exception as e:
        logger.exception("recent stats failed for %s", player_id)
        stale = _stale_recent(player_id)
        payload["recent_leather"] = stale or {
            "ok": False,
            "label": "Leather ball, 01/03/2025 to 01/01/2027",
            "from": RANGE_START.isoformat(),
            "to": RANGE_END.isoformat(),
            "error": str(e),
        }
    return payload
