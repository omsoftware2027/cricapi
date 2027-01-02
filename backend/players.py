"""CricHeroes player profiles and leather-ball statistics.

One or more player ids are fetched, normalized, and stored. Stats are leather
ball only. The shorter game is CricHeroes "Limited Overs". Other leather-ball
cricket is the multi-day / Test Match slice, and the all-leather total is kept
alongside both.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlencode

logger = logging.getLogger(__name__)

Client = Callable[[str], dict]

MAX_BATCH = 25
BATCH_WORKERS = 3
CACHE_SECONDS_DEFAULT = 300
PROFILE_ID_RE = re.compile(r"(?:player-profile/)?(\d+)")

# In-memory copy of the last successful fetch, plus a JSON file per player.
_memory: dict[str, tuple[float, dict]] = {}


class PlayerError(Exception):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


def cache_seconds() -> int:
    raw = os.environ.get("PLAYER_CACHE_SECONDS", str(CACHE_SECONDS_DEFAULT))
    try:
        seconds = int(raw)
    except (TypeError, ValueError):
        return CACHE_SECONDS_DEFAULT
    if seconds < 1:
        return CACHE_SECONDS_DEFAULT
    return seconds


def store_dir() -> Path:
    raw = os.environ.get("PLAYER_STORE_DIR", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).parent / "data" / "players"


def clear_player_store() -> None:
    _memory.clear()
    from recent import clear_recent_store

    clear_recent_store()


def parse_player_id(value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise PlayerError("player id is required", status_code=400)
    if text.isdigit():
        return text
    match = PROFILE_ID_RE.search(text)
    if match and ("player-profile" in text or text.isdigit()):
        return match.group(1)
    # A bare path or slug URL still carries the numeric id.
    match = re.search(r"player-profile/(\d+)", text)
    if match:
        return match.group(1)
    raise PlayerError("player id must be numeric, or a CricHeroes player-profile URL", status_code=400)


def _default_client(path: str) -> dict:
    from scrapers import ScrapeError, _cricheroes_api_get

    try:
        return _cricheroes_api_get(path)
    except ScrapeError as e:
        raise PlayerError(str(e), status_code=422) from e


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _number(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip().replace("%", "").replace(",", "")
    if text.endswith("*"):
        text = text[:-1]
    try:
        number = float(text)
    except ValueError:
        return None
    if number != number:
        return None
    if number.is_integer() and "." not in text:
        return int(number)
    return number


def _titles(rows) -> dict:
    found = {}
    if not isinstance(rows, list):
        return found
    for row in rows:
        if isinstance(row, dict) and row.get("title") not in (None, ""):
            found[str(row["title"])] = row.get("value")
    return found


def _highest(value) -> dict:
    display = _text(value)
    not_out = display.endswith("*")
    runs = _number(display[:-1] if not_out else display)
    return {"display": display, "runs": runs, "not_out": not_out}


def _batting(rows) -> dict:
    t = _titles(rows)
    return {
        "matches": _number(t.get("Matches")),
        "innings": _number(t.get("Innings")),
        "not_outs": _number(t.get("Not out")),
        "runs": _number(t.get("Runs")),
        "highest": _highest(t.get("Highest Runs")),
        "average": _number(t.get("Avg")),
        "strike_rate": _number(t.get("SR")),
        "thirties": _number(t.get("30s")),
        "fifties": _number(t.get("50s")),
        "hundreds": _number(t.get("100s")),
        "fours": _number(t.get("4s")),
        "sixes": _number(t.get("6s")),
        "ducks": _number(t.get("Ducks")),
        "won": _number(t.get("Won")),
        "lost": _number(t.get("Loss")),
    }


def _bowling(rows) -> dict:
    t = _titles(rows)
    return {
        "matches": _number(t.get("Matches")),
        "innings": _number(t.get("Innings")),
        "overs": _text(t.get("Overs")),
        "maidens": _number(t.get("Maidens")),
        "wickets": _number(t.get("Wickets")),
        "runs": _number(t.get("Runs")),
        "best": _text(t.get("Best Bowling")),
        "three_wickets": _number(t.get("3 Wickets")),
        "five_wickets": _number(t.get("5 Wickets")),
        "economy": _number(t.get("Economy")),
        "strike_rate": _number(t.get("SR")),
        "average": _number(t.get("Avg")),
        "wides": _number(t.get("Wides")),
        "no_balls": _number(t.get("NoBalls")),
        "dot_balls": _number(t.get("Dot Balls")),
        "fours": _number(t.get("4s")),
        "sixes": _number(t.get("6s")),
    }


def _fielding(rows) -> dict:
    t = _titles(rows)
    return {
        "matches": _number(t.get("Matches")),
        "catches": _number(t.get("Catches")),
        "caught_behind": _number(t.get("Caught behind")),
        "run_outs": _number(t.get("Run outs")),
        "stumpings": _number(t.get("Stumpings")),
        "assisted_run_outs": _number(t.get("Assisted Run Outs")),
        "bye_runs_wk": _number(t.get("Bye Runs (WK)")),
    }


def _captain(rows) -> dict:
    t = _titles(rows)
    return {
        "matches": _number(t.get("Matches")),
        "toss_won": _number(t.get("Toss Won")),
        "win_percentage": _number(t.get("Win Per")),
        "loss_percentage": _number(t.get("Loss Per")),
    }


def _slice(label: str, statistics: dict) -> dict:
    stats = statistics if isinstance(statistics, dict) else {}
    batting = _batting(stats.get("batting"))
    bowling = _bowling(stats.get("bowling"))
    fielding = _fielding(stats.get("fielding"))
    captain = _captain(stats.get("captain"))
    return {
        "label": label,
        "ball_type": "LEATHER",
        "batting": batting,
        "bowling": bowling,
        "fielding": fielding,
        "captain": captain,
        "headline": {
            "matches": batting.get("matches"),
            "runs": batting.get("runs"),
            "batting_average": batting.get("average"),
            "strike_rate": batting.get("strike_rate"),
            "highest": batting.get("highest", {}).get("display"),
            "wickets": bowling.get("wickets"),
            "economy": bowling.get("economy"),
            "best_bowling": bowling.get("best"),
            "catches": fielding.get("catches"),
            "captain_matches": captain.get("matches"),
            "captain_win_percentage": captain.get("win_percentage"),
        },
    }


def _profile(data: dict, player_id: str) -> dict:
    # Whitelist public profile fields. Date of birth and contact details stay out.
    return {
        "player_id": str(data.get("player_id") or player_id),
        "name": _text(data.get("name")),
        "city": _text(data.get("city_name")),
        "profile_photo": _text(data.get("profile_photo")),
        "batting_style": _text(data.get("batting_hand")),
        "bowling_style": _text(data.get("bowling_style")),
        "playing_role": _text(data.get("playing_role")),
        "batter_category": _text(data.get("batter_category")),
        "bowler_category": _text(data.get("bowler_category")),
        "player_skill": _text(data.get("player_skill")),
        "is_pro": bool(data.get("is_pro")),
        "profile_url": f"https://cricheroes.com/player-profile/{player_id}",
    }


def _get(client: Client, path: str, label: str) -> dict:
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
    data = body.get("data")
    if not isinstance(data, dict):
        raise PlayerError(f"{label} returned no data.")
    return data


def _stats_path(player_id: str, match_inning: Optional[str] = None) -> str:
    params = {"ballType": "LEATHER"}
    if match_inning:
        params["matchInning"] = match_inning
    return f"/player/get-player-statistic/{player_id}?{urlencode(params)}"


def _write_store(player_id: str, payload: dict) -> Optional[str]:
    directory = store_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{player_id}.json"
        tmp = directory / f"{player_id}.json.tmp"
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
        return str(path)
    except OSError as e:
        logger.info("could not store player %s: %s", player_id, e)
        return None


def fetch_player(player_id: str, *, client: Optional[Client] = None, store: bool = True) -> dict:
    """Fetch one player, leather-ball stats only, and store the result."""
    player_id = parse_player_id(player_id)
    client = client or _default_client
    # Four upstream calls. Run them together so a cold fetch finishes in about
    # one proxy round trip instead of four in a row.
    with ThreadPoolExecutor(max_workers=4) as pool:
        profile_f = pool.submit(
            _get, client, f"/player/get-player-profile-info-web/{player_id}", "Player profile"
        )
        short_f = pool.submit(_get, client, _stats_path(player_id, "1"), "Limited-overs leather stats")
        other_f = pool.submit(_get, client, _stats_path(player_id, "2"), "Multi-day leather stats")
        leather_f = pool.submit(_get, client, _stats_path(player_id), "Leather-ball stats")
        profile_data = profile_f.result()
        short = short_f.result()
        other = other_f.result()
        leather = leather_f.result()

    fetched_at = datetime.now(timezone.utc).isoformat()
    payload = {
        "ok": True,
        "source": "cricheroes",
        "player_id": player_id,
        "ball_type": "LEATHER",
        "fetched_at": fetched_at,
        "profile": _profile(profile_data, player_id),
        # Primary view: shorter game.
        "short_game": _slice("Limited overs", short.get("statistics") or {}),
        # Other leather-ball cricket, kept so it can be shown beside the short game.
        "other_leather": _slice("Multi-day", other.get("statistics") or {}),
        "leather_ball": _slice("All leather ball", leather.get("statistics") or {}),
        "stored": False,
    }
    if store:
        payload["stored"] = True
        path = _write_store(player_id, payload)
        payload["stored"] = bool(path)
        _memory[player_id] = (time.monotonic(), payload)
    return payload


def _disk_payload(player_id: str) -> Optional[dict]:
    path = store_dir() / f"{player_id}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not payload.get("ok"):
        return None
    return payload


def _payload_age_seconds(payload: dict) -> Optional[float]:
    try:
        fetched = datetime.fromisoformat(str(payload.get("fetched_at") or ""))
    except ValueError:
        return None
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - fetched).total_seconds()


def _fresh_disk_payload(player_id: str) -> Optional[dict]:
    """The other API worker cannot see this process's memory cache. The JSON file can."""
    payload = _disk_payload(player_id)
    if not payload:
        return None
    age = _payload_age_seconds(payload)
    if age is None or age < 0 or age >= cache_seconds():
        return None
    return payload


def _stale_payload(player_id: str) -> Optional[dict]:
    payload = _disk_payload(player_id)
    if not payload:
        return None
    stored = dict(payload)
    stored["cache_hit"] = True
    stored["stale"] = True
    return stored


def get_player(player_id: str, *, client: Optional[Client] = None, refresh: bool = False) -> dict:
    from recent import attach_recent

    player_id = parse_player_id(player_id)
    client = client or _default_client
    payload = None
    if not refresh:
        cached = _memory.get(player_id)
        if cached and (time.monotonic() - cached[0]) < cache_seconds():
            payload = dict(cached[1])
            payload["cache_hit"] = True
            payload["stale"] = False
        else:
            disk = _fresh_disk_payload(player_id)
            if disk:
                _memory[player_id] = (time.monotonic(), disk)
                payload = dict(disk)
                payload["cache_hit"] = True
                payload["stale"] = False
    if payload is None:
        try:
            payload = fetch_player(player_id, client=client, store=True)
        except PlayerError:
            stale = _stale_payload(player_id)
            if stale:
                logger.info("serving stored player %s after a live fetch failed", player_id)
                payload = stale
            else:
                raise
        else:
            payload["cache_hit"] = False
            payload["stale"] = False
    # Career stats stay on the payload. Recent leather form is attached beside them.
    payload = attach_recent(payload, client=client, refresh=refresh)
    from fetch_log import record_fetch

    record_fetch(payload)
    return payload


def fetch_players(values: list, *, client: Optional[Client] = None, refresh: bool = False) -> dict:
    ids: list[str] = []
    errors: list[dict] = []
    seen: set[str] = set()
    for value in values:
        try:
            player_id = parse_player_id(str(value))
        except PlayerError as e:
            errors.append({"player_id": str(value), "ok": False, "error": str(e), "status": e.status_code})
            continue
        if player_id in seen:
            continue
        seen.add(player_id)
        ids.append(player_id)
    if not ids and not errors:
        raise PlayerError("Provide one or more player ids.", status_code=400)
    if len(ids) > MAX_BATCH:
        raise PlayerError(f"Batch size {len(ids)} exceeds max {MAX_BATCH}.", status_code=400)

    def one(player_id: str) -> dict:
        try:
            return get_player(player_id, client=client, refresh=refresh)
        except PlayerError as e:
            return {"player_id": player_id, "ok": False, "error": str(e), "status": e.status_code}
        except Exception as e:
            logger.exception("player fetch failed for %s", player_id)
            return {"player_id": player_id, "ok": False, "error": str(e), "status": 500}

    results = list(errors)
    if ids:
        workers = min(BATCH_WORKERS, len(ids))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results.extend(pool.map(one, ids))
    successful = sum(1 for row in results if row.get("ok"))
    return {
        "total": len(results),
        "successful": successful,
        "failed": len(results) - successful,
        "ball_type": "LEATHER",
        "players": results,
    }
