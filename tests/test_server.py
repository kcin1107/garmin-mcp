"""Tests with a fake Garmin client (no network)."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from garmin_personal_api import GarminPersonalApiError, HttpError
from mcp.server.mcpserver.exceptions import ToolError

from garmin_mcp import analysis, server
from garmin_mcp.garmin import GarminService

TODAY = dt.date(2026, 12, 4)


def http_error(status: int, text: str = "boom") -> HttpError:
    return HttpError(status_code=status, method="GET", url="https://x/y", response_text=text)


class FakeClient:
    """Records calls; behaviour per method comes from `responses` (value or exception/callable)."""

    instances: list[FakeClient] = []
    responses: dict = {}

    def __init__(self, token: str) -> None:
        self.token = token
        self.calls: list[tuple] = []
        FakeClient.instances.append(self)

    def update_bearer_token(self, token: str) -> None:
        self.token = token

    def _respond(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        r = FakeClient.responses.get(name, {"ok": name})
        if callable(r):
            r = r(self)
        if isinstance(r, Exception):
            raise r
        return r

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a, **k: self._respond(name, *a, **k)


@pytest.fixture(autouse=True)
def fake(monkeypatch, tmp_path):
    FakeClient.instances = []
    FakeClient.responses = {}
    tokens: list[bool] = []

    def authenticate(force: bool) -> str:
        tokens.append(force)
        return "refreshed" if force else "initial"

    svc = GarminService(authenticate=authenticate, client_factory=FakeClient)
    svc.auth_log = tokens
    monkeypatch.setattr(server, "service", svc)
    monkeypatch.setattr(server, "_today", lambda: TODAY)
    monkeypatch.setattr(server, "DOWNLOAD_DIR", tmp_path / "garmin")
    monkeypatch.setattr(server, "CACHE_PATH", tmp_path / "cache" / "best-efforts-v1.json")
    return svc


def run(coro):
    return asyncio.run(coro)


def last_call():
    return FakeClient.instances[-1].calls[-1]


def test_tool_count_and_annotations():
    tools = run(server.mcp.list_tools())
    assert len(tools) == 43
    by_name = {t.name: t for t in tools}
    assert all(n.startswith("garmin_") for n in by_name)
    assert by_name["garmin_get_sleep"].annotations.read_only_hint is True
    dl = by_name["garmin_download_activity"].annotations
    assert dl.read_only_hint is False and dl.destructive_hint is False and dl.idempotent_hint is True


def test_single_day_defaults_to_today():
    run(server.garmin_get_sleep())
    assert last_call() == ("get_daily_sleep", (TODAY,), {})


def test_range_defaults_last_7_days():
    run(server.garmin_get_steps())
    assert last_call()[1] == (TODAY - dt.timedelta(days=6), TODAY)


def test_range_start_default_follows_explicit_end():
    run(server.garmin_get_steps(end_date="2026-01-10"))
    assert last_call()[1] == (dt.date(2026, 1, 4), dt.date(2026, 1, 10))


@pytest.mark.parametrize("bad", ["2026-13-01", "12/04/2026", "yesterday", "2026-1-5", "20261204"])
def test_bad_date_rejected(bad):
    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        run(server.garmin_get_sleep(date=bad))


def test_start_after_end_rejected():
    with pytest.raises(ToolError, match="after"):
        run(server.garmin_get_steps(start_date="2026-02-02", end_date="2026-02-01"))
    with pytest.raises(ToolError, match="after"):
        run(server.garmin_search_activities(start_date="2026-02-02", end_date="2026-02-01"))


def test_401_retries_once_with_fresh_token(fake):
    state = {"n": 0}

    def flaky(client):
        state["n"] += 1
        return http_error(401) if state["n"] == 1 else {"sleep": 1}

    FakeClient.responses["get_daily_sleep"] = flaky
    assert run(server.garmin_get_sleep()) == {"sleep": 1}
    assert state["n"] == 2
    assert fake.auth_log == [False, True]
    assert FakeClient.instances[0].token == "refreshed"


def test_persistent_401_gives_error_not_loop(fake):
    FakeClient.responses["get_daily_sleep"] = http_error(401)
    with pytest.raises(ToolError, match="HTTP 401"):
        run(server.garmin_get_sleep())
    assert len(FakeClient.instances[0].calls) == 2


def test_other_http_error_no_retry_and_readable(fake):
    FakeClient.responses["get_daily_sleep"] = http_error(500, "server broke")
    with pytest.raises(ToolError, match="HTTP 500$"):
        run(server.garmin_get_sleep())
    assert len(FakeClient.instances[0].calls) == 1
    assert fake.auth_log == [False]


def test_none_becomes_no_data():
    FakeClient.responses["get_daily_stress"] = None
    out = run(server.garmin_get_stress())
    assert list(out) == ["no_data"]


def test_list_wrapped_in_results():
    FakeClient.responses["get_activity_types"] = [{"a": 1}]
    assert run(server.garmin_get_activity_types()) == {"results": [{"a": 1}]}


def test_dict_passthrough():
    FakeClient.responses["get_user_profile_settings"] = {"k": "v"}
    assert run(server.garmin_get_profile()) == {"k": "v"}


def test_day_overview_tolerates_failing_section():
    FakeClient.responses["get_daily_hrv"] = http_error(404, "nope")
    FakeClient.responses["get_daily_sleep"] = None
    out = run(server.garmin_get_day("2026-12-03"))
    assert out["date"] == "2026-12-03"
    assert out["hrv"] == {"error": "Garmin API returned HTTP 404"}
    assert "no_data" in out["sleep"]
    assert out["summary"] == {"ok": "get_daily_summaries"}
    day = dt.date(2026, 12, 3)
    calls = {c[0]: c for c in FakeClient.instances[0].calls}
    assert calls["search_activities"][2] == {"start_date": day, "end_date": day, "limit": 20}
    assert set(out) == {"date", "summary", "sleep", "hrv", "body_battery", "stress", "activities"}


def test_day_overview_401_still_propagates():
    FakeClient.responses["get_daily_hrv"] = http_error(401)
    with pytest.raises(ToolError, match="401"):
        run(server.garmin_get_day())


def test_download_saves_and_does_not_overwrite(tmp_path):
    FakeClient.responses["download_activity"] = b"zipdata"
    out = run(server.garmin_download_activity(42))
    path = tmp_path / "garmin" / "42.zip"
    assert out["path"] == str(path) and path.read_bytes() == b"zipdata"

    FakeClient.responses["download_activity"] = b"other"
    calls_before = len(FakeClient.instances[0].calls)
    out = run(server.garmin_download_activity(42))
    assert out["path"] == str(path) and "already exists" in out["note"]
    assert path.read_bytes() == b"zipdata"
    assert len(FakeClient.instances[0].calls) == calls_before  # no re-download


def test_garmin_library_error_is_readable():
    FakeClient.responses["get_activity"] = GarminPersonalApiError("bad thing")
    with pytest.raises(ToolError, match="Garmin client error"):
        run(server.garmin_get_activity(1))


# ---------------------------------------------------------------- analysis tools


def calls_to(name):
    return [c for inst in FakeClient.instances for c in inst.calls if c[0] == name]


def test_analyze_validates_input():
    with pytest.raises(ToolError, match="positive"):
        run(server.garmin_analyze_activity(0))
    with pytest.raises(ToolError, match="unit"):
        run(server.garmin_analyze_activity(5, unit="yard"))
    assert not FakeClient.instances


def test_analyze_downloads_and_analyzes(monkeypatch):
    FakeClient.responses["download_activity"] = b"zip"
    seen = {}

    def fake_read(content):
        seen["content"] = content
        return {"session": {"sport": "running"}, "records": [], "laps": [], "sets": [], "events": [], "zones": {}}

    monkeypatch.setattr(analysis, "read_fit", fake_read)
    assert run(server.garmin_analyze_activity(7, "mile")) == {"summary": {"sport": "running"}}
    assert seen["content"] == b"zip" and last_call() == ("download_activity", (7,), {})


def test_analyze_bad_file_is_tool_error():
    FakeClient.responses["download_activity"] = b"not a zip"
    with pytest.raises(ToolError, match="ZIP"):
        run(server.garmin_analyze_activity(7))


def by_day(key_values: dict[str, dict]):
    """Response callable: items of `key_values` ({date: item}) that fall in the requested range."""

    def respond(client):
        start, end = client.calls[-1][1]
        return [v for d, v in key_values.items() if start <= dt.date.fromisoformat(d) <= end]

    return respond


def test_readiness_compares_with_previous_week():
    FakeClient.responses["get_daily_sleep_summaries"] = by_day(
        {f"2026-11-{d:02d}": {"calendarDate": f"2026-11-{d:02d}", "sleepTimeSeconds": 7 * 3600} for d in range(27, 31)}
        | {"2026-12-04": {"calendarDate": "2026-12-04", "sleepTimeSeconds": 6 * 3600}}
        | {"2026-12-03": {"calendarDate": "2026-12-03", "sleepTimeSeconds": None}}
    )
    FakeClient.responses["get_daily_hrv_summaries"] = lambda c: {
        "hrvSummaries": [
            {"calendarDate": "2026-12-03", "lastNightAvg": 40},
            {"calendarDate": "2026-12-04", "lastNightAvg": 50, "status": "BALANCED",
             "baseline": {"balancedLow": 38, "balancedUpper": 52}},
        ]
    }
    FakeClient.responses["get_daily_summaries"] = lambda c: {
        "data": [
            {"calendarDate": "2026-12-03", "heartRate": {"restingValue": 50}, "bodyBattery": {"maxValue": 80}},
            {"calendarDate": "2026-12-04", "heartRate": {"restingValue": 54}, "bodyBattery": {"maxValue": 70}},
        ]
    }
    acts = [
        {"activityName": "Run", "startTimeLocal": "2026-12-04 07:00:00", "duration": 1800.0,
         "activityTrainingLoad": 100.0, "activityType": {"typeKey": "running"}},
        {"activityName": "Old", "startTimeLocal": "2026-11-20 07:00:00", "activityTrainingLoad": 80.0,
         "activityType": {"typeKey": "cycling"}},
    ]
    FakeClient.responses["search_activities"] = acts
    out = run(server.garmin_get_readiness())
    assert out["sleep_hours"] == {"value": 6.0, "avg_prev_7d": 7.0, "diff": -1.0}
    assert out["hrv"] == {"value": 50.0, "avg_prev_7d": 40.0, "diff": 10.0, "status": "BALANCED", "balanced_range": [38, 52]}
    assert out["resting_hr"]["diff"] == 4.0 and out["body_battery_max"]["avg_prev_7d"] == 80.0
    t = out["training"]
    assert t["load_7d"] == 100 and t["avg_weekly_load_prev_28d"] == 20 and t["load_ratio"] == 5.0
    assert t["recent_activities"] == [
        {"date": "2026-12-04", "name": "Run", "type": "running", "minutes": 30, "training_load": 100}
    ]
    assert "errors" not in out


def test_readiness_survives_failing_source():
    FakeClient.responses["get_daily_hrv_summaries"] = http_error(400, "range")
    out = run(server.garmin_get_readiness("2026-12-03"))
    assert out["errors"]["hrv"].startswith("Garmin API returned HTTP 400")
    assert "hrv" not in out and out["date"] == "2026-12-03"


def test_summarize_wellness_groups_by_week_and_chunks():
    FakeClient.responses["get_daily_summaries"] = lambda c: {
        "data": [
            {"calendarDate": "2026-11-30", "movement": {"steps": {"value": 6000}}},  # Monday
            {"calendarDate": "2026-12-02", "movement": {"steps": {"value": 8000}}, "heartRate": {"restingValue": 52}},
            {"calendarDate": "2026-11-29", "movement": {"steps": {"value": 1000}}},  # Sunday, previous week
        ]
    }
    out = run(server.garmin_summarize(start_date="2026-09-01", end_date="2026-12-04"))
    weeks = {p["period"]: p for p in out["periods"]}
    assert weeks["2026-11-30"]["steps"] == 7000 and weeks["2026-11-30"]["resting_hr"] == 52
    assert weeks["2026-11-30"]["days_with_data"] == 2 and weeks["2026-11-23"]["steps"] == 1000
    ranges = [c[1] for c in calls_to("get_daily_sleep_summaries")]
    assert len(ranges) == 4 and ranges[0][0] == dt.date(2026, 9, 1) and ranges[-1][1] == dt.date(2026, 12, 4)
    assert all((e - s).days < 28 for s, e in ranges)
    assert all(ranges[i][1] + dt.timedelta(days=1) == ranges[i + 1][0] for i in range(3))


def test_summarize_training_by_month():
    FakeClient.responses["search_activities"] = [
        {"startTimeLocal": "2026-11-30 07:00:00", "duration": 3600.0, "distance": 10000.0,
         "activityTrainingLoad": 50.4, "activityType": {"typeKey": "running"}},
        {"startTimeLocal": "2026-12-01 07:00:00", "duration": 1800.0, "distance": 0,
         "activityType": {"typeKey": "strength_training"}},
        {"startTimeLocal": "2026-12-02 07:00:00", "duration": 1800.0, "distance": 5000.0,
         "activityType": {"typeKey": "running"}},
    ]
    out = run(server.garmin_summarize("training", "month"))
    nov, dec = out["periods"]
    assert nov == {"period": "2026-11", "activities": 1, "hours": 1.0, "km": 10.0, "training_load": 50,
                   "by_type": {"running": {"count": 1, "hours": 1.0, "km": 10.0}}}
    assert dec["activities"] == 2 and dec["by_type"]["running"] == {"count": 1, "hours": 0.5, "km": 5.0}


def test_summarize_validates():
    with pytest.raises(ToolError, match="kind"):
        run(server.garmin_summarize("sleep"))
    with pytest.raises(ToolError, match="group_by"):
        run(server.garmin_summarize(group_by="day"))
    with pytest.raises(ToolError, match="366"):
        run(server.garmin_summarize(start_date="2025-01-01"))


def run_activity(i: int, key: str = "running", distance: float = 5000.0) -> dict:
    return {"activityId": i, "activityName": f"Run {i}", "startTimeLocal": "2026-10-01 07:00:00",
            "distance": distance, "activityType": {"typeKey": key}}


def setup_pb(monkeypatch, activities, efforts):
    FakeClient.responses["get_activity_types"] = [
        {"key": "running"}, {"key": "trail_running", "parent": "running"}, {"key": "cycling"},
        {"key": "indoor_rowing", "parent": "fitness_equipment"},
    ]
    FakeClient.responses["search_activities"] = lambda c: activities if c.calls[-1][2]["start"] == 0 else []
    FakeClient.responses["download_activity"] = lambda c: str(c.calls[-1][1][0]).encode()
    monkeypatch.setattr(analysis, "read_fit", lambda content: {"records": int(content), "events": []})
    monkeypatch.setattr(analysis, "resample", lambda records, events: {"distance": [records]})
    monkeypatch.setattr(analysis, "best_times", lambda distance, sport: efforts[distance[0]])


def test_personal_bests_filters_types_ranks_and_caches(monkeypatch, tmp_path):
    acts = [run_activity(1), run_activity(2, "trail_running"), run_activity(3, "cycling"),
            run_activity(4, distance=0)]
    setup_pb(monkeypatch, acts, {1: {"5 km": 1500, "1 km": 280}, 2: {"5 km": 1400}})
    out = run(server.garmin_get_personal_bests())
    assert out["activities"] == 3  # runs 1, 2 and the zero-distance one
    assert [b["activity_id"] for b in out["personal_bests"]["5 km"]] == [2, 1]
    assert out["personal_bests"]["5 km"][0] == {
        "seconds": 1400, "pace": "4:40/km", "date": "2026-10-01", "activity_id": 2, "name": "Run 2"}
    assert out["race_estimates"]["10 km"]["from"] == "5 km" and "pending" not in out
    assert "not Garmin's official" in out["note"]
    assert {c[1][0] for c in calls_to("download_activity")} == {1, 2}  # no cycling, no zero distance
    assert "activity_type" not in calls_to("search_activities")[0][2]  # filtered locally
    assert server.CACHE_PATH.exists() and not server.CACHE_PATH.with_suffix(".tmp").exists()

    run(server.garmin_get_personal_bests())
    assert len(calls_to("download_activity")) == 2  # second call is served from the cache


def test_personal_bests_download_cap_gives_pending(monkeypatch):
    acts = [run_activity(i) for i in range(1, 46)]
    setup_pb(monkeypatch, acts, {i: {"5 km": 1000 + i} for i in range(1, 46)})
    out = run(server.garmin_get_personal_bests())
    assert len(calls_to("download_activity")) == 40 and out["pending"] == 5 and "call again" in out["note"]
    out = run(server.garmin_get_personal_bests())
    assert len(calls_to("download_activity")) == 45 and "pending" not in out


def test_personal_bests_validates(monkeypatch):
    with pytest.raises(ToolError, match="sport"):
        run(server.garmin_get_personal_bests(sport="swimming"))
    with pytest.raises(ToolError, match="366"):
        run(server.garmin_get_personal_bests(start_date="2025-01-01"))


def test_personal_bests_rowing_matches_by_key(monkeypatch):
    acts = [run_activity(1, "indoor_rowing"), run_activity(2, "rowing_v2"), run_activity(3, "running")]
    setup_pb(monkeypatch, acts, {1: {"500 m": 130}, 2: {"500 m": 120}})
    out = run(server.garmin_get_personal_bests(sport="rowing"))
    assert [b["activity_id"] for b in out["personal_bests"]["500 m"]] == [2, 1]
    assert "race_estimates" not in out


def test_daily_summary_query_and_errors():
    run(server.garmin_get_daily_summary())
    assert last_call() == ("get", ("/usersummary-service/usersummary/daily",),
                           {"params": {"calendarDate": "2026-12-04"}})
    FakeClient.responses["get"] = http_error(403)
    with pytest.raises(ToolError, match="403"):
        run(server.garmin_get_daily_summary())


def test_individual_weights_chunked():
    FakeClient.responses["get"] = [{"weight": 80000}, {"weight": 80100}]
    result = run(server.garmin_get_weight_entries("2026-11-06"))
    assert len(result["results"]) == 4
    assert last_call()[1] == ("/weight-service/weight/all/2026-12-04/2026-12-04",)


def test_load_lookback_and_missing_measurements():
    FakeClient.responses["search_activities"] = [
        {"startTimeLocal": "2026-11-07", "activityTrainingLoad": 5},
        {"startTimeLocal": "2026-11-27", "activityTrainingLoad": 15},
        {"startTimeLocal": "2026-11-28", "activityTrainingLoad": 18},
        {"startTimeLocal": "2026-12-03", "activityTrainingLoad": 0},
    ]
    row = run(server.garmin_get_training_load("2026-12-04"))["days"][0]
    assert (row["load_7d"], row["load_28d"], row["change_vs_previous_7d"]) == (18, 38, 3)
    FakeClient.responses["search_activities"].append({"startTimeLocal": "2026-12-04"})
    row = run(server.garmin_get_training_load("2026-12-04"))["days"][0]
    assert row["activities_without_load_28d"] == 1 and "change_vs_previous_7d" not in row
    FakeClient.responses["search_activities"] = http_error(503)
    assert "days" not in run(server.garmin_get_training_load())


def test_distribution():
    FakeClient.responses["search_activities"] = [
        {"activityType": {"typeKey": "running"}, "duration": 120, "hrTimeInZone_2": 100},
        {"activityType": {"typeKey": "swimming"}, "duration": 40},
    ]
    sports = run(server.garmin_get_training_distribution())["sports"]
    assert sports["running"]["time_percent"] == 75
    assert sports["running"]["hr_zone_seconds"] == {"2": 100}
    assert sports["swimming"]["activities_without_zones"] == 1


def test_fitness_and_recovery_with_partial_data():
    FakeClient.responses.update(
        get_daily_vo2_max=[{"generic": {"calendarDate": str(TODAY), "vo2MaxPreciseValue": 50.2}}],
        get_daily_hrv_summaries=http_error(404),
        get_daily_summaries=[{"calendarDate": str(TODAY), "heartRate": {"restingValue": 52}},
                             {"calendarDate": "2026-12-02", "heartRate": {"restingValue": 55}}],
        search_activities=[{"startTimeLocal": str(TODAY), "maxFtp": 250}],
    )
    fit = run(server.garmin_get_fitness_trends("2026-12-01"))
    assert fit["metrics"]["maxFtp"]["latest"] == 250
    assert fit["metrics"]["vo2_max_generic"]["latest"] == 50.2
    recovery = run(server.garmin_get_recovery_trends())
    assert recovery["metrics"]["resting_hr"]["change"] == -3
    assert "get_daily_hrv_summaries" in recovery["errors"]


def test_overnight_sleep():
    FakeClient.responses["get_daily_sleep_summaries"] = [
        {"sleepStartTimestampLocal": 1430 * 60000, "sleepTimeSeconds": 28800},
        {"sleepStartTimestampLocal": 1450 * 60000, "sleepTimeSeconds": 25200},
    ]
    result = run(server.garmin_get_sleep_consistency())
    assert result["mean_local_bedtime"] == "00:00"
    assert result["bedtime_sd_minutes"] == 10 and result["duration_sd_minutes"] == 30


def test_energy_balance_no_inferred_deficit():
    def respond(client):
        _, (path,), kwargs = client.calls[-1]
        if "weight" in path:
            return [{"calendarDate": str(TODAY), "weight": 80000}]
        logged = 2100 if kwargs["params"]["calendarDate"] == str(TODAY) else 0
        return {"consumedKilocalories": logged, "totalKilocalories": 2200}
    FakeClient.responses["get"] = respond
    result = run(server.garmin_get_energy_balance("2026-12-03"))
    assert "balance_kcal" not in result["days"][0]
    assert result["days"][1]["balance_kcal"] == -100
    assert result["weight_raw"]["latest"] == 80000
    with pytest.raises(ToolError):
        run(server.garmin_get_energy_balance("2026-10-01"))


def fit_zip(*messages):
    """Build a minimal FIT file using little-endian definition/data pairs and a valid CRC."""
    import io
    import struct
    import zipfile
    from fitdecode.utils import compute_crc

    body = bytearray()
    for number, fields, values in messages:
        body.extend(struct.pack("<BBBHB", 64, 0, 0, number, len(fields)))
        for field in fields:
            body.extend(bytes(field))
        body.extend(b"\0" + values)
    data = struct.pack("<BBHI4s", 12, 16, 100, len(body), b".FIT") + body
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("test.fit", data + struct.pack("<H", compute_crc(data)))
    return archive.getvalue()


def test_real_fit_running_and_comparison():
    import struct
    def workout(client):
        activity_id = client.calls[-1][1][0]
        return fit_zip((18, [(5, 1, 0), (18, 1, 2), (134, 2, 132), (91, 2, 132), (89, 2, 132)],
                        struct.pack("<BBHHH", 1, 80 + activity_id, 10500, 2450, 850)))
    FakeClient.responses["download_activity"] = workout
    dynamics = run(server.garmin_get_running_dynamics(1))
    assert dynamics == {"step_length_mm": 1050, "ground_contact_ms": 245,
                        "vertical_oscillation_mm": 85, "steps_per_minute": 162}
    result = run(server.garmin_compare_activities([1, 2]))
    assert result["activities"][1]["change_from_first"]["steps_per_minute"] == 2
    with pytest.raises(ToolError):
        run(server.garmin_compare_activities([1, 1]))


def test_real_fit_swim():
    import struct
    fields = [(4, 4, 134), (5, 2, 132), (12, 1, 0)]
    FakeClient.responses["download_activity"] = fit_zip(
        (18, [(5, 1, 0)], bytes([5])),
        (101, fields, struct.pack("<IHB", 25000, 14, 1)),
        (101, fields, struct.pack("<IHB", 20000, 0, 0)),
    )
    result = run(server.garmin_get_swimming_analysis(1))
    assert result["mean_swolf"] == 39 and len(result["lengths"]) == 1
    with pytest.raises(ToolError):
        run(server.garmin_get_running_dynamics(1))


def test_real_fit_strength():
    import struct
    FakeClient.responses["download_activity"] = fit_zip(
        (225, [(3, 2, 132), (4, 2, 132), (5, 1, 0), (7, 2, 132)],
         struct.pack("<HHBH", 8, 320, 1, 0)),
    )
    session = run(server.garmin_get_strength_progress([1, 2]))["activities"][1]
    exercise = next(iter(session["exercises"].values()))
    assert exercise["change_from_first"]["volume_kg"] == 0
    assert exercise["volume_kg"] == 160 and exercise["max_weight_kg"] == 20


def test_repeated_page_stops():
    FakeClient.responses["search_activities"] = [run_activity(i) for i in range(100)]
    result = run(server.garmin_get_training_distribution())
    assert len(calls_to("search_activities")) == 2
    assert "repeated" in result["errors"]["activities"]
    assert result["sports"]["running"]["activities"] == 100


def test_pb_stops_on_auth_failure(monkeypatch):
    setup_pb(monkeypatch, [run_activity(1), run_activity(2)], {})
    FakeClient.responses["download_activity"] = http_error(401, "private")
    with pytest.raises(server.AuthenticationError, match="HTTP 401$"):
        run(server.garmin_get_personal_bests())
    assert len(calls_to("download_activity")) == 2


def test_corrupt_cache_is_ignored():
    server.CACHE_PATH.parent.mkdir()
    server.CACHE_PATH.write_text('{"1": null, "2": {"1 km": "bad"}, "3": {"1 km": 300}}')
    assert server._load_cache() == {"3": {"1 km": 300}}
    server.CACHE_PATH.write_text("[]")
    assert server._load_cache() == {}
    server._save_cache({"1": {}})
    assert server.CACHE_PATH.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("error", [http_error(500, "private"), GarminPersonalApiError("private")])
def test_upstream_text_never_returned(error):
    for method, fn in [("get_activity", server.garmin_get_activity),
                       ("download_activity", server.garmin_download_activity)]:
        FakeClient.responses[method] = error
        with pytest.raises(ToolError) as caught:
            run(fn(1))
        assert "private" not in str(caught.value)


def test_validation_runner_offline(monkeypatch, capsys):
    from garmin_mcp import validate_live
    import struct
    sessions = {"running": 1, "swimming": 5, "strength_training": 10}
    acts = [run_activity(i, key, distance=None) for i, key in enumerate([*sessions, "running"], 1)]
    FakeClient.responses["search_activities"] = acts
    FakeClient.responses["get_activity_types"] = []
    FakeClient.responses["get_user_profile_settings"] = {"name": "private"}
    def download(client):
        i = client.calls[-1][1][0]
        sport = sessions[acts[i - 1]["activityType"]["typeKey"]]
        return fit_zip((18, [(5, 1, 0), (18, 1, 2)], struct.pack("<BB", sport, 80)))
    FakeClient.responses["download_activity"] = download
    assert run(validate_live.check()) == 0
    output = capsys.readouterr().out
    assert "private" not in output
    tools = [line for line in output.splitlines() if not line.startswith("check_")]
    assert len(tools) == 43 and all("SKIP" not in line for line in tools)


def test_readiness_omits_load_after_activity_failure():
    FakeClient.responses["search_activities"] = http_error(503)
    result = run(server.garmin_get_readiness())
    assert "training" not in result and "activities" in result["errors"]


def test_numerical_reconciliation():
    from garmin_mcp.validate_live import activity_args, numerical_checks
    activities = [dict(run_activity(1), startTimeLocal=str(TODAY), duration=1500, averageHR=150,
                       averageRunningCadenceInStepsPerMinute=170, activityTrainingLoad=50),
                  dict(run_activity(2), startTimeLocal="2026-11-27", activityTrainingLoad=100)]
    data = {
        "analyze_activity": {"summary": {"distance_m": 5000, "timer_seconds": 1500, "avg_hr": 150}},
        "get_running_dynamics": {"steps_per_minute": 170},
        "compare_activities": {"activities": [{"activity_id": 1, "metrics": {"pace_seconds_per_km": 300}}]},
        "get_training_load": {"days": [{"load_7d": 50, "load_28d": 150}]},
        "get_sleep_summaries": {"results": [{"sleepTimeSeconds": 27000}]},
        "get_sleep_consistency": {"mean_sleep_hours": 7.5},
        "get_daily_summary": {"consumedKilocalories": 1800, "totalKilocalories": 2100},
        "get_energy_balance": {"days": [{"balance_kcal": -300}]},
    }
    selected = activity_args(activities)
    checks = numerical_checks(data, activities, selected, TODAY)
    assert len(checks) == 9 and set(checks.values()) == {"OK"}
    data["get_running_dynamics"]["steps_per_minute"] = 85
    data["get_energy_balance"]["days"][0]["balance_kcal"] = 300
    checks = numerical_checks(data, activities, selected, TODAY)
    assert checks["cadence_spm"] == checks["energy_kcal"] == "MISMATCH"


def test_pace_diagnostics_distinguish_source_and_math():
    from garmin_mcp.validate_live import numerical_checks
    activities = [dict(run_activity(1), duration=1500), dict(run_activity(2), duration=1500)]
    rows = [{"activity_id": 1, "metrics": {"distance_m": 5000, "timer_seconds": 1500,
                                          "pace_seconds_per_km": 330}},
            {"activity_id": 2, "metrics": {"distance_m": 4000, "timer_seconds": 1600,
                                          "pace_seconds_per_km": 400}}]
    reasons = {}
    checks = numerical_checks({"compare_activities": {"activities": rows}}, activities,
                              {"get_running_dynamics": {"activity_id": 1}}, TODAY, reasons=reasons)
    assert checks["pace_1_seconds_per_km"] == checks["pace_2_seconds_per_km"] == "MISMATCH"
    assert reasons["pace_1_seconds_per_km"] == "FIT pace calculation, same as checked run"
    assert reasons["pace_2_seconds_per_km"] == "timer differs, distance differs, different activity"


def test_full_history_uses_complete_window_without_imputing_load():
    from garmin_mcp.validate_live import numerical_checks
    history = [run_activity(i) for i in range(100)]
    recent = [{"startTimeLocal": str(TODAY), "activityTrainingLoad": 0},
              {"startTimeLocal": str(TODAY - dt.timedelta(days=8)), "activityTrainingLoad": None}]
    data = {"get_training_load": {"days": [{"load_7d": 0, "load_28d": 0}]},
            "get_daily_summary": {"consumedKilocalories": 0, "totalKilocalories": 2000}}
    reasons = {}
    checks = numerical_checks(data, history, {}, TODAY, reasons=reasons, load_reference=recent)
    assert checks["load_7d"] == "OK"
    assert checks["load_28d"] == "SKIP" and reasons["load_28d"] == "missing activity load"
    assert reasons["energy_kcal"] == "no positive logged intake"


def test_validator_prefers_two_measured_runs_over_unrelated_pair():
    from garmin_mcp.validate_live import activity_args
    activities = [run_activity(1, "strength_training"), run_activity(2, "strength_training"),
                  run_activity(3, distance=0), dict(run_activity(4), duration=1500),
                  dict(run_activity(5), duration=1600)]
    args = activity_args(activities)
    assert args["compare_activities"] == {"activity_ids": [4, 5]}
    assert args["analyze_activity"] == args["get_running_dynamics"] == {"activity_id": 4}


def test_missing_fit_inputs_skip_but_missing_calculated_pace_fails():
    from garmin_mcp.validate_live import numerical_checks
    activities = [dict(run_activity(i), duration=1500) for i in (1, 2)]
    rows = [{"activity_id": 1, "metrics": {"timer_seconds": 1500}},
            {"activity_id": 2, "metrics": {"timer_seconds": 1500, "distance_m": 5000}}]
    reasons = {}
    checks = numerical_checks({"compare_activities": {"activities": rows}}, activities,
                              {}, TODAY, reasons=reasons)
    assert checks["pace_1_seconds_per_km"] == "SKIP"
    assert reasons["pace_1_seconds_per_km"] == "missing FIT timer or distance"
    assert checks["pace_2_seconds_per_km"] == "MISMATCH"


def test_pace_only_single_run(monkeypatch, capsys):
    from garmin_mcp import validate_live
    FakeClient.responses["search_activities"] = [dict(run_activity(1), duration=1500)]
    FakeClient.responses["download_activity"] = b"fit"
    monkeypatch.setattr(analysis, "read_fit", lambda _: {"session": {
        "sport": "running", "total_distance": 5000, "total_timer_time": 1500}})
    assert run(validate_live.check_pace()) == 0
    assert capsys.readouterr().out.strip() == "check_pace_1_seconds_per_km OK"
