"""Match date on scorecards, and listing every match in a tournament."""
from unittest.mock import patch

from fastapi.testclient import TestClient

import scrapers
from scrapers import (
    ScrapeError,
    _cricbuzz_match_dates,
    list_tournament_matches,
    match_date_parts,
    scorecard_to_csv,
    tournament_matches_to_csv,
)
from server import app


client = TestClient(app)


def _scorecard_payload():
    return {
        "status": True,
        "data": {
            "team_a": {
                "name": "Alpha",
                "scorecard": [{
                    "inning": 1,
                    "batting": [{
                        "player_id": 1, "name": "Pat", "how_to_out": "not out",
                        "runs": 10, "balls": 8, "4s": 1, "6s": 0, "SR": "125",
                    }],
                    "bowling": [],
                    "extras": {},
                    "to_be_bat": [],
                    "fall_of_wicket": {},
                }],
                "innings": [{"inning": 1, "total_run": 10, "total_wicket": 0, "overs_played": "1.2"}],
            },
            "team_b": {"name": "Beta", "scorecard": [], "innings": []},
            "tournament_name": "Cup",
            "ground_name": "Ground",
            "city_name": "City",
            "toss_details": "Alpha opt to bat",
            "match_summary": {"summary": "Alpha won"},
            # 20:00 UTC is 01:30 the next day in India.
            "start_datetime": "2026-07-04T20:00:00.000Z",
        },
    }


def _match_row(match_id, tournament_id, start, team_a="Alpha", team_b="Beta"):
    return {
        "match_id": match_id,
        "match_start_time": start,
        "status": "past",
        "team_a": team_a,
        "team_b": team_b,
        "team_a_id": 1,
        "team_b_id": 2,
        "team_a_summary": "80/4",
        "team_b_summary": "70/8",
        "match_summary": {"summary": f"{team_a} won by 10 runs"},
        "ground_name": "Main Ground",
        "city_name": "Jorhat",
        "tournament_round_name": "Final",
        "overs": 6,
        "tournament_id": str(tournament_id),
        "tournament_name": "API",
        "match_result": "Resulted",
        "win_by": "10 runs",
    }


class TestMatchDate:
    def test_utc_evening_is_next_day_in_india(self):
        date, raw = match_date_parts("2026-07-04T20:00:00.000Z")
        assert date == "2026-07-05"
        assert raw == "2026-07-04T20:00:00.000Z"

    def test_afternoon_utc_stays_same_india_date(self):
        date, _ = match_date_parts("2026-01-24T10:29:46.000Z")
        assert date == "2026-01-24"

    def test_epoch_milliseconds(self):
        # 2026-12-04T08:00:00.000Z
        date, raw = match_date_parts(1796371200000)
        assert date == "2026-12-04"
        assert raw.startswith("2026-12-04T08:00:00")

    def test_scorecard_includes_date_and_csv(self):
        with patch.object(scrapers, "_cricheroes_get", return_value=_scorecard_payload()):
            card = scrapers.scrape("https://cricheroes.com/scorecard/25954216/individual/match/live")
        assert card["match_date"] == "2026-07-05"
        assert card["match_datetime"] == "2026-07-04T20:00:00.000Z"
        csv_text = scorecard_to_csv(card)
        assert "Date,2026-07-05" in csv_text
        assert "2026-07-04T20:00:00.000Z" in csv_text

    def test_cricbuzz_timestamp_for_this_match_only(self):
        html = (
            'matchId\\":999\\",\\"matchStartTimestamp\\":1700000000000,'
            'matchId\\":185694\\",\\"matchDescription\\":\\"2nd Match\\",'
            '\\"matchStartTimestamp\\":1796371200000'
        )
        date, _ = _cricbuzz_match_dates(
            html,
            "https://www.cricbuzz.com/live-cricket-scorecard/185694/mdv-vs-thai",
        )
        assert date == "2026-12-04"


class TestTournamentList:
    def test_dedupes_teams_and_keeps_only_this_tournament(self):
        def fake_get(path, require_ok=True):
            if path.startswith("/tournament/get-tournament-detail/"):
                return {"status": True, "data": {
                    "tournament_id": 1822013,
                    "name": "API",
                    "from_date": "2026-01-21T18:30:00.000Z",
                    "to_date": "2026-01-24T18:29:59.000Z",
                    "city_name": "Jorhat",
                    "ball_type": "TENNIS",
                    "match_count": 2,
                    "teams": [],
                }}
            if path.startswith("/tournament/get-tournament-teams/"):
                return {"status": True, "data": [
                    {"team_id": 11, "team_name": "Alpha"},
                    {"team_id": 22, "team_name": "Beta"},
                ]}
            if path == "/team/get-team-match/11":
                return {"status": True, "page": {"next": "/team/get-team-match/11?page=2"}, "data": [
                    _match_row(100, 1822013, "2026-01-22T04:00:00.000Z"),
                    _match_row(999, 555, "2026-01-01T04:00:00.000Z"),
                ]}
            if path == "/team/get-team-match/11?page=2":
                return {"status": True, "page": {}, "data": [
                    _match_row(200, 1822013, "2026-01-24T10:29:46.000Z"),
                ]}
            if path == "/team/get-team-match/22":
                # same matches, reported by the other team, plus a team with no extra games
                return {"status": True, "page": {}, "data": [
                    _match_row(100, 1822013, "2026-01-22T04:00:00.000Z"),
                    _match_row(200, 1822013, "2026-01-24T10:29:46.000Z"),
                ]}
            raise AssertionError(path)

        with patch.object(scrapers, "_cricheroes_get", side_effect=fake_get):
            data = list_tournament_matches("1822013")

        assert data["tournament_name"] == "API"
        assert data["from_date"] == "2026-01-22"  # 18:30 UTC is midnight IST the next day
        assert [m["match_id"] for m in data["matches"]] == ["100", "200"]
        assert data["matches"][0]["match_date"] == "2026-01-22"
        assert data["matches"][1]["match_date"] == "2026-01-24"
        assert data["matches"][1]["result"] == "Alpha won by 10 runs"
        assert data["matches"][1]["venue"] == "Main Ground, Jorhat"
        assert data["returned"] == 2
        csv_text = tournament_matches_to_csv(data)
        assert "Match ID,Date,Date Time" in csv_text
        assert "200,2026-01-24" in csv_text

    def test_team_with_no_matches_is_not_an_error(self):
        def fake_get(path, require_ok=True):
            if "get-tournament-detail" in path:
                return {"status": True, "data": {
                    "tournament_id": 5, "name": "Empty", "match_count": 0,
                    "from_date": "", "to_date": "", "city_name": "", "ball_type": "",
                }}
            if "get-tournament-teams" in path:
                return {"status": True, "data": [{"team_id": 7}]}
            if path.endswith("/7"):
                return {"status": False, "error": {"code": 20097, "message": "This team hasn't played any matches yet."}}
            raise AssertionError(path)

        with patch.object(scrapers, "_cricheroes_get", side_effect=fake_get):
            data = list_tournament_matches("5")
        assert data["matches"] == []
        assert data["warnings"] == []

    def test_unknown_tournament_is_an_error(self):
        with patch.object(
            scrapers, "_cricheroes_get",
            side_effect=ScrapeError("CricHeroes API error: Error in getting data."),
        ):
            try:
                list_tournament_matches("999")
            except ScrapeError as e:
                assert "Error in getting data" in str(e)
            else:
                raise AssertionError("expected ScrapeError")


class TestTournamentRoutes:
    def test_list_route_is_not_captured_as_a_match_id(self):
        payload = {
            "source": "cricheroes",
            "tournament_id": "1822013",
            "tournament_name": "API",
            "from_date": "2026-01-22",
            "to_date": "2026-01-24",
            "from_datetime": "",
            "to_datetime": "",
            "city": "Jorhat",
            "ball_type": "TENNIS",
            "match_count": 1,
            "returned": 1,
            "warnings": [],
            "matches": [{
                "match_id": "21901320",
                "match_date": "2026-01-24",
                "match_datetime": "2026-01-24T10:29:46.000Z",
                "status": "past",
                "team_a": "Pharma strikers",
                "team_b": "Ayush pharma",
                "team_a_score": "90/4",
                "team_b_score": "58/6",
                "result": "Pharma strikers won by 32 runs",
                "venue": "ayush pharmacy college field, Jorhat",
                "round": "Final",
                "url": "https://cricheroes.com/scorecard/21901320/individual/match/live",
            }],
        }
        with patch("server.list_tournament_matches", return_value=payload):
            res = client.get("/api/cricheroes/tournament/1822013")
        assert res.status_code == 200
        body = res.json()
        assert body["matches"][0]["match_date"] == "2026-01-24"
        assert body["total_matches"] == 1
        assert body["scorecards"] is False

    def test_bad_tournament_id(self):
        res = client.get("/api/cricheroes/tournament/abc")
        assert res.status_code == 400

    def test_scorecards_flag_attaches_full_card(self):
        payload = {
            "source": "cricheroes",
            "tournament_id": "1",
            "tournament_name": "T",
            "from_date": "",
            "to_date": "",
            "from_datetime": "",
            "to_datetime": "",
            "city": "",
            "ball_type": "",
            "match_count": 1,
            "returned": 1,
            "warnings": [],
            "matches": [{
                "match_id": "9",
                "match_date": "2026-07-05",
                "match_datetime": "2026-07-05T03:36:47.000Z",
                "url": "https://cricheroes.com/scorecard/9/individual/match/live",
                "team_a": "A",
                "team_b": "B",
            }],
        }
        card = {"source": "cricheroes", "match_date": "2026-07-05", "innings": []}
        with patch("server.list_tournament_matches", return_value=payload), \
             patch("server.scrape", return_value=card):
            res = client.get("/api/cricheroes/tournament/1?scorecards=true")
        assert res.status_code == 200
        body = res.json()
        assert body["scorecards"] is True
        assert body["matches"][0]["scorecard"]["match_date"] == "2026-07-05"

    def test_scorecard_page_over_the_limit_is_rejected(self):
        matches = [{"match_id": str(i), "url": f"https://cricheroes.com/scorecard/{i}/x", "match_date": "2026-01-01"} for i in range(51)]
        payload = {
            "source": "cricheroes", "tournament_id": "1", "tournament_name": "Big",
            "from_date": "", "to_date": "", "from_datetime": "", "to_datetime": "",
            "city": "", "ball_type": "", "match_count": 51, "returned": 51,
            "warnings": [], "matches": matches,
        }
        with patch("server.list_tournament_matches", return_value=payload):
            res = client.get("/api/cricheroes/tournament/1?scorecards=true")
        assert res.status_code == 400
        assert "50" in res.json()["detail"]

    def test_tournament_csv(self):
        payload = {
            "source": "cricheroes", "tournament_id": "1", "tournament_name": "API Cup",
            "from_date": "2026-01-22", "to_date": "2026-01-24",
            "from_datetime": "", "to_datetime": "", "city": "Jorhat", "ball_type": "",
            "match_count": 1, "returned": 1, "warnings": [],
            "matches": [{
                "match_id": "9", "match_date": "2026-01-24",
                "match_datetime": "2026-01-24T10:29:46.000Z",
                "status": "past", "round": "Final",
                "team_a": "A", "team_a_score": "90/4",
                "team_b": "B", "team_b_score": "58/6",
                "result": "A won", "venue": "Ground", "overs": "6", "url": "https://example.test/9",
            }],
        }
        with patch("server.list_tournament_matches", return_value=payload):
            res = client.get("/api/cricheroes/tournament/1/csv")
        assert res.status_code == 200
        assert "text/csv" in res.headers["content-type"]
        assert "9,2026-01-24" in res.text
        assert "API Cup" in res.text
