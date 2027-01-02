"""Saved player records and a log of player-stat fetches.

Career and recent stats are stored as JSON files, not in the fee or ranking
databases. This module lists those saved records and appends one summary row
each time the player API returns a player.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

LOG_LIMIT_DEFAULT = 500


def _data_dir() -> Path:
    from players import store_dir

    return store_dir().parent


def log_path() -> Path:
    return _data_dir() / "fetch_log.jsonl"


def _read_json(path: Path) -> Optional[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _headline(slice_: Optional[dict]) -> dict:
    headline = (slice_ or {}).get("headline") or {}
    return {
        "matches": headline.get("matches"),
        "runs": headline.get("runs"),
        "wickets": headline.get("wickets"),
        "captain_matches": headline.get("captain_matches"),
        "captain_wins": headline.get("captain_wins"),
        "captain_win_percentage": headline.get("captain_win_percentage"),
    }


def summarize_player(payload: dict) -> dict:
    profile = payload.get("profile") or {}
    recent = payload.get("recent_leather") or {}
    return {
        "player_id": str(payload.get("player_id") or ""),
        "name": profile.get("name") or "",
        "playing_role": profile.get("playing_role") or "",
        "career_fetched_at": payload.get("fetched_at"),
        "career_cache_hit": bool(payload.get("cache_hit")),
        "career_stale": bool(payload.get("stale")),
        "career": _headline(payload.get("leather_ball")),
        "recent_ok": bool(recent.get("ok")),
        "recent_fetched_at": recent.get("fetched_at"),
        "recent_cache_hit": bool(recent.get("cache_hit")),
        "recent_stale": bool(recent.get("stale")),
        "recent": _headline(recent) if recent.get("ok") else None,
        "recent_error": None if recent.get("ok") else recent.get("error"),
    }


def record_fetch(payload: dict) -> None:
    if not payload.get("ok"):
        return
    row = summarize_player(payload)
    row["logged_at"] = datetime.now(timezone.utc).isoformat()
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
    except OSError as e:
        logger.info("could not write fetch log: %s", e)


def list_saved_players() -> list[dict]:
    from players import store_dir
    from recent import recent_dir

    rows = []
    directory = store_dir()
    if not directory.exists():
        return rows
    for path in sorted(directory.glob("*.json")):
        payload = _read_json(path)
        if not payload or not payload.get("ok"):
            continue
        recent = _read_json(recent_dir() / path.name) or {}
        profile = payload.get("profile") or {}
        rows.append(
            {
                "player_id": str(payload.get("player_id") or path.stem),
                "name": profile.get("name") or "",
                "playing_role": profile.get("playing_role") or "",
                "career_fetched_at": payload.get("fetched_at"),
                "career": _headline(payload.get("leather_ball")),
                "recent_ok": bool(recent.get("ok")),
                "recent_fetched_at": recent.get("fetched_at"),
                "recent": _headline(recent) if recent.get("ok") else None,
            }
        )
    rows.sort(key=lambda row: row.get("career_fetched_at") or "", reverse=True)
    return rows


def list_fetches(limit: int = LOG_LIMIT_DEFAULT) -> list[dict]:
    path = log_path()
    if not path.exists():
        return []
    rows = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    if limit > 0:
        rows = rows[-limit:]
    rows.reverse()
    return rows


def review_payload(limit: int = LOG_LIMIT_DEFAULT) -> dict:
    saved = list_saved_players()
    fetches = list_fetches(limit)
    return {
        "ok": True,
        "storage": "json_files",
        "saved_players": len(saved),
        "fetch_log_rows": len(fetches),
        "players": saved,
        "fetches": fetches,
    }


REVIEW_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Fetched player records</title>
  <style>
    body { font-family: sans-serif; margin: 24px; color: #1b1b1b; background: #f6f7f4; }
    h1 { margin-bottom: 8px; }
    p { max-width: 760px; line-height: 1.45; }
    form { display: flex; gap: 8px; flex-wrap: wrap; margin: 16px 0 24px; }
    input { padding: 8px 10px; min-width: 260px; }
    button { padding: 8px 14px; }
    table { border-collapse: collapse; width: 100%; background: white; margin-bottom: 28px; }
    th, td { border: 1px solid #d9ddd4; padding: 8px; text-align: left; font-size: 14px; }
    th { background: #eef2e8; }
    .muted { color: #555; }
    .error { color: #9b1c1c; }
  </style>
</head>
<body>
  <h1>Fetched player records</h1>
  <p>Career and recent leather-ball stats are saved on the server after a successful fetch. This page lists the saved player records and the fetch log. Enter the API token to load them. The token stays in this browser tab only.</p>
  <form id="auth">
    <input id="token" type="password" autocomplete="off" placeholder="API token">
    <button type="submit">Load records</button>
  </form>
  <p id="status" class="muted"></p>
  <h2>Saved players</h2>
  <div id="saved"></div>
  <h2>Fetch log</h2>
  <div id="log"></div>
  <script>
    const statusEl = document.getElementById("status");
    const tokenInput = document.getElementById("token");
    tokenInput.value = sessionStorage.getItem("cricstats_token") || "";

    function cell(value) {
      return value === null || value === undefined || value === "" ? "—" : String(value);
    }
    function when(value) {
      if (!value) return "—";
      const date = new Date(value);
      if (Number.isNaN(date.getTime())) return value;
      return date.toLocaleString("en-IN", { timeZone: "Asia/Kolkata" }) + " IST";
    }
    function table(rows, columns) {
      if (!rows.length) return "<p class='muted'>No records yet.</p>";
      const head = columns.map(col => "<th>" + col.label + "</th>").join("");
      const body = rows.map(row => "<tr>" + columns.map(col => "<td>" + cell(col.value(row)) + "</td>").join("") + "</tr>").join("");
      return "<table><thead><tr>" + head + "</tr></thead><tbody>" + body + "</tbody></table>";
    }
    async function load() {
      const token = tokenInput.value.trim();
      if (!token) {
        statusEl.textContent = "Enter the API token.";
        return;
      }
      sessionStorage.setItem("cricstats_token", token);
      statusEl.textContent = "Loading…";
      const response = await fetch("/api/players/log", { headers: { Authorization: "Bearer " + token } });
      if (!response.ok) {
        statusEl.innerHTML = "<span class='error'>Could not load records. Check the token.</span>";
        return;
      }
      const data = await response.json();
      statusEl.textContent = data.saved_players + " saved players, " + data.fetch_log_rows + " fetch log rows.";
      document.getElementById("saved").innerHTML = table(data.players || [], [
        { label: "Player", value: row => row.name },
        { label: "ID", value: row => row.player_id },
        { label: "Role", value: row => row.playing_role },
        { label: "Career saved", value: row => when(row.career_fetched_at) },
        { label: "Career matches", value: row => row.career && row.career.matches },
        { label: "Career runs", value: row => row.career && row.career.runs },
        { label: "Career wickets", value: row => row.career && row.career.wickets },
        { label: "Recent saved", value: row => when(row.recent_fetched_at) },
        { label: "Recent matches", value: row => row.recent && row.recent.matches },
        { label: "Recent runs", value: row => row.recent && row.recent.runs },
        { label: "Recent wickets", value: row => row.recent && row.recent.wickets },
        { label: "Recent captain wins", value: row => row.recent && row.recent.captain_wins }
      ]);
      document.getElementById("log").innerHTML = table(data.fetches || [], [
        { label: "When", value: row => when(row.logged_at) },
        { label: "Player", value: row => row.name },
        { label: "ID", value: row => row.player_id },
        { label: "Career source", value: row => row.career_stale ? "saved copy" : (row.career_cache_hit ? "cache" : "live fetch") },
        { label: "Recent source", value: row => !row.recent_ok ? "unavailable" : (row.recent_stale ? "saved copy" : (row.recent_cache_hit ? "cache" : "live fetch")) },
        { label: "Career runs", value: row => row.career && row.career.runs },
        { label: "Recent runs", value: row => row.recent && row.recent.runs },
        { label: "Recent wickets", value: row => row.recent && row.recent.wickets }
      ]);
    }
    document.getElementById("auth").addEventListener("submit", event => {
      event.preventDefault();
      load().catch(() => { statusEl.innerHTML = "<span class='error'>Could not load records.</span>"; });
    });
    if (tokenInput.value) load().catch(() => {});
  </script>
</body>
</html>
"""
