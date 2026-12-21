"""Player profile stats: leather ball only, short game first. No live calls."""
import json

import pytest

from players import (
    PlayerError,
    clear_player_store,
    fetch_player,
    fetch_players,
    get_player,
    parse_player_id,
)


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAYER_STORE_DIR", str(tmp_path))
    monkeypatch.setenv("PLAYER_CACHE_SECONDS", "300")
    clear_player_store()
    yield tmp_path
    clear_player_store()


PROFILE = {
    "status": True,
    "data": {
        "player_id": 2540867,
        "name": "Aarya Mone",
        "profile_photo": "https://media.example/a.jpg",
        "city_name": "Pune",
        "bowling_style": "Right-arm Off Break",
        "batting_hand": "RHB",
        "batter_category": "Accumulator",
        "bowler_category": "Aspirant",
        "playing_role": "Wicket-keeper batter",
        "player_skill": "",
        "is_pro": 1,
        "dob": "1999-01-01",
        "email": "hidden@example.com",
        "mobile": "9990001111",
    },
}


def _stats(matches, runs, wickets, captain_matches):
    captain = []
    if captain_matches is not None:
        captain = [
            {"title": "Matches", "value": captain_matches},
            {"title": "Toss Won", "value": 4},
            {"title": "Win Per", "value": "50.00%"},
            {"title": "Loss Per", "value": "50.00%"},
        ]
    return {
        "status": True,
        "data": {
            "statistics": {
                "batting": [
                    {"title": "Matches", "value": matches},
                    {"title": "Innings", "value": matches},
                    {"title": "Not out", "value": 2},
                    {"title": "Runs", "value": runs},
                    {"title": "Highest Runs", "value": "118*"},
                    {"title": "Avg", "value": "28.60"},
                    {"title": "SR", "value": "84.35"},
                    {"title": "30s", "value": 3},
                    {"title": "50s", "value": 1},
                    {"title": "100s", "value": 1},
                    {"title": "4s", "value": 10},
                    {"title": "6s", "value": 4},
                    {"title": "Ducks", "value": 1},
                    {"title": "Won", "value": 5},
                    {"title": "Loss", "value": 4},
                ],
                "bowling": [
                    {"title": "Matches", "value": matches},
                    {"title": "Innings", "value": 6},
                    {"title": "Overs", "value": "20.0"},
                    {"title": "Maidens", "value": 1},
                    {"title": "Wickets", "value": wickets},
                    {"title": "Runs", "value": 80},
                    {"title": "Best Bowling", "value": "5/31"},
                    {"title": "3 Wickets", "value": 1},
                    {"title": "5 Wickets", "value": 1},
                    {"title": "Economy", "value": "4.00"},
                    {"title": "SR", "value": "20.00"},
                    {"title": "Avg", "value": "16.00"},
                    {"title": "Wides", "value": 2},
                    {"title": "NoBalls", "value": 1},
                    {"title": "Dot Balls", "value": 40},
                    {"title": "4s", "value": 6},
                    {"title": "6s", "value": 2},
                ],
                "fielding": [
                    {"title": "Matches", "value": matches},
                    {"title": "Catches", "value": 7},
                    {"title": "Caught behind", "value": 2},
                    {"title": "Run outs", "value": 1},
                    {"title": "Stumpings", "value": 1},
                    {"title": "Assisted Run Outs", "value": 0},
                    {"title": "Bye Runs (WK)", "value": 3},
                ],
                "captain": captain,
            }
        },
    }


def client(path: str) -> dict:
    if "get-player-profile-info-web/2540867" in path:
        return PROFILE
    if "get-player-profile-info-web/1" in path:
        return {"status": False, "error": {"message": "Player not found"}}
    if "get-player-statistic/2540867" in path and "matchInning=1" in path and "ballType=LEATHER" in path:
        return _stats(88, 1876, 36, 23)
    if "get-player-statistic/2540867" in path and "matchInning=2" in path and "ballType=LEATHER" in path:
        return _stats(67, 2510, 83, None)
    if "get-player-statistic/2540867" in path and "ballType=LEATHER" in path and "matchInning" not in path:
        return _stats(155, 4386, 119, 23)
    raise AssertionError(path)


def test_parse_id_from_profile_url():
    assert parse_player_id("2540867") == "2540867"
    assert parse_player_id(
        "https://cricheroes.com/player-profile/2540867/aarya-mone/stats"
    ) == "2540867"
    with pytest.raises(PlayerError):
        parse_player_id("aarya-mone")


def test_fetch_keeps_leather_slices_and_drops_private_fields(_store):
    calls = []

    def recording(path):
        calls.append(path)
        return client(path)

    body = fetch_player("2540867", client=recording)
    assert body["profile"]["name"] == "Aarya Mone"
    assert body["profile"]["batting_style"] == "RHB"
    assert body["profile"]["bowling_style"] == "Right-arm Off Break"
    assert body["profile"]["playing_role"] == "Wicket-keeper batter"
    assert body["short_game"]["label"] == "Limited overs"
    assert body["short_game"]["batting"]["runs"] == 1876
    assert body["short_game"]["batting"]["strike_rate"] == 84.35
    assert body["short_game"]["batting"]["highest"] == {"display": "118*", "runs": 118, "not_out": True}
    assert body["short_game"]["bowling"]["wickets"] == 36
    assert body["short_game"]["bowling"]["best"] == "5/31"
    assert body["short_game"]["fielding"]["catches"] == 7
    assert body["short_game"]["fielding"]["stumpings"] == 1
    assert body["short_game"]["captain"]["matches"] == 23
    assert body["short_game"]["captain"]["win_percentage"] == 50.0
    assert body["other_leather"]["batting"]["runs"] == 2510
    assert body["other_leather"]["captain"]["matches"] is None
    assert body["leather_ball"]["batting"]["matches"] == 155
    assert body["stored"] is True
    assert all("ballType=LEATHER" in path for path in calls if "statistic" in path)
    assert not any("TENNIS" in path for path in calls)

    saved = json.loads((_store / "2540867.json").read_text())
    assert saved["profile"]["name"] == "Aarya Mone"
    dumped = json.dumps(body)
    assert "1999-01-01" not in dumped
    assert "hidden@example.com" not in dumped
    assert "9990001111" not in dumped
    assert "dob" not in dumped


def test_second_call_uses_the_stored_cache():
    calls = {"n": 0}

    def counting(path):
        calls["n"] += 1
        return client(path)

    first = get_player("2540867", client=counting)
    used = calls["n"]
    second = get_player("2540867", client=counting)
    assert first["cache_hit"] is False
    assert second["cache_hit"] is True
    assert calls["n"] == used
    refreshed = get_player("2540867", client=counting, refresh=True)
    assert refreshed["cache_hit"] is False
    assert calls["n"] > used


def test_disk_cache_is_shared_after_memory_is_cleared():
    calls = {"n": 0}

    def counting(path):
        calls["n"] += 1
        return client(path)

    get_player("2540867", client=counting)
    used = calls["n"]
    clear_player_store()
    second = get_player("2540867", client=counting)
    assert second["cache_hit"] is True
    assert second["short_game"]["batting"]["runs"] == 1876
    assert calls["n"] == used


def test_stored_stats_are_returned_when_a_live_fetch_fails(_store):
    get_player("2540867", client=client)
    saved = json.loads((_store / "2540867.json").read_text())
    saved["fetched_at"] = "2020-01-01T00:00:00+00:00"
    (_store / "2540867.json").write_text(json.dumps(saved))
    clear_player_store()

    def blocked(path):
        raise PlayerError("CricHeroes API returned HTTP 403.")

    body = get_player("2540867", client=blocked)
    assert body["ok"] is True
    assert body["stale"] is True
    assert body["short_game"]["batting"]["runs"] == 1876
    assert body["profile"]["name"] == "Aarya Mone"


def test_live_fetch_failure_without_a_stored_copy_still_raises():
    def blocked(path):
        raise PlayerError("CricHeroes API returned HTTP 403.")

    with pytest.raises(PlayerError):
        get_player("1467799", client=blocked)


def test_batch_accepts_ids_and_urls_and_keeps_failures():
    result = fetch_players(
        [
            "2540867",
            "https://cricheroes.com/player-profile/2540867/aarya-mone/stats",
            "1",
            "not-a-player",
        ],
        client=client,
        refresh=True,
    )
    assert result["total"] == 3  # duplicate id collapsed, bad token kept
    assert result["successful"] == 1
    assert result["failed"] == 2
    by_id = {row["player_id"]: row for row in result["players"]}
    assert by_id["2540867"]["short_game"]["batting"]["runs"] == 1876
    assert by_id["1"]["ok"] is False
    assert "not-a-player" in by_id


def test_http_contract(monkeypatch):
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    import server
    monkeypatch.setattr(server, "API_AUTH_TOKEN", "")

    def fake_get(player_id, refresh=False):
        if player_id != "2540867":
            raise PlayerError("player id must be numeric, or a CricHeroes player-profile URL", status_code=400)
        return {"ok": True, "player_id": player_id, "ball_type": "LEATHER", "cache_hit": False}

    def fake_batch(values, refresh=False):
        if not values:
            raise PlayerError("Provide one or more player ids.", status_code=400)
        return {"total": len(values), "successful": len(values), "failed": 0, "ball_type": "LEATHER", "players": []}

    monkeypatch.setattr(server, "get_player", fake_get)
    monkeypatch.setattr(server, "fetch_players", fake_batch)

    from fastapi.testclient import TestClient
    with TestClient(server.app) as http:
        root = http.get("/api/")
        assert root.status_code == 200
        assert "player_stats" in root.json()["endpoints"]
        ok = http.get("/api/players/2540867")
        assert ok.status_code == 200
        assert ok.json()["ball_type"] == "LEATHER"
        bad = http.get("/api/players/aarya-mone")
        assert bad.status_code == 400
        empty = http.post("/api/players/batch", json={"player_ids": [], "urls": []})
        assert empty.status_code == 400
        batch = http.post(
            "/api/players/batch",
            json={"urls": ["https://cricheroes.com/player-profile/2540867/aarya-mone/stats"]},
        )
        assert batch.status_code == 200
        assert batch.json()["total"] == 1
