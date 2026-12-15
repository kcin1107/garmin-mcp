"""Pure analysis functions on synthetic data."""

from __future__ import annotations

import datetime as dt

import pytest

from garmin_mcp import analysis

T0 = dt.datetime(2026, 1, 1, 8, 0, tzinfo=dt.UTC)


def at(seconds: float) -> dt.datetime:
    return T0 + dt.timedelta(seconds=seconds)


def rec(seconds, distance=None, hr=None, power=None):
    return {"timestamp": at(seconds), "distance": distance, "heart_rate": hr, "power": power}


def steady(meters_per_second: float, seconds: int, hr: int | None = 150) -> dict:
    return {
        "distance": [meters_per_second * s for s in range(seconds + 1)],
        "hr": [hr] * (seconds + 1) if hr else [],
        "power": [],
    }


def test_timer_seconds_skips_pause():
    events = [(at(0), "start"), (at(10), "stop_all"), (at(30), "start")]
    records = [rec(0), rec(10), rec(30), rec(40)]
    assert analysis.timer_seconds(records, events) == [0, 10, 10, 20]


def test_resample_interpolates_distance_and_fills_hr():
    records = [rec(0, 0, 100), rec(10, 20, None), rec(20, 60, 120)]
    line = analysis.resample(records, [(at(0), "start")])
    assert len(line["distance"]) == 21
    assert line["distance"][5] == 10 and line["distance"][15] == 40 and line["distance"][20] == 60
    assert line["hr"][0] == 100 and line["hr"][19] == 100 and line["hr"][20] == 120
    assert line["power"] == []


def test_resample_with_pause_has_no_gap():
    events = [(at(0), "start"), (at(10), "stop"), (at(100), "start")]
    line = analysis.resample([rec(0, 0), rec(10, 10), rec(100, 10), rec(110, 20)], events)
    assert len(line["distance"]) == 21 and line["distance"][-1] == 20


def test_splits_with_partial():
    line = steady(4, 650)  # 2600 m at 4 m/s
    out = analysis.splits(line, "running")
    assert [s["seconds"] for s in out] == [250, 250, 150]
    assert out[0]["pace"] == "4:10/km" and out[0]["avg_hr"] == 150
    assert out[2]["distance_m"] == 600 and "distance_m" not in out[0]


def test_splits_drop_tiny_partial_and_support_miles():
    assert len(analysis.splits(steady(4, 512), "running")) == 2  # 2048 m, last 48 m is under 10%
    out = analysis.splits(steady(4, 410), "running", "mile")  # 1640 m
    assert len(out) == 1 and out[0]["pace"].endswith("/mile")


def test_best_times_two_pointer():
    slow = [i * 3.0 for i in range(401)]
    fast = [slow[-1] + i * 5.0 for i in range(1, 201)]
    distance = slow + fast  # 1200 m in 400 s, then 1000 m in 200 s
    assert analysis.best_times(distance, "running")["1 km"] == 200
    assert "5 km" not in analysis.best_times(distance, "running")
    assert analysis.best_times(distance, "swimming") == {}


def test_best_efforts_labels_and_cycling_speed():
    out = analysis.best_efforts([i * 10.0 for i in range(1001)], "cycling")  # 10 km at 36 km/h
    assert out["5 km"] == {"seconds": 500, "speed_kmh": 36.0} and "10 km" in out and "20 km" not in out


def test_best_power():
    power = [100] * 60 + [300] * 5 + [100] * 60
    out = analysis.best_power(power)
    assert out["5 s"] == 300 and out["1 min"] == round((55 * 100 + 5 * 300) / 60) and "5 min" not in out
    assert analysis.best_power([]) == {}


def test_halves_and_decoupling():
    first = [i * 3.0 for i in range(101)]
    distance = first + [300 + i * 3.0 for i in range(1, 101)]
    out = analysis.halves({"distance": distance, "hr": [100] * 100 + [110] * 101, "power": []}, "running")
    assert out["first"]["avg_hr"] == 100 and out["second"]["avg_hr"] == 110
    assert out["decoupling_pct"] == 9.1
    assert analysis.halves(steady(3, 100, hr=None), "running") == {}


def test_zones_example():
    times = [24.3, 15.0, 10.0, 3467.5, 0, 0, 0]
    out = analysis.zones(times, [98, 117, 137, 164, 185, 205])
    assert out["below_zone_1_minutes"] == 0.4
    assert out["zones"][2] == {"zone": 3, "range": "137-164", "minutes": 57.8}
    assert len(out["zones"]) == 5


def test_zones_skip_none_and_missing():
    out = analysis.zones([None, None, 60, None, 0], [100, 120, 150])
    assert out["zones"] == [{"zone": 2, "range": "120-150", "minutes": 1.0}]
    assert analysis.zones(None, [1]) == {}


def test_riegel_limits():
    out = analysis.race_estimates({"1 km": 200, "5 km": 1500, "10 km": 3000})
    assert out["10 km"] == (round(1500 * 2**1.06), "5 km")  # the 1 km source is under 5 km
    assert out["half marathon"][1] == "10 km"
    assert "marathon" not in out  # 4.2x the 10 km distance is out of range
    assert analysis.race_estimates({"1 mile": 300}) == {}
    assert analysis.race_estimates({"half marathon": 7000})["marathon"][1] == "half marathon"


def test_rate_formats():
    assert analysis.rate(252, 1000, "running") == {"seconds": 252, "pace": "4:12/km"}
    assert analysis.rate(402, 1609.344, "running", "mile")["pace"] == "6:42/mile"
    assert analysis.rate(3600, 25000, "cycling") == {"seconds": 3600, "speed_kmh": 25.0}
    assert analysis.rate(3600, 16093.44, "cycling", "mile")["speed_mph"] == 10.0
    assert analysis.rate(60, 0, "running") == {"seconds": 60}


def test_sets_pair_rest_and_names():
    raw = [
        {"set_type": "active", "duration": 30.4, "repetitions": 10, "weight": 20.0, "category": [None], "category_subtype": ["squat"]},
        {"set_type": "rest", "duration": 60.0, "repetitions": None, "weight": None, "category": None, "category_subtype": None},
        {"set_type": "active", "duration": 20.0, "repetitions": 8, "weight": None, "category": [None], "category_subtype": None},
    ]
    assert analysis.sets(raw) == [
        {"exercise": "squat", "seconds": 30, "reps": 10, "weight_kg": 20.0, "rest_seconds": 60},
        {"seconds": 20, "reps": 8},
    ]


def test_read_fit_rejects_bad_zip():
    with pytest.raises(ValueError, match="ZIP"):
        analysis.read_fit(b"not a zip")


def test_analyze_omits_empty_sections():
    fit = {"session": {"sport": "running", "total_timer_time": 100}, "records": [], "laps": [], "sets": [], "events": [], "zones": {}}
    assert analysis.analyze(fit) == {"summary": {"sport": "running", "timer_seconds": 100}}


def test_rate_swimming_is_per_100m():
    assert analysis.rate(112, 100, "swimming", "mile") == {"seconds": 112, "pace": "1:52/100m"}


def test_invalid_fit_timelines():
    for rows in ([rec(0), rec(10), rec(5)], [rec(0), rec(8 * 86400)]):
        with pytest.raises(ValueError, match="timeline"):
            analysis.resample(rows, [])
