"""Pure analysis of Garmin activity files (FIT inside a ZIP). No network access."""

from __future__ import annotations

import io
import zipfile
from bisect import bisect_left, bisect_right
from itertools import accumulate
from typing import Any

import fitdecode

MILE = 1609.344
FOOT = [
    ("400 m", 400), ("1 km", 1000), ("1 mile", MILE), ("5 km", 5000), ("10 km", 10000),
    ("half marathon", 21097.5), ("marathon", 42195),
]
CYCLING = [(f"{km} km", km * 1000) for km in (5, 10, 20, 40, 100)]
ROWING = [("500 m", 500), ("1 km", 1000), ("2 km", 2000), ("5 km", 5000)]
EFFORTS = {"running": FOOT, "walking": FOOT, "hiking": FOOT, "cycling": CYCLING, "rowing": ROWING}
POWER_WINDOWS = [
    ("5 s", 5), ("30 s", 30), ("1 min", 60), ("5 min", 300), ("20 min", 1200), ("60 min", 3600),
]

# FIT message name -> fields kept
FIELDS = {
    "session": ["sport", "sub_sport", "total_timer_time", "total_distance", "avg_heart_rate",
                "max_heart_rate", "avg_power", "normalized_power", "total_ascent", "avg_cadence",
                "avg_running_cadence", "avg_step_length", "avg_stance_time",
                "avg_vertical_oscillation", "pool_length", "avg_stroke_distance"],
    "length": ["length_type", "total_timer_time", "total_strokes", "swim_stroke"],
    "record": ["timestamp", "distance", "heart_rate", "power"],
    "lap": ["total_timer_time", "total_distance", "avg_heart_rate", "avg_power", "total_ascent", "swim_stroke"],
    "set": ["set_type", "duration", "repetitions", "weight", "category", "category_subtype"],
}
ZONE_FIELDS = [
    "time_in_hr_zone", "hr_zone_high_boundary", "time_in_power_zone", "power_zone_high_boundary",
]


def read_fit(zip_bytes: bytes) -> dict[str, Any]:
    """Decode the FIT file in an activity ZIP into plain data (only the messages we use)."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".fit"))
            if z.getinfo(name).file_size > 64 * 1024 * 1024:
                raise ValueError("FIT file exceeds the 64 MiB analysis limit.")
            data = z.read(name)
    except (zipfile.BadZipFile, StopIteration):
        raise ValueError("The download is not a ZIP with a FIT file.") from None
    fit: dict[str, Any] = {"session": {}, "records": [], "laps": [], "lengths": [], "sets": [], "events": [], "zones": {}}
    try:
        with fitdecode.FitReader(io.BytesIO(data)) as reader:
            for msg in reader:
                if isinstance(msg, fitdecode.FitDataMessage):
                    _store(fit, msg)
    except fitdecode.FitError as exc:
        raise ValueError(f"Cannot decode the FIT file ({type(exc).__name__}).") from None
    return fit


def _store(fit: dict[str, Any], msg: Any) -> None:
    def pick(names: list[str]) -> dict[str, Any]:
        return {n: msg.get_value(n, fallback=None) for n in names}

    if msg.name == "session" and not fit["session"]:
        fit["session"] = pick(FIELDS["session"])
    elif msg.name in ("record", "lap", "set", "length"):
        fit[msg.name + "s"].append(pick(FIELDS[msg.name]))
    elif msg.name == "event" and msg.get_value("event", fallback=None) == "timer":
        fit["events"].append(tuple(msg.get_value(n, fallback=None) for n in ("timestamp", "event_type")))
    elif msg.name == "time_in_zone" and msg.get_value("reference_mesg", fallback=None) == "session":
        fit["zones"] = pick(ZONE_FIELDS)


# ---------------------------------------------------------------- timeline (resampling)


def timer_seconds(records: list[dict], events: list[tuple]) -> list[float]:
    """Timer seconds of each record: wall-clock since the first start, minus paused time."""
    starts = [t for t, kind in events if kind == "start" and t]
    t0 = (starts or [records[0]["timestamp"]])[0]
    pauses, stopped = [], None
    for t, kind in events:
        if kind in ("stop", "stop_all") and stopped is None and t:
            stopped = t
        elif kind == "start" and stopped is not None and t:
            pauses.append((stopped, t))
            stopped = None
    if stopped is not None:
        pauses.append((stopped, records[-1]["timestamp"]))
    out = []
    for r in records:
        t = r["timestamp"]
        paused = sum(max(0, (min(b, t) - max(a, t0)).total_seconds()) for a, b in pauses)
        out.append(max(0.0, (t - t0).total_seconds() - paused))
    return out


def _sample(times: list[float], values: list, last: int, linear: bool) -> list:
    """Value at each second 0..last, linearly interpolated or carried forward (None before the first)."""
    out = []
    for s in range(last + 1):
        i = bisect_right(times, s) - 1
        if i < 0:
            out.append(None)
        elif linear and i + 1 < len(times):
            frac = (s - times[i]) / (times[i + 1] - times[i])
            out.append(values[i] + frac * (values[i + 1] - values[i]))
        else:
            out.append(values[i])
    return out


def resample(records: list[dict], events: list[tuple]) -> dict[str, list]:
    """Per-second arrays over timer time: distance (m), heart rate and power (None if absent)."""
    records = [r for r in records if r["timestamp"]]
    if not records:
        return {"distance": [], "hr": [], "power": []}
    times = timer_seconds(records, events)
    if times[-1] > 7 * 86400 or any(a > b for a, b in zip(times, times[1:])):
        raise ValueError("Invalid or excessive FIT timeline.")
    last = int(times[-1])

    def track(field: str, linear: bool) -> tuple[list, list]:
        pairs = [(t, r[field]) for t, r in zip(times, records) if r[field] is not None]
        if linear and pairs and pairs[0][0] > 0:
            pairs.insert(0, (0.0, 0.0))
        return [p[0] for p in pairs], [p[1] for p in pairs]

    distance = _sample(*track("distance", True), last, True)
    hr = _sample(*track("heart_rate", False), last, False)
    power = _sample(*track("power", False), last, False)
    return {
        "distance": [d or 0.0 for d in distance] if any(d is not None for d in distance) else [],
        "hr": hr if any(hr) else [],
        "power": power if any(p is not None for p in power) else [],
    }


# ---------------------------------------------------------------- computations


def _mean(values: list) -> float | None:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _time_at(distance: list[float], meters: float) -> float:
    """Second at which the cumulative distance first reaches `meters` (interpolated)."""
    i = bisect_left(distance, meters)
    if i == 0:
        return 0.0
    span = distance[i] - distance[i - 1]
    return i - 1 + ((meters - distance[i - 1]) / span if span else 0)


def rate(seconds: float, meters: float, sport: str, unit: str = "km") -> dict[str, Any]:
    """Integer seconds plus pace ("4:12/km", "1:52/100m" for swimming) or, for cycling, speed."""
    out: dict[str, Any] = {"seconds": round(seconds)}
    if seconds <= 0 or meters <= 0:
        return out
    per = MILE if unit == "mile" else 1000
    if sport == "cycling":
        out["speed_" + ("mph" if unit == "mile" else "kmh")] = round(meters / seconds * 3.6 * (1000 / per), 1)
    elif sport == "swimming":
        pace = round(seconds / meters * 100)
        out["pace"] = f"{pace // 60}:{pace % 60:02d}/100m"
    else:
        pace = round(seconds / meters * per)
        out["pace"] = f"{pace // 60}:{pace % 60:02d}/{unit}"
    return out


def clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None and v != [] and v != {}}


def rounded(value: float | None, digits: int = 0) -> float | int | None:
    return None if value is None else round(value, digits or None)


def splits(line: dict, sport: str, unit: str = "km") -> list[dict]:
    """Per km or mile: seconds, pace/speed, average HR and power. A last partial split needs >= 10%."""
    distance, size = line["distance"], MILE if unit == "mile" else 1000
    if not distance:
        return []
    ends = [(_time_at(distance, k * size), size) for k in range(1, int(distance[-1] // size) + 1)]
    rest = distance[-1] - len(ends) * size
    if rest >= 0.1 * size:
        ends.append((float(len(distance) - 1), rest))
    out, start = [], 0.0
    for end, meters in ends:
        a, b = round(start), max(round(end), round(start) + 1)
        item = rate(end - start, meters, sport, unit)
        if meters != size:
            item["distance_m"] = round(meters)
        item["avg_hr"] = rounded(_mean(line["hr"][a:b]))
        item["avg_power"] = rounded(_mean(line["power"][a:b]))
        out.append(clean(item))
        start = end
    return out


def best_times(distance: list[float], sport: str) -> dict[str, int]:
    """Fastest seconds for each standard distance (two pointers over cumulative distance)."""
    out = {}
    for label, target in EFFORTS.get(sport, []):
        best, i = None, 0
        for j in range(len(distance)):
            while i < j and distance[j] - distance[i + 1] >= target:
                i += 1
            if distance[j] - distance[i] >= target and (best is None or j - i < best):
                best = j - i
        if best is not None:
            out[label] = best
    return out


def best_efforts(distance: list[float], sport: str, unit: str = "km") -> dict[str, dict]:
    sizes = dict(EFFORTS.get(sport, []))
    return {k: rate(s, sizes[k], sport, unit) for k, s in best_times(distance, sport).items()}


def best_power(power: list) -> dict[str, int]:
    """Highest rolling mean power per window that fits in the activity."""
    prefix = list(accumulate((p or 0 for p in power), initial=0))
    out = {}
    for label, size in POWER_WINDOWS:
        if size <= len(power):
            out[label] = round(max(prefix[i + size] - prefix[i] for i in range(len(power) - size + 1)) / size)
    return out


def halves(line: dict, sport: str, unit: str = "km") -> dict[str, Any]:
    """First vs second half by timer time, with aerobic decoupling (% drop in speed per heart beat)."""
    distance, hr = line["distance"], line["hr"]
    mid = len(distance) // 2
    if not hr or mid < 1 or distance[-1] <= 0:
        return {}
    parts = [
        (mid, distance[mid] - distance[0], hr[:mid]),
        (len(distance) - 1 - mid, distance[-1] - distance[mid], hr[mid:-1]),
    ]
    out, ratios = {}, []
    for name, (seconds, meters, beats) in zip(("first", "second"), parts):
        avg = _mean(beats)
        if not avg or seconds <= 0 or meters <= 0:
            return {}
        out[name] = {**rate(seconds, meters, sport, unit), "avg_hr": round(avg)}
        ratios.append(meters / seconds / avg)
    out["decoupling_pct"] = round((1 - ratios[1] / ratios[0]) * 100, 1)
    return out


def zones(times: list | None, bounds: list | None) -> dict[str, Any]:
    """Time in zones 1-5 (list index i is zone i, index 0 is below zone 1); boundaries are upper limits."""
    if not times or not bounds:
        return {}
    out = []
    for i in range(1, min(6, len(times))):
        if times[i] is None or i > len(bounds) or bounds[i - 1] is None:
            continue
        high = f"-{bounds[i]}" if i < len(bounds) and bounds[i] is not None else "+"
        out.append({"zone": i, "range": f"{bounds[i - 1]}{high}", "minutes": round(times[i] / 60, 1)})
    below = None if times[0] is None else round(times[0] / 60, 1)
    return clean({"below_zone_1_minutes": below, "zones": out})


def laps(raw: list[dict], sport: str, unit: str = "km") -> list[dict]:
    out = []
    for lap in raw:
        item = rate(lap["total_timer_time"] or 0, lap["total_distance"] or 0, sport, unit)
        if lap["total_distance"]:
            item["distance_m"] = round(lap["total_distance"])
        item |= {
            "avg_hr": lap["avg_heart_rate"], "avg_power": lap["avg_power"], "ascent_m": lap["total_ascent"],
        }
        out.append(clean(item))
    return out


def exercise_codes(value):
    """FIT can encode a single category code or an array of codes."""
    values = value if isinstance(value, (tuple, list)) else [value]
    return [v for v in values if v is not None]


def sets(raw: list[dict]) -> list[dict]:
    """Active strength sets with the rest that follows each."""
    out = []
    for s in raw:
        if s["set_type"] == "active":
            names = exercise_codes(s["category_subtype"]) + exercise_codes(s["category"])
            out.append(clean({
                "exercise": names[0] if names else None, "seconds": rounded(s["duration"]),
                "reps": s["repetitions"], "weight_kg": s["weight"],
            }))
        elif s["set_type"] == "rest" and out and "rest_seconds" not in out[-1]:
            out[-1]["rest_seconds"] = round(s["duration"] or 0)
    return out


# ---------------------------------------------------------------- entry points


def analyze(fit: dict[str, Any], unit: str = "km") -> dict[str, Any]:
    """Everything the analyze tool reports for one decoded activity."""
    s, line = fit["session"], resample(fit["records"], fit["events"])
    sport = s.get("sport") or ""
    distance = line["distance"]
    z = fit["zones"]
    total = s.get("total_distance") or (distance[-1] if distance else 0)
    summary = clean({
        "sport": sport or None, "sub_sport": s.get("sub_sport"),
        "timer_seconds": rounded(s.get("total_timer_time")),
        "distance_m": rounded(total or None), "avg_hr": s.get("avg_heart_rate"),
        "max_hr": s.get("max_heart_rate"), "avg_power": s.get("avg_power"),
        "normalized_power": s.get("normalized_power"), "ascent_m": s.get("total_ascent"),
    })
    return clean({
        "summary": summary,
        "laps": laps(fit["laps"], sport, unit) if len(fit["laps"]) > 1 else [],
        "splits": splits(line, sport, unit),
        "best_efforts": best_efforts(distance, sport, unit),
        "best_power": best_power(line["power"]),
        "halves": halves(line, sport, unit),
        "hr_zones": zones(z.get("time_in_hr_zone"), z.get("hr_zone_high_boundary")),
        "power_zones": zones(z.get("time_in_power_zone"), z.get("power_zone_high_boundary")),
        "sets": sets(fit["sets"]),
    })


def race_estimates(best: dict[str, int]) -> dict[str, tuple[int, str]]:
    """Riegel (T2 = T1 * (D2/D1)^1.06) from efforts of 5 km or more, within a 0.25x to 4x distance ratio.

    `best` maps effort label to seconds; returns {target: (predicted seconds, source label)}.
    """
    sizes, out = dict(FOOT), {}
    for target in ("5 km", "10 km", "half marathon", "marathon"):
        guesses = [
            (t1 * (sizes[target] / sizes[src]) ** 1.06, src)
            for src, t1 in best.items()
            if sizes[src] >= 5000 and src != target and 0.25 <= sizes[target] / sizes[src] <= 4
        ]
        if guesses:
            seconds, src = min(guesses)
            out[target] = (round(seconds), src)
    return out
