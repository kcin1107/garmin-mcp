"""Local calculations on Garmin summaries and decoded FIT messages."""
import datetime as dt
from statistics import fmean, pstdev

from .analysis import clean, exercise_codes

DAY = dt.timedelta(days=1)


def trend(series):
    """Describe observations without interpolating days missing from Garmin."""
    if not series:
        return None
    dates = sorted(series)
    first, last = dates[0], dates[-1]
    return clean({
        "observations": len(dates), "first_date": str(first), "last_date": str(last),
        "first": round(series[first], 2), "latest": round(series[last], 2),
        "mean": round(fmean(series.values()), 2),
        "change": round(series[last] - series[first], 2) if len(dates) > 1 else None,
    })


def rolling_load(activities, start, end):
    totals, missing = {}, {}
    for day, load in activities:
        if day is None:
            continue
        if load is None:
            missing[day] = missing.get(day, 0) + 1
        else:
            totals[day] = totals.get(day, 0) + load
    rows = []
    while start <= end:
        days = [start - i * DAY for i in range(28)]
        loads = [totals.get(d, 0) for d in days]
        week, previous = sum(loads[:7]), sum(loads[7:14])
        gaps = sum(missing.get(d, 0) for d in days)
        rows.append(clean({
            "date": str(start), "load_7d": round(week, 1), "load_28d": round(sum(loads), 1),
            "activities_without_load_28d": gaps,
            "change_vs_previous_7d": round(week - previous, 1) if not gaps else None,
        }))
        start += DAY
    return rows


def distribution(activities):
    sports = {}
    total = 0
    for a in activities:
        sport = (a.get("activityType") or {}).get("typeKey") or "other"
        row = sports.setdefault(sport, {"activities": 0, "seconds": 0, "hr_zone_seconds": {},
                                        "activities_without_zones": 0})
        row["activities"] += 1
        duration = a.get("duration") or 0
        total += duration
        row["seconds"] += duration
        zones = row["hr_zone_seconds"]
        found = False
        for i in range(1, 6):
            seconds = a.get(f"hrTimeInZone_{i}")
            if seconds is not None:
                found = True
                zones[str(i)] = zones.get(str(i), 0) + seconds
        if not found:
            row["activities_without_zones"] += 1
    for row in sports.values():
        if total:
            row["time_percent"] = round(100 * row["seconds"] / total, 1)
    return sports


def sleep_consistency(rows):
    bedtimes, hours = [], []
    for row in rows:
        seconds = row.get("sleepTimeSeconds")
        if seconds is not None and seconds > 0:
            hours.append(seconds / 3600)
        local = row.get("sleepStartTimestampLocal")
        if local:
            # Garmin encodes local wall time as epoch milliseconds. Unwrap around midnight.
            minutes = local / 60000 % 1440
            bedtimes.append(minutes - 1440 if minutes >= 720 else minutes)
    result = {"nights_with_bedtime": len(bedtimes), "nights_with_duration": len(hours)}
    if bedtimes:
        h, m = divmod(round(fmean(bedtimes)) % 1440, 60)
        result["mean_local_bedtime"] = f"{h:02}:{m:02}"
    if hours:
        result["mean_sleep_hours"] = round(fmean(hours), 2)
    if len(bedtimes) > 1:
        result["bedtime_sd_minutes"] = round(pstdev(bedtimes), 1)
    if len(hours) > 1:
        result["duration_sd_minutes"] = round(pstdev(hours) * 60, 1)
    return result


def performance(session):
    seconds, meters = session.get("total_timer_time"), session.get("total_distance")
    hr = session.get("avg_heart_rate")
    cadence = session.get("avg_running_cadence")
    speed = meters / seconds if seconds and meters else None
    return clean({
        "distance_m": meters, "timer_seconds": seconds, "avg_hr_bpm": hr,
        "avg_power_w": session.get("avg_power"),
        "pace_seconds_per_km": round(1000 / speed, 1) if speed else None,
        "meters_per_beat": round(60 * speed / hr, 3) if speed and hr else None,
        "steps_per_minute": 2 * cadence if cadence is not None else None,
        "cadence_rpm": session.get("avg_cadence") if session.get("sport") == "cycling" else None,
    })


def swimming(fit):
    session = fit["session"]
    lengths = []
    for item in fit.get("lengths", []):
        if item.get("length_type") != "active":
            continue
        seconds, strokes = item.get("total_timer_time"), item.get("total_strokes")
        lengths.append(clean({"stroke": item.get("swim_stroke"), "seconds": seconds,
                              "strokes": strokes,
                              "swolf": round(seconds + strokes) if seconds and strokes else None}))
    scores = [item["swolf"] for item in lengths if "swolf" in item]
    return clean({"pool_length_m": session.get("pool_length"), "lengths": lengths,
                  "mean_swolf": round(fmean(scores), 1) if scores else None,
                  "stroke_distance_m": session.get("avg_stroke_distance"),
                  "intervals": [clean({"distance_m": lap.get("total_distance"),
                                       "seconds": lap.get("total_timer_time"),
                                       "stroke": lap.get("swim_stroke")}) for lap in fit["laps"]]})


def strength(sets):
    exercises = {}
    for item in sets:
        if item.get("set_type") != "active":
            continue
        codes = exercise_codes(item.get("category")) + exercise_codes(item.get("category_subtype"))
        key = "/".join(map(str, codes)) or "unknown"
        row = exercises.setdefault(key, {"sets": 0, "sets_without_reps": 0, "sets_without_weight": 0})
        row["sets"] += 1
        reps, kg = item.get("repetitions"), item.get("weight")
        if reps is None:
            row["sets_without_reps"] += 1
        else:
            row["reps"] = row.get("reps", 0) + reps
        if kg is None:
            row["sets_without_weight"] += 1
        else:
            row["max_weight_kg"] = max(kg, row.get("max_weight_kg", 0))
            if reps is not None:
                row["volume_kg"] = row.get("volume_kg", 0) + reps * kg
    return exercises
