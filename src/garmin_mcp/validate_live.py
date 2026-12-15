"""Opt-in live Garmin smoke check. No response bodies, IDs or measurements in output."""
import argparse
import asyncio
import datetime as dt
import inspect
import json
import logging
from pathlib import Path
import tempfile
from unittest.mock import patch

from garmin_mcp import server, trends


def activity_args(activities):
    groups = {}
    for item in activities:
        key = (item.get("activityType") or {}).get("typeKey", "")
        if item.get("activityId"):
            groups.setdefault(key, []).append(item["activityId"])
    ids = [i for group in groups.values() for i in group]
    pair = next((g[:2] for g in groups.values() if len(g) >= 2), [])
    args = {"compare_activities": {"activity_ids": pair} if pair else None}
    for name in ("get_activity", "get_activity_workouts", "download_activity", "analyze_activity"):
        args[name] = {"activity_id": ids[0]} if ids else None
    for name, sport in (("get_running_dynamics", "running"), ("get_swimming_analysis", "swimming"),
                        ("get_strength_progress", "strength")):
        matches = [i for key, group in groups.items() if sport in key for i in group]
        args[name] = None
        if matches:
            args[name] = {"activity_ids": matches[:2]} if sport == "strength" else {"activity_id": matches[0]}
    # Compare like-for-like runs before falling back to the first available sport.
    runs = [a["activityId"] for a in activities
            if a.get("activityId") and "running" in (a.get("activityType") or {}).get("typeKey", "")
            and (a.get("duration") or 0) > 0 and (a.get("distance") or 0) >= 1000]
    if runs:
        args["get_running_dynamics"] = {"activity_id": runs[0]}
        args["analyze_activity"] = {"activity_id": runs[0]}
        if len(runs) >= 2:
            args["compare_activities"] = {"activity_ids": runs[:2]}
    return args


def status(result):
    if not isinstance(result, dict) or not result:
        return "INVALID"
    json.dumps(result, allow_nan=False)
    if result.get("errors") or any(isinstance(v, dict) and "error" in v for v in result.values()):
        return "PARTIAL"
    if "no_data" in result:
        return "EMPTY"
    return "OK"


def failure(exc):
    if isinstance(exc, server.ToolError):
        message = str(exc)
        if message.startswith("Network or file error"):
            return "NETWORK_OR_FILE_ERROR"
        if message.startswith("Garmin API returned HTTP ") and message[-3:].isdigit():
            return "HTTP_" + message[-3:]
    return type(exc).__name__


def numerical_checks(data, activities, selected, end, *, reasons=None, load_reference=None):
    """Compare derived results with separately retrieved Garmin fields. Never print values."""
    checks = {}
    if reasons is None:
        reasons = {}

    def compare(name, actual, expected, tolerance):
        if expected is None:
            checks[name] = "SKIP"
        elif not isinstance(actual, (float, int)) or abs(actual - expected) > tolerance:
            checks[name] = "MISMATCH"
        else:
            checks[name] = "OK"

    run_id = (selected.get("get_running_dynamics") or {}).get("activity_id")
    run = next((a for a in activities if run_id and a.get("activityId") == run_id), {})
    summary = data.get("analyze_activity", {}).get("summary", {})
    compare("distance_m", summary.get("distance_m"), run.get("distance"), 2)
    compare("timer_seconds", summary.get("timer_seconds"), run.get("duration"), 2)
    compare("heart_rate_bpm", summary.get("avg_hr"), run.get("averageHR"), 1)
    dynamics = data.get("get_running_dynamics", {})
    compare("cadence_spm", dynamics.get("steps_per_minute"), run.get("averageRunningCadenceInStepsPerMinute"), 2)
    comparison = data.get("compare_activities", {}).get("activities", [])
    lookup = {a["activityId"]: a for a in activities if "activityId" in a}
    for i, row in enumerate(comparison):
        source = lookup.get(row["activity_id"], {})
        seconds, meters = source.get("duration"), source.get("distance")
        key = f"pace_{i + 1}_seconds_per_km"
        if not seconds or not meters or meters < 1000:
            checks[key] = "SKIP"
            reasons[key] = "missing duration or distance" if not seconds or not meters else "under 1 km"
            continue
        pace = seconds / (meters / 1000)
        metrics = row["metrics"]
        actual = metrics.get("pace_seconds_per_km")
        timer, distance = metrics.get("timer_seconds"), metrics.get("distance_m")
        if actual is None and (not timer or not distance):
            checks[key] = "SKIP"
            reasons[key] = "missing FIT timer or distance"
            continue
        compare(key, actual, pace, max(2, pace * 0.005))
        if checks[key] == "MISMATCH":
            issues = []
            if not timer or not distance:
                issues.append("missing FIT timer or distance")
            elif actual is None or abs(actual - timer * 1000 / distance) > 0.051:
                issues.append("FIT pace calculation")
            if timer and abs(timer - seconds) > 2:
                issues.append("timer differs")
            if distance and abs(distance - meters) > 2:
                issues.append("distance differs")
            issues.append("same as checked run" if row["activity_id"] == run_id else "different activity")
            reasons[key] = ", ".join(issues)

    daily = data.get("get_training_load", {}).get("days", [])
    reference = activities if load_reference is None else load_reference
    for window in (7, 28):
        first = str(end - dt.timedelta(days=window - 1))
        loads = [a.get("activityTrainingLoad") for a in reference
                 if first <= str(a.get("startTimeLocal"))[:10] <= str(end)]
        key = f"load_{window}d"
        if load_reference is None and len(activities) >= 100:
            reasons[key] = "incomplete activity search"
        elif not all(a.get("startTimeLocal") for a in reference):
            reasons[key] = "missing activity date"
        elif not loads:
            reasons[key] = "no activities in window"
        elif None in loads:
            reasons[key] = "missing activity load"
        expected = None if key in reasons else sum(loads)
        compare(key, daily[-1].get(key) if daily else None, expected, 0.051)
    sleep = data.get("get_sleep_summaries", {})
    durations = [r["sleepTimeSeconds"] for r in sleep.get("results", sleep.get("data", []))
                 if (r.get("sleepTimeSeconds") or 0) > 0]
    compare("mean_sleep_hours", data.get("get_sleep_consistency", {}).get("mean_sleep_hours"),
            sum(durations) / (3600 * len(durations)) if durations else None, 0.0051)
    summary = data.get("get_daily_summary", {})
    intake, spent = summary.get("consumedKilocalories"), summary.get("totalKilocalories")
    balances = data.get("get_energy_balance", {}).get("days", [])
    compare("energy_kcal", balances[-1].get("balance_kcal") if balances else None,
            intake - spent if intake and intake > 0 and spent is not None else None, 0.01)
    if checks["energy_kcal"] == "SKIP":
        reasons["energy_kcal"] = ("daily summary unavailable" if not summary else
                                  "no positive logged intake" if not intake or intake < 0 else
                                  "missing expenditure")
    return checks


async def check_pace():
    """Recheck only running pace without repeating the full account sweep."""
    activities = (await server.garmin_search_activities(limit=100)).get("results", [])
    selected = activity_args(activities)
    run = selected["get_running_dynamics"]
    if not run:
        print("check_pace SKIP (no run found)")
        return 0
    pair = selected["compare_activities"]
    if pair and pair["activity_ids"][0] == run["activity_id"]:
        comparison = await server.garmin_compare_activities(**pair)
    else:
        fit = await server._fit(run["activity_id"])
        comparison = {"activities": [{**run, "metrics": trends.performance(fit["session"])}]}
    reasons = {}
    checks = numerical_checks({"compare_activities": comparison}, activities, selected,
                              dt.date.today(), reasons=reasons)
    failed = False
    for key, outcome in checks.items():
        if key.startswith("pace_"):
            detail = f" ({reasons[key]})" if key in reasons else ""
            print("check_" + key, outcome + detail)
            failed |= outcome == "MISMATCH"
    return int(failed)


async def check():
    yesterday = dt.date.today() - dt.timedelta(days=1)
    start = str(yesterday - dt.timedelta(days=6))
    results = {}
    for key, params in [("get_profile", {}), ("search_activities", {"limit": 100})]:
        result = await getattr(server, "garmin_" + key)(**params)
        results[key] = status(result)
        print(key, results[key])
    activities = result.get("results", [])
    selected = activity_args(activities)
    if selected["get_running_dynamics"]:
        selected["analyze_activity"] = selected["get_running_dynamics"]
    data = {}
    for tool in await server.mcp.list_tools():
        key = tool.name.removeprefix("garmin_")
        if key in results:
            continue
        fn = getattr(server, tool.name)
        params = inspect.signature(fn).parameters
        default = {k: v for k, v in {"date": str(yesterday), "start_date": start,
                                     "end_date": str(yesterday)}.items() if k in params}
        kwargs = selected.get(key, default)
        try:
            if kwargs is None:
                results[key] = "SKIP"
            else:
                value = await fn(**kwargs)
                results[key] = status(value)
                if results[key] == "OK":
                    data[key] = value
        except server.AuthenticationError:
            raise
        except Exception as exc:
            results[key] = "FAIL " + failure(exc)
        print(key, results[key])
    reference = None
    if len(activities) >= 100:
        errors = {}
        # The unfiltered first page can be full even with only a few recent workouts.
        recent = await server._fetch_activities(yesterday - dt.timedelta(days=27), yesterday, errors)
        if not errors:
            reference = recent
        else:
            results["load_reference"] = "PARTIAL"
            print("load_reference PARTIAL")
    reasons = {}
    checks = numerical_checks(data, activities, selected, yesterday, reasons=reasons,
                              load_reference=reference)
    for metric, outcome in checks.items():
        detail = f" ({reasons[metric]})" if metric in reasons else ""
        print("check_" + metric, outcome + detail)
        results["check_" + metric] = outcome
    return int(any(value not in {"OK", "EMPTY", "SKIP"} for value in results.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pace-only", action="store_true", help="Check only running pace")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with patch.object(server, "DOWNLOAD_DIR", root), patch.object(server, "CACHE_PATH", root / "pb.json"):
            try:
                return asyncio.run(check_pace() if args.pace_only else check())
            except Exception as exc:
                print("Validation stopped:", failure(exc))
                return 1


if __name__ == "__main__":
    raise SystemExit(main())
