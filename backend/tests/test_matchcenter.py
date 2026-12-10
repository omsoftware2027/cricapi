"""Match center assembly, cache, and the HTTP contract. No live CricHeroes calls."""
import json

import pytest
from fastapi.testclient import TestClient

import matchcenter
from matchcenter import (
    MatchCenterError,
    assemble_match_center,
    clear_caches,
    get_cached_match_center,
    match_status,
)
from scrapers import parse_cricheroes_scorecard


@pytest.fixture(autouse=True)
def _isolated_cache():
    clear_caches()
    yield
    clear_caches()


DETAIL = {
    "status": True,
    "data": {
        "tournament_id": 1822013,
        "name": "API",
        "from_date": "2026-01-21T18:30:00.000Z",
        "to_date": "2026-01-24T18:29:59.000Z",
        "ball_type": "TENNIS",
        "about_us": "A tennis-ball cup",
        "city_name": "Jorhat",
        "tournament_logo": "https://logo.example/t.png",
        "tournament_cover": "https://logo.example/c.png",
        "organizer_name": "Hidden Organizer",
        "organizer_email": "secret@example.com",
        "organizer_contact_number": "9990001111",
        "organizer_country_code": "+91",
        "token": "sekret-token",
        "creator_id": 42,
    },
}

PAST = {
    "match_id": 101,
    "status": "past",
    "match_result": "Resulted",
    "winning_team": "Pharma strikers",
    "win_by": "32 runs",
    "match_start_time": "2026-01-24T10:29:46.000Z",
    "tournament_round_name": "Final",
    "ground_name": "College field",
    "city_name": "Jorhat",
    "overs": 6,
    "ball_type": "TENNIS",
    "toss_details": "Pharma strikers won the toss and elected to bat",
    "team_a_id": 1,
    "team_a": "Pharma strikers",
    "team_a_logo": "https://logo.example/a.png",
    "team_a_summary": "90/4",
    "team_a_innings": [{"overs_played": "6.0", "summary": {"score": "90/4", "rr": "15.00"}}],
    "team_b_id": 2,
    "team_b": "Ayush pharma",
    "team_b_summary": "58/3",
    "team_b_innings": [{"overs_played": "6.0", "summary": {"rr": "9.67"}}],
    "match_summary": {"summary": "Pharma strikers won by 32 runs"},
    "is_super_over": 0,
}

LIVE = {
    "match_id": 102,
    "status": "live",
    "match_start_time": "2026-01-24T12:00:00.000Z",
    "tournament_round_name": "League Matches",
    "team_a_id": 2,
    "team_a": "Ayush pharma",
    "team_a_summary": "40/1",
    "team_b_id": 3,
    "team_b": "Victorians",
    "team_b_summary": "",
    "overs": 6,
}

UPCOMING = {
    "match_id": 103,
    "status": "upcoming",
    "match_start_time": "2026-01-25T09:00:00.000Z",
    "team_a": "Victorians",
    "team_a_id": 3,
    "team_b": "Pharma strikers",
    "team_b_id": 1,
    "overs": 6,
}

STANDING = {
    "status": True,
    "data": [{
        "group": "League Matches",
        "standing": [
            {
                "group": "League Matches",
                "round_name": "League Matches",
                "team_id": 1,
                "team_name": "Pharma strikers",
                "matches": 2, "won": 2, "lost": 0, "tied": 0, "drawn": 0,
                "no_result": 0, "points": 4, "net_rr": "2.942", "win_per": 100,
                "for": "122/9.3", "against": "99/10", "last_5": "W-W",
            },
            {
                "group": "League Matches",
                "round_name": "League Matches",
                "team_id": 2,
                "team_name": "Ayush pharma",
                "matches": 1, "won": 0, "lost": 1, "tied": 0, "drawn": 0,
                "no_result": 0, "points": 0, "net_rr": "-1.2", "win_per": 0,
                "for": "40/4", "against": "70/4", "last_5": "L",
            },
        ],
    }],
}

SQUADS = {
    "status": True,
    "data": [{
        "team_id": 1,
        "team_name": "Pharma strikers",
        "team_logo": "https://logo.example/a.png",
        "players": [
            {"player_id": 9, "player_name": "Jadab", "profile_photo": "https://logo.example/p.png"},
        ],
    }],
}

TEAMS = {
    "status": True,
    "data": [
        {"team_id": 1, "team_name": "Pharma strikers", "logo": "https://logo.example/a.png", "city_name": "Jorhat"},
        {"team_id": 3, "team_name": "Victorians", "logo": "https://logo.example/v.png", "city_name": "Jorhat"},
    ],
}

BAT1 = {
    "player_id": 9, "name": "Jadab", "team_id": 1, "team_name": "Pharma strikers",
    "rank": 1, "total_match": 3, "innings": 3, "total_runs": 78, "highest_run": 36,
    "highest_run_with_not_out": "*", "not_out": 1, "average": "39.00",
    "strike_rate": "251.61", "ball_faced": 31, "4s": 1, "6s": 11, "50s": 0, "100s": 0,
}
BAT2 = {
    "player_id": 8, "name": "Rintu", "team_id": 2, "team_name": "Ayush pharma",
    "rank": 2, "total_match": 2, "innings": 2, "total_runs": 20, "highest_run": 12,
    "not_out": 0, "average": "10", "strike_rate": "80", "ball_faced": 25,
    "4s": 2, "6s": 0, "50s": 0, "100s": 0,
}
BOWL = {
    "player_id": 8, "name": "Rintu", "team_id": 2, "team_name": "Ayush pharma",
    "rank": 1, "total_match": 3, "innings": 3, "total_wickets": 6, "runs": 29,
    "overs": "6.0", "balls": "36", "economy": "4.83", "avg": 4.83, "SR": "6.00",
    "highest_wicket": 3, "maidens": 0, "dot_balls": 23,
}


def client(path: str) -> dict:
    if "get-tournament-detail" in path:
        return DETAIL
    if "get-tournament-standing" in path:
        return STANDING
    if "teams-and-players" in path:
        return SQUADS
    if "get-tournament-teams/" in path:
        return TEAMS
    if "get-tournament-matches" in path and "pageno=1" in path:
        return {
            "status": True,
            "data": [PAST, LIVE],
            "page": {"next": "/match/get-tournament-matches/-1/-1/-1?tournamentid=1822013&pagesize=50&pageno=2"},
        }
    if "get-tournament-matches" in path and "pageno=2" in path:
        return {"status": True, "data": [UPCOMING], "page": {}}
    if "get-batting-leaderboard" in path and "pageno=1" in path:
        return {
            "status": True,
            "data": [BAT1],
            "page": {"next": "/leaderboard/get-batting-leaderboard?tournamentId=1822013&pagesize=100&pageno=2"},
        }
    if "get-batting-leaderboard" in path and "pageno=2" in path:
        return {"status": True, "data": [BAT2], "page": {}}
    if "get-bowling-leaderboard" in path:
        return {"status": True, "data": [BOWL], "page": {}}
    if "get-fielding-leaderboard" in path:
        return {"status": False, "error": {"message": "Fielding is down"}}
    raise AssertionError(f"unexpected path {path}")


def _assemble(loader, cache, mode="all"):
    return assemble_match_center(
        "1822013",
        client=client,
        scorecard_loader=loader,
        include_scorecards=mode,
        terminal_cache=cache,
    )


def test_match_status_mapping():
    assert match_status({"status": "past", "match_result": "Resulted"}) == "completed"
    assert match_status({"status": "live"}) == "live"
    assert match_status({"status": "upcoming"}) == "upcoming"
    assert match_status({"status": "past", "match_result": "abandoned"}) == "abandoned"


def test_assembles_center_and_hides_contact_fields():
    fetched = []

    def loader(match_id):
        fetched.append(match_id)
        return {"source": "cricheroes", "url": match_id, "innings": [{"team": "A"}]}

    cache = {}
    body = _assemble(loader, cache)
    assert body["tournament"]["name"] == "API"
    assert body["tournament"]["city"] == "Jorhat"
    assert body["tournament"]["logo"] == "https://logo.example/t.png"
    assert body["stats"]["matches"] == {
        "total": 3, "live": 1, "upcoming": 1, "completed": 1, "abandoned": 0,
    }
    assert body["stats"]["most_runs"]["name"] == "Jadab"
    assert body["stats"]["most_runs"]["runs"] == 78
    assert body["stats"]["highest_score"]["highest"] == 36
    assert body["stats"]["most_wickets"]["wickets"] == 6
    assert [row["name"] for row in body["leaderboard"]["batting"]] == ["Jadab", "Rintu"]
    assert body["leaderboard"]["batting"][0]["highest_not_out"] is True
    assert body["leaderboard"]["fielding"] == []
    assert any("Fielding is down" in warning for warning in body["warnings"])

    table = body["points_table"]
    assert table[0]["group"] == "League Matches"
    assert [team["team_name"] for team in table[0]["teams"]] == ["Pharma strikers", "Ayush pharma"]
    assert table[0]["teams"][0]["points"] == 4
    assert table[0]["teams"][0]["net_rr"] == 2.942
    assert table[0]["teams"][0]["logo"] == "https://logo.example/a.png"

    by_id = {match["match_id"]: match for match in body["matches"]}
    assert list(by_id) == ["101", "102", "103"]
    assert by_id["101"]["result"] == "Pharma strikers won by 32 runs"
    assert by_id["101"]["team_a"]["score"] == "90/4"
    assert by_id["101"]["team_a"]["overs"] == "6.0"
    assert by_id["101"]["scorecard"]["source"] == "cricheroes"
    assert by_id["102"]["status"] == "live"
    assert by_id["102"]["scorecard"]["url"] == "102"
    assert by_id["103"]["scorecard"] is None
    assert fetched == ["102", "101"] or fetched == ["101", "102"]
    assert "103" not in fetched

    squad = next(team for team in body["teams"] if team["team_id"] == "1")
    assert squad["players"][0]["name"] == "Jadab"
    assert squad["city"] == "Jorhat"
    assert any(team["team_id"] == "3" and team["players"] == [] for team in body["teams"])

    dumped = json.dumps(body)
    assert "secret@example.com" not in dumped
    assert "9990001111" not in dumped
    assert "sekret-token" not in dumped
    assert "Hidden Organizer" not in dumped


def test_completed_scorecard_is_reused_and_live_is_refetched():
    fetched = []

    def loader(match_id):
        fetched.append(match_id)
        return {"match_id": match_id}

    cache = {}
    _assemble(loader, cache)
    first = list(fetched)
    fetched.clear()
    _assemble(loader, cache)
    assert fetched == ["102"]
    assert "101" in cache
    assert "102" not in cache
    assert set(first) == {"101", "102"}


def test_live_mode_skips_finished_scorecards():
    fetched = []

    def loader(match_id):
        fetched.append(match_id)
        return {"match_id": match_id}

    body = _assemble(loader, {}, mode="live")
    assert fetched == ["102"]
    by_id = {match["match_id"]: match for match in body["matches"]}
    assert by_id["101"]["scorecard"] is None
    assert by_id["102"]["scorecard"]["match_id"] == "102"


def test_none_mode_does_not_fetch_scorecards():
    def loader(match_id):
        raise AssertionError(match_id)

    body = _assemble(loader, {}, mode="none")
    assert all(match["scorecard"] is None for match in body["matches"])


def test_missing_tournament_is_an_error():
    def client_missing(path):
        if "get-tournament-detail" in path:
            return {"status": False, "error": {"message": "Tournament not found"}}
        raise AssertionError(path)

    with pytest.raises(MatchCenterError, match="Tournament not found"):
        assemble_match_center("999", client=client_missing, scorecard_loader=lambda mid: {}, terminal_cache={})


def test_cache_hits_within_the_refresh_window():
    calls = {"n": 0}

    def counting_client(path):
        calls["n"] += 1
        return client(path)

    def loader(match_id):
        return {"match_id": match_id}

    import asyncio

    first = asyncio.run(get_cached_match_center(
        "1822013", client=counting_client, scorecard_loader=loader,
    ))
    used = calls["n"]
    assert first["meta"]["cache_hit"] is False
    assert first["meta"]["refresh_interval_seconds"] == 300
    assert first["meta"]["poll_every_seconds"] == 300
    second = asyncio.run(get_cached_match_center(
        "1822013", include_scorecards="none", client=counting_client, scorecard_loader=loader,
    ))
    assert calls["n"] == used
    assert second["meta"]["cache_hit"] is True
    assert second["meta"]["include_scorecards"] == "none"
    assert all(match["scorecard"] is None for match in second["matches"])
    # The cached full payload is unchanged for the next caller.
    third = asyncio.run(get_cached_match_center(
        "1822013", client=counting_client, scorecard_loader=loader,
    ))
    assert third["matches"][0]["scorecard"]["match_id"] == "102" or third["matches"][0]["scorecard"]["match_id"] == "101"
    forced = asyncio.run(get_cached_match_center(
        "1822013", force=True, client=counting_client, scorecard_loader=loader,
    ))
    assert calls["n"] > used
    assert forced["meta"]["cache_hit"] is False


def test_http_contract(monkeypatch):
    monkeypatch.delenv("API_AUTH_TOKEN", raising=False)
    # Import after env tweak. The module reads the token at import, so patch the global.
    import server
    monkeypatch.setattr(server, "API_AUTH_TOKEN", "")

    with TestClient(server.app) as http:
        root = http.get("/api/")
        assert root.status_code == 200
        assert "matchcenter" in root.json()["endpoints"]
        bad_id = http.get("/api/matchcenter/abc")
        assert bad_id.status_code == 400
        bad_mode = http.get("/api/matchcenter/1822013?include_scorecards=everything")
        assert bad_mode.status_code == 400


def test_scorecard_parser_still_returns_innings():
    card = parse_cricheroes_scorecard({
        "team_a": {
            "name": "Pharma strikers",
            "innings": [{"inning": 1, "total_run": 10, "total_wicket": 1, "overs_played": "2.0"}],
            "scorecard": [{
                "inning": 1,
                "batting": [{
                    "player_id": 9, "name": "Jadab", "how_to_out": "not out",
                    "runs": 10, "balls": 8, "4s": 1, "6s": 0, "SR": "125",
                }],
                "bowling": [{
                    "player_id": 8, "name": "Rintu", "overs": 2, "balls": 0,
                    "maidens": 0, "runs": 10, "wickets": 1, "noball": 0, "wide": 1,
                    "economy_rate": "5.00",
                }],
                "extras": {"total": 1, "summary": "(wd 1)"},
                "to_be_bat": [{"player_id": 4, "name": "Bhola"}],
                "fall_of_wicket": {"summary": "4-1 (Jadab, 1.2 ov)"},
            }],
        },
        "team_b": {"name": "Ayush pharma", "innings": [], "scorecard": []},
        "tournament_name": "API",
        "ground_name": "College field",
        "city_name": "Jorhat",
        "toss_details": "Pharma strikers won the toss",
        "match_summary": {"summary": "Pharma strikers won by 32 runs"},
    }, "https://cricheroes.com/scorecard/101/individual/match/live")
    assert card["source"] == "cricheroes"
    assert card["result"] == "Pharma strikers won by 32 runs"
    assert card["innings"][0]["batting"][0]["player_id"] == "9"
    assert card["innings"][0]["bowling"][0]["overs"] == "2"
    assert card["innings"][0]["yet_to_bat"] == [{"player_id": "4", "name": "Bhola"}]
