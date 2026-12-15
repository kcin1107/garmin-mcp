"""FastMCP-style server (mcp 2.x ``MCPServer``) exposing Garmin Personal API data."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import tempfile
from pathlib import Path
from statistics import fmean
from typing import Any

from garmin_personal_api import GarminPersonalApiError, HttpError
from garmin_personal_api.downloads import save_download
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from . import analysis, trends
from .garmin import GarminService

mcp = MCPServer("garmin")
service = GarminService()

DOWNLOAD_DIR = Path("~/Downloads/garmin").expanduser()
DAILY_SUMMARY_PATH = "/usersummary-service/usersummary/daily"
WEIGHT_ENTRIES_PATH = "/weight-service/weight/all/{start}/{end}"
DEFAULT_RANGE_DAYS = 7
CHUNK_DAYS = 28  # Garmin rejects some range endpoints beyond 31 days
MAX_RANGE_DAYS = 366
CACHE_PATH = Path("~/.cache/garmin-mcp/best-efforts-v1.json").expanduser()
MAX_DOWNLOADS = 40
NO_DATA = "Garmin returned no data for this request (nothing recorded)."

READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
DOWNLOAD = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)


# ---------------------------------------------------------------- helpers


def _today() -> dt.date:
    return dt.date.today()


def parse_date(value: str | None, name: str = "date") -> dt.date:
    """Parse YYYY-MM-DD; None means today."""
    if value is None or value == "":
        return _today()
    try:
        if len(value) != 10:
            raise ValueError
        return dt.date.fromisoformat(value)
    except ValueError:
        raise ToolError(f"Invalid {name} {value!r}: expected format YYYY-MM-DD.") from None


def parse_range(start_date: str | None, end_date: str | None) -> tuple[dt.date, dt.date]:
    """Resolve an inclusive range. Defaults: end = today, start = end - 6 days (7 days)."""
    end = parse_date(end_date, "end_date")
    start = (
        parse_date(start_date, "start_date")
        if start_date
        else end - dt.timedelta(days=DEFAULT_RANGE_DAYS - 1)
    )
    if start > end:
        raise ToolError(f"start_date {start} is after end_date {end}.")
    return start, end


def _http_message(exc: HttpError) -> str:
    # Upstream response bodies may echo credentials or personal data.
    return f"Garmin API returned HTTP {exc.status_code}"


class AuthenticationError(ToolError):
    """Stop multi-activity requests after an unsuccessful token refresh."""


def normalize(value: Any) -> dict[str, Any]:
    """Make any Garmin response an object: None -> no_data, list -> results."""
    if value is None or value == [] or value == {}:
        return {"no_data": NO_DATA}
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {"results": value}
    return {"result": value}


async def _request(method: str, *args: Any, partial: bool = False, **kwargs: Any) -> Any:
    """Apply the same redaction and authentication rules to JSON and binary calls."""
    try:
        return await service.acall(method, *args, **kwargs)
    except HttpError as exc:
        if exc.status_code == 401:
            raise AuthenticationError(_http_message(exc)) from None
        if partial:
            return {"error": _http_message(exc)}
        raise ToolError(_http_message(exc)) from None
    except GarminPersonalApiError:
        raise ToolError("Garmin client error. Check API credentials and request parameters.") from None
    except OSError as exc:
        raise ToolError(f"Network or file error ({type(exc).__name__}).") from None


async def _call(method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    return normalize(await _request(method, *args, **kwargs))


async def _section(method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    return normalize(await _request(method, *args, partial=True, **kwargs))


# ---------------------------------------------------------------- tools


@mcp.tool(annotations=READ)
async def garmin_get_day(date: str | None = None) -> dict[str, Any]:
    """Overview of one day: summary, sleep, HRV, Body Battery, stress and activities (max 20).

    Args:
        date: YYYY-MM-DD, default today. A section Garmin rejects shows an "error" while the rest load.
    """
    d = parse_date(date)
    return {
        "date": d.isoformat(),
        "summary": await _section("get_daily_summaries", d, d),
        "sleep": await _section("get_daily_sleep", d),
        "hrv": await _section("get_daily_hrv", d),
        "body_battery": await _section("get_daily_body_battery", d, d),
        "stress": await _section("get_daily_stress", d, d),
        "activities": await _section("search_activities", start_date=d, end_date=d, limit=20),
    }


@mcp.tool(annotations=READ)
async def garmin_get_profile() -> dict[str, Any]:
    """Return the user's Garmin profile settings."""
    return await _call("get_user_profile_settings")


@mcp.tool(annotations=READ)
async def garmin_get_daily_summaries(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Daily summaries (steps, calories, distance, heart rate, ...) for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_summaries", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_sleep(date: str | None = None) -> dict[str, Any]:
    """Detailed sleep data for one night.

    Args:
        date: YYYY-MM-DD (the day you woke up), default today.
    """
    return await _call("get_daily_sleep", parse_date(date))


@mcp.tool(annotations=READ)
async def garmin_get_sleep_summaries(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Sleep summaries for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_sleep_summaries", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_hrv(date: str | None = None) -> dict[str, Any]:
    """Heart rate variability summary and readings for one day.

    Args:
        date: YYYY-MM-DD, default today.
    """
    return await _call("get_daily_hrv", parse_date(date))


@mcp.tool(annotations=READ)
async def garmin_get_hrv_summaries(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Daily HRV summaries for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_hrv_summaries", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_body_battery(
    start_date: str | None = None, end_date: str | None = None, chunks: int | None = None
) -> dict[str, Any]:
    """Body Battery data for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
        chunks: optional Garmin "chunks" parameter (leave unset normally).
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_body_battery", s, e, chunks=chunks)


@mcp.tool(annotations=READ)
async def garmin_get_stress(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Daily stress statistics for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_stress", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_steps(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Daily step statistics for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_steps", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_hydration(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Daily hydration statistics for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_hydration", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_heart_rate(date: str | None = None) -> dict[str, Any]:
    """Heart rate data for one day (resting HR, min/max, and a full-day time series).

    Args:
        date: YYYY-MM-DD, default today.
    """
    return await _call("get_daily_heart_rate", parse_date(date))


@mcp.tool(annotations=READ)
async def garmin_get_heart_rate_zones() -> dict[str, Any]:
    """Return the user's configured heart rate zones."""
    return await _call("get_heart_rate_zones")


@mcp.tool(annotations=READ)
async def garmin_get_spo2(date: str | None = None) -> dict[str, Any]:
    """Blood oxygen (SpO2) and acclimation data for one day.

    Args:
        date: YYYY-MM-DD, default today.
    """
    return await _call("get_daily_spo2", parse_date(date))


@mcp.tool(annotations=READ)
async def garmin_get_fitness_age(date: str | None = None) -> dict[str, Any]:
    """Fitness age data as of one day.

    Args:
        date: YYYY-MM-DD, default today.
    """
    return await _call("get_fitness_age", parse_date(date))


@mcp.tool(annotations=READ)
async def garmin_get_vo2_max(
    start_date: str | None = None, end_date: str | None = None, sport: list[str] | None = None
) -> dict[str, Any]:
    """Daily VO2 Max values for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
        sport: optional list of sport keys to filter by (e.g. ["running", "cycling"]).
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_daily_vo2_max", s, e, sport=sport)


@mcp.tool(annotations=READ)
async def garmin_get_weight(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """All weight / body composition measurements for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_weight_measurements", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_weight_goals(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Effective weight goals for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_effective_weight_goals", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_food_log(date: str | None = None) -> dict[str, Any]:
    """Nutrition food log for one day.

    Args:
        date: YYYY-MM-DD, default today.
    """
    return await _call("get_daily_food_logs", parse_date(date))


@mcp.tool(annotations=READ)
async def garmin_get_wellness_activities(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Wellness activity summaries (all-day tracked movement) for a date range.

    Args:
        start_date: YYYY-MM-DD, default 6 days before end_date.
        end_date: YYYY-MM-DD, default today.
    """
    s, e = parse_range(start_date, end_date)
    return await _call("get_wellness_activity_summaries", s, e)


@mcp.tool(annotations=READ)
async def garmin_get_menstrual_cycle(date: str | None = None) -> dict[str, Any]:
    """Menstrual cycle summary as of one day.

    Args:
        date: YYYY-MM-DD, default today.
    """
    return await _call("get_menstrual_cycle_summary", parse_date(date))


@mcp.tool(annotations=READ)
async def garmin_get_menstrual_day(date: str | None = None) -> dict[str, Any]:
    """Menstrual cycle day view for one day.

    Args:
        date: YYYY-MM-DD, default today.
    """
    return await _call("get_menstrual_cycle_day_view", parse_date(date), _today())


@mcp.tool(annotations=READ)
async def garmin_search_activities(
    start: int = 0,
    limit: int = 20,
    start_date: str | None = None,
    end_date: str | None = None,
    activity_type: str | None = None,
    activity_sub_type: str | None = None,
) -> dict[str, Any]:
    """Search activity summaries, newest first.

    Args:
        start: offset for paging, default 0.
        limit: max activities, default 20.
        start_date: optional YYYY-MM-DD lower bound (no default range applies).
        end_date: optional YYYY-MM-DD upper bound.
        activity_type: optional parent type key; see garmin_get_activity_types.
        activity_sub_type: optional sub type key.
    """
    if start < 0 or limit < 1:
        raise ToolError("start must be >= 0 and limit must be >= 1.")
    s = parse_date(start_date, "start_date") if start_date else None
    e = parse_date(end_date, "end_date") if end_date else None
    if s and e and s > e:
        raise ToolError(f"start_date {s} is after end_date {e}.")
    return await _call(
        "search_activities",
        start=start,
        limit=limit,
        start_date=s,
        end_date=e,
        activity_type=activity_type,
        activity_sub_type=activity_sub_type,
    )


@mcp.tool(annotations=READ)
async def garmin_get_activity(activity_id: int) -> dict[str, Any]:
    """Summary and details for one activity.

    Args:
        activity_id: Garmin activity ID (from garmin_search_activities).
    """
    return await _call("get_activity", activity_id)


@mcp.tool(annotations=READ)
async def garmin_get_activity_workouts(activity_id: int) -> dict[str, Any]:
    """Workouts associated with one activity.

    Args:
        activity_id: Garmin activity ID.
    """
    return await _call("get_activity_workouts", activity_id)


@mcp.tool(annotations=READ)
async def garmin_get_activity_types() -> dict[str, Any]:
    """List activity types and sub types, usable as filters in garmin_search_activities."""
    return await _call("get_activity_types")


@mcp.tool(annotations=DOWNLOAD)
async def garmin_download_activity(activity_id: int) -> dict[str, Any]:
    """Download an activity's original file (ZIP) to ~/Downloads/garmin/<activity_id>.zip.

    Never overwrites: if the file already exists its path is returned with a note.

    Args:
        activity_id: Garmin activity ID.
    """
    if activity_id <= 0:
        raise ToolError("activity_id must be a positive integer.")
    destination = DOWNLOAD_DIR / f"{activity_id}.zip"
    existing = {"path": str(destination), "note": "File already exists; not overwritten."}
    if destination.exists():
        return existing
    content = await _request("download_activity", activity_id)
    try:
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        saved = save_download(content, destination)
    except GarminPersonalApiError:
        if destination.exists():
            return existing
        raise ToolError("Garmin client error. Check API credentials and request parameters.") from None
    except OSError as exc:
        raise ToolError(f"Cannot save download ({type(exc).__name__}).") from None
    return {"path": str(saved), "bytes": len(content)}


# ---------------------------------------------------------------- analysis helpers


def _dig(obj: Any, *path: str) -> Any:
    for key in path:
        obj = obj.get(key) if isinstance(obj, dict) else None
    return obj


def _day_of(item: dict) -> dt.date | None:
    """Date of a daily summary (calendarDate) or an activity (startTimeLocal)."""
    text = str(item.get("calendarDate") or item.get("startTimeLocal") or "")[:10]
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def _series(items: list[dict], *path: str, scale: float = 1) -> dict[dt.date, float]:
    """{day: value} for the items that have a number at `path`."""
    out = {}
    for item in items:
        value, day = _dig(item, *path), _day_of(item)
        if isinstance(value, int | float) and day:
            out[day] = value * scale
    return out


async def _fetch_range(
    method: str, start: dt.date, end: dt.date, errors: dict[str, str], name: str
) -> list[dict]:
    """Fetch a date range in 28-day chunks. A failure is recorded in `errors`; earlier chunks are kept."""
    items: list[dict] = []
    day = start
    while day <= end:
        stop = min(day + dt.timedelta(days=CHUNK_DAYS - 1), end)
        data = await _section(method, day, stop)
        if "error" in data:
            errors[name] = data["error"]
            break
        items += data.get("results") or data.get("data") or data.get("hrvSummaries") or []
        day = stop + dt.timedelta(days=1)
    return items


async def _fetch_activities(start: dt.date, end: dt.date, errors: dict[str, str]) -> list[dict]:
    """All activities in a range, newest first, paged 100 at a time. A failure is recorded in `errors`."""
    items: list[dict] = []
    while True:
        page = await _section(
            "search_activities", start=len(items), limit=100, start_date=start, end_date=end
        )
        if "error" in page:
            errors["activities"] = page["error"]
            return items
        batch = page.get("results", [])
        if items and batch and batch == items[-len(batch):]:
            errors["activities"] = "Garmin repeated a page. Activity results are incomplete."
            return items
        items += batch
        if len(batch) < 100:
            return items


def _long_range(
    start_date: str | None, end_date: str | None, default_days: int
) -> tuple[dt.date, dt.date]:
    """Resolve a range ending today by default, of `default_days` days, at most 366 days."""
    end = parse_date(end_date, "end_date")
    start = (
        parse_date(start_date, "start_date") if start_date else end - dt.timedelta(days=default_days - 1)
    )
    if start > end:
        raise ToolError(f"start_date {start} is after end_date {end}.")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise ToolError(f"Range is longer than {MAX_RANGE_DAYS} days.")
    return start, end


def _period(day: dt.date, group_by: str) -> str:
    if group_by == "month":
        return day.strftime("%Y-%m")
    return (day - dt.timedelta(days=day.weekday())).isoformat()  # Monday


def _compare(series: dict[dt.date, float], day: dt.date) -> dict[str, float] | None:
    if day not in series:
        return None
    previous = [series[d] for n in range(1, 8) if (d := day - dt.timedelta(days=n)) in series]
    out = {"value": round(series[day], 1)}
    if previous:
        out["avg_prev_7d"] = round(fmean(previous), 1)
        out["diff"] = round(series[day] - fmean(previous), 1)
    return out


def _load_between(activities: list[dict], first: dt.date, last: dt.date) -> float:
    return sum(
        a.get("activityTrainingLoad") or 0 for a in activities if (d := _day_of(a)) and first <= d <= last
    )


# ---------------------------------------------------------------- analysis tools


@mcp.tool(annotations=READ)
async def garmin_analyze_activity(activity_id: int, unit: str = "km") -> dict[str, Any]:
    """Analyze one activity file: splits, best efforts, best power, pace drift, zones, laps, sets.

    Downloads the activity file and computes the numbers locally. Sections without data are left out.

    Args:
        activity_id: Garmin activity ID (from garmin_search_activities).
        unit: "km" or "mile", used for splits and pace.
    """
    if activity_id <= 0:
        raise ToolError("activity_id must be a positive integer.")
    if unit not in ("km", "mile"):
        raise ToolError('unit must be "km" or "mile".')
    fit = await _fit(activity_id)
    try:
        return await asyncio.to_thread(analysis.analyze, fit, unit)
    except ValueError:
        raise ToolError("Invalid FIT activity timeline.") from None


def _load_cache() -> dict[str, dict[str, int]]:
    try:
        data = json.loads(CACHE_PATH.read_text())
        if not isinstance(data, dict):
            return {}
        return {key: times for key, times in data.items() if isinstance(times, dict)
                and all(type(value) is int and value > 0 for value in times.values())}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict[str, dict[str, int]]) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CACHE_PATH.parent) as directory:
            tmp = Path(directory) / "efforts.json"
            tmp.touch(mode=0o600)
            tmp.write_text(json.dumps(cache))
            tmp.replace(CACHE_PATH)
    except OSError:
        pass  # the cache is an optimization


def _best_times(content: bytes, sport: str) -> dict[str, int]:
    fit = analysis.read_fit(content)
    return analysis.best_times(analysis.resample(fit["records"], fit["events"])["distance"], sport)


@mcp.tool(annotations=READ)
async def garmin_get_personal_bests(
    start_date: str | None = None, end_date: str | None = None, sport: str = "running"
) -> dict[str, Any]:
    """Top 3 times per standard distance, computed from your activity files.

    Downloads at most 40 uncached activities per call and remembers results in ~/.cache/garmin-mcp/.
    If "pending" is returned, call again. Running also returns race time estimates (Riegel formula).

    Args:
        start_date: YYYY-MM-DD, default 365 days before end_date.
        end_date: YYYY-MM-DD, default today.
        sport: "running", "walking", "hiking", "cycling" or "rowing". Sub types such as trail running count.
    """
    if sport not in analysis.EFFORTS:
        raise ToolError(f"sport must be one of: {', '.join(analysis.EFFORTS)}.")
    start, end = _long_range(start_date, end_date, 365)
    # Garmin lists types as {"key": "trail_running", "parent": "running"}; rowing types have no
    # "rowing" parent (indoor_rowing, rowing_v2), so a key that contains the sport also counts.
    types = (await _call("get_activity_types")).get("results", [])
    parents = {t.get("key"): t.get("parent") for t in types}
    errors: dict[str, str] = {}
    found = await _fetch_activities(start, end, errors)
    if errors:
        raise ToolError(errors["activities"])
    mine = [
        a for a in found
        if sport in (key := _dig(a, "activityType", "typeKey") or "") or parents.get(key) == sport
    ]

    cache = _load_cache()
    todo = [a for a in mine if str(a["activityId"]) not in cache and a.get("distance")]
    failed = 0
    try:
        for a in todo[:MAX_DOWNLOADS]:
            try:
                content = await _request("download_activity", a["activityId"])
                cache[str(a["activityId"])] = await asyncio.to_thread(_best_times, content, sport)
            except AuthenticationError:
                raise
            except (ToolError, ValueError):
                failed += 1  # not cached, retried next call
    finally:
        _save_cache(cache)

    sizes = dict(analysis.EFFORTS[sport])
    bests: dict[str, list[dict]] = {}
    for label, meters in sizes.items():
        times = [(cache[k][label], a) for a in mine if label in cache.get(k := str(a["activityId"]), {})]
        bests[label] = [
            analysis.rate(seconds, meters, sport)
            | analysis.clean(
                {"date": str(_day_of(a)), "activity_id": a["activityId"], "name": a.get("activityName")}
            )
            for seconds, a in sorted(times, key=lambda t: t[0])[:3]
        ]
    bests = analysis.clean(bests)
    pending = max(0, len(todo) - MAX_DOWNLOADS)
    out: dict[str, Any] = {
        "sport": sport, "from": start.isoformat(), "to": end.isoformat(), "activities": len(mine),
        "personal_bests": bests,
    }
    if sport == "running":
        top = {label: ranked[0]["seconds"] for label, ranked in bests.items()}
        out["race_estimates"] = {
            target: analysis.rate(seconds, sizes[target], sport) | {"from": src}
            for target, (seconds, src) in analysis.race_estimates(top).items()
        }
    out["note"] = (
        "Computed from activity files (GPS distance and timer time), not Garmin's official records."
        + (f" {pending} activities are not analyzed yet: call again to continue." if pending else "")
        + (f" {failed} downloads failed and will be retried." if failed else "")
    )
    if pending:
        out["pending"] = pending
    return out


@mcp.tool(annotations=READ)
async def garmin_get_readiness(date: str | None = None) -> dict[str, Any]:
    """How one day compares with the 7 days before it: sleep, HRV, resting HR, Body Battery, training load.

    Args:
        date: YYYY-MM-DD, default today. A source Garmin rejects is listed under "errors".
    """
    day, errors = parse_date(date), {}
    first, days = day - dt.timedelta(days=7), lambda n: day - dt.timedelta(days=n)
    sleep = await _fetch_range("get_daily_sleep_summaries", first, day, errors, "sleep")
    hrv = await _fetch_range("get_daily_hrv_summaries", first, day, errors, "hrv")
    daily = await _fetch_range("get_daily_summaries", first, day, errors, "daily_summaries")
    acts = await _fetch_activities(days(34), day, errors)

    today_hrv = next((h for h in hrv if _day_of(h) == day), {})
    low, high = _dig(today_hrv, "baseline", "balancedLow"), _dig(today_hrv, "baseline", "balancedUpper")
    hrv_metric = _compare(_series(hrv, "lastNightAvg"), day)
    if hrv_metric:
        hrv_metric |= analysis.clean(
            {"status": today_hrv.get("status"), "balanced_range": [low, high] if low and high else None}
        )
    load_7d = _load_between(acts, days(6), day)
    weekly_before = _load_between(acts, days(34), days(7)) / 4
    recent = [
        analysis.clean({
            "date": str(_day_of(a)), "name": a.get("activityName"),
            "type": _dig(a, "activityType", "typeKey"), "minutes": round((a.get("duration") or 0) / 60),
            "training_load": analysis.rounded(a.get("activityTrainingLoad")),
        })
        for a in acts
        if (d := _day_of(a)) and d >= days(2)
    ]
    training = {
        "recent_activities": recent, "load_7d": round(load_7d),
        "avg_weekly_load_prev_28d": round(weekly_before),
    }
    if "activities" in errors:
        training = {}
    elif weekly_before > 0:
        training["load_ratio"] = round(load_7d / weekly_before, 2)
    return analysis.clean({
        "date": day.isoformat(),
        "sleep_hours": _compare(_series(sleep, "sleepTimeSeconds", scale=1 / 3600), day),
        "hrv": hrv_metric,
        "resting_hr": _compare(_series(daily, "heartRate", "restingValue"), day),
        "body_battery_max": _compare(_series(daily, "bodyBattery", "maxValue"), day),
        "training": training,
        "errors": errors,
    })


def _training_periods(activities: list[dict], group_by: str) -> dict[str, dict[str, Any]]:
    periods: dict[str, dict[str, Any]] = {}
    for a in activities:
        if (day := _day_of(a)) is None:
            continue
        p = periods.setdefault(
            _period(day, group_by),
            {"activities": 0, "hours": 0, "km": 0, "training_load": 0, "by_type": {}},
        )
        key = _dig(a, "activityType", "typeKey") or "other"
        t = p["by_type"].setdefault(key, {"count": 0, "hours": 0, "km": 0})
        for part in (p, t):
            part["hours"] += (a.get("duration") or 0) / 3600
            part["km"] += (a.get("distance") or 0) / 1000
        p["activities"] += 1
        t["count"] += 1
        p["training_load"] += a.get("activityTrainingLoad") or 0
    for p in periods.values():
        p["training_load"] = round(p["training_load"])
        for part in (p, *p["by_type"].values()):
            part["hours"], part["km"] = round(part["hours"], 1), round(part["km"], 1)
            if not part["km"]:
                del part["km"]
    return periods


# metric -> (Garmin method, path to the value, scale)
WELLNESS = {
    "steps": ("get_daily_summaries", ("movement", "steps", "value"), 1),
    "resting_hr": ("get_daily_summaries", ("heartRate", "restingValue"), 1),
    "stress": ("get_daily_summaries", ("stress", "avgLevel"), 1),
    "body_battery_max": ("get_daily_summaries", ("bodyBattery", "maxValue"), 1),
    "sleep_hours": ("get_daily_sleep_summaries", ("sleepTimeSeconds",), 1 / 3600),
    "sleep_score": ("get_daily_sleep_summaries", ("sleepScores", "overall", "value"), 1),
    "hrv": ("get_daily_hrv_summaries", ("lastNightAvg",), 1),
}


async def _wellness_periods(
    start: dt.date, end: dt.date, group_by: str, errors: dict[str, str]
) -> dict[str, dict[str, Any]]:
    fetched = {}
    for method in dict.fromkeys(w[0] for w in WELLNESS.values()):  # each method once
        fetched[method] = await _fetch_range(method, start, end, errors, method)
    metrics = {k: _series(fetched[m], *path, scale=scale) for k, (m, path, scale) in WELLNESS.items()}
    periods: dict[str, dict[str, Any]] = {}
    for day in sorted({d for series in metrics.values() for d in series}):
        periods.setdefault(_period(day, group_by), {"days_with_data": 0})["days_with_data"] += 1
    for metric, series in metrics.items():
        groups: dict[str, list[float]] = {}
        for day, value in series.items():
            groups.setdefault(_period(day, group_by), []).append(value)
        for label, values in groups.items():
            periods[label][metric] = round(fmean(values)) if metric == "steps" else round(fmean(values), 1)
    return periods


@mcp.tool(annotations=READ)
async def garmin_summarize(
    kind: str = "wellness", group_by: str = "week", start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Weekly or monthly trends, from wellness data or from training activities.

    Args:
        kind: "wellness" (steps, resting HR, stress, Body Battery, sleep, HRV) or "training"
            (activities, hours, km, load).
        group_by: "week" (labelled by the Monday) or "month" (labelled YYYY-MM).
        start_date: YYYY-MM-DD, default 89 days before end_date.
        end_date: YYYY-MM-DD, default today. The range is at most 366 days.
    """
    if kind not in ("wellness", "training"):
        raise ToolError('kind must be "wellness" or "training".')
    if group_by not in ("week", "month"):
        raise ToolError('group_by must be "week" or "month".')
    start, end = _long_range(start_date, end_date, 90)
    errors: dict[str, str] = {}
    if kind == "training":
        periods = _training_periods(await _fetch_activities(start, end, errors), group_by)
    else:
        periods = await _wellness_periods(start, end, group_by, errors)
    return analysis.clean({
        "kind": kind, "group_by": group_by, "from": start.isoformat(), "to": end.isoformat(),
        "periods": [{"period": label, **periods[label]} for label in sorted(periods)],
        "errors": errors,
    })


@mcp.tool(annotations=READ)
async def garmin_get_daily_summary(date: str | None = None) -> dict[str, Any]:
    """Get Garmin's single-day summary including calorie balance and goals. Defaults to today."""
    return await _call("get", DAILY_SUMMARY_PATH,
                       params={"calendarDate": parse_date(date).isoformat()})


@mcp.tool(annotations=READ)
async def garmin_get_weight_entries(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Individual body composition entries, including multiple weigh-ins per day. Default 7 days."""
    start, end = _long_range(start_date, end_date, 7)
    entries = []
    while start <= end:
        stop = min(end, start + dt.timedelta(days=CHUNK_DAYS - 1))
        page = await _call("get", WEIGHT_ENTRIES_PATH.format(start=start, end=stop))
        entries.extend(page.get("results", []))
        start = stop + dt.timedelta(days=1)
    return normalize(entries)


def _report(start, end, errors, **data):
    result = analysis.clean(data)
    if not result:
        result = {"no_data": NO_DATA}
    return analysis.clean({"from": str(start), "to": str(end), "errors": errors, **result})


@mcp.tool(annotations=READ)
async def garmin_get_training_load(start_date: str | None = None, end_date: str | None = None) -> dict[str, Any]:
    """Daily rolling sums of reported activity load, not Garmin's proprietary scores. Default 28 days."""
    start, end = _long_range(start_date, end_date, 28)
    errors = {}
    acts = await _fetch_activities(start - 27 * trends.DAY, end, errors)
    if errors:
        return _report(start, end, errors)
    samples = [(_day_of(a), a.get("activityTrainingLoad")) for a in acts]
    return _report(start, end, errors, days=trends.rolling_load(samples, start, end))


@mcp.tool(annotations=READ)
async def garmin_get_training_distribution(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Sport balance by duration and reported HR zone seconds per sport. Default 28 days."""
    start, end = _long_range(start_date, end_date, 28)
    errors = {}
    activities = await _fetch_activities(start, end, errors)
    return _report(start, end, errors, sports=trends.distribution(activities))


async def _wellness_trends(start, end, errors, names):
    fetched, metrics = {}, {}
    for name in names:
        method, path, scale = WELLNESS[name]
        if method not in fetched:
            fetched[method] = await _fetch_range(method, start, end, errors, method)
        series = _series(fetched[method], *path, scale=scale)
        metrics[name] = trends.trend(series)
    return analysis.clean(metrics)


@mcp.tool(annotations=READ)
async def garmin_get_fitness_trends(start_date: str | None = None, end_date: str | None = None) -> dict[str, Any]:
    """First, latest, mean and change for VO2 max, resting HR, HRV and recorded thresholds. Default 90 days."""
    start, end = _long_range(start_date, end_date, 90)
    errors = {}
    metrics = await _wellness_trends(start, end, errors, ("resting_hr", "hrv"))
    vo2 = await _fetch_range("get_daily_vo2_max", start, end, errors, "vo2_max")
    for sport in ("generic", "cycling", "rowing"):
        series = {}
        for item in vo2:
            record = item.get(sport) or {}
            day = _day_of(record) or _day_of(item)
            value = record.get("vo2MaxPreciseValue") or record.get("vo2MaxValue")
            if day and value:
                series[day] = value
        if series:
            metrics[f"vo2_max_{sport}"] = trends.trend(series)
    activities = await _fetch_activities(start, end, errors)
    for field in ("lactateThresholdBpm", "maxFtp"):
        series = _series(list(reversed(activities)), field)
        if valid := {d: v for d, v in series.items() if v > 0}:
            metrics[field] = trends.trend(valid)
    return _report(start, end, errors, metrics=metrics)


@mcp.tool(annotations=READ)
async def garmin_get_recovery_trends(start_date: str | None = None, end_date: str | None = None) -> dict[str, Any]:
    """Observed sleep, HRV, resting HR, stress and Body Battery changes. Default 28 days."""
    start, end = _long_range(start_date, end_date, 28)
    errors = {}
    metrics = await _wellness_trends(start, end, errors, (k for k in WELLNESS if k != "steps"))
    return _report(start, end, errors, metrics=metrics)


async def _fit(activity_id):
    if activity_id <= 0:
        raise ToolError("activity_id must be a positive integer.")
    content = await _request("download_activity", activity_id)
    try:
        return await asyncio.to_thread(analysis.read_fit, content)
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _validate_ids(ids, minimum):
    if not minimum <= len(ids) <= MAX_DOWNLOADS or len(set(ids)) != len(ids) or min(ids) <= 0:
        raise ToolError(f"Provide {minimum} to {MAX_DOWNLOADS} distinct positive activity IDs.")


@mcp.tool(annotations=READ)
async def garmin_compare_activities(activity_ids: list[int]) -> dict[str, Any]:
    """Compare 2–40 same-sport FIT sessions in input order. Differences are relative to the first."""
    _validate_ids(activity_ids, 2)
    rows = []
    for activity_id in activity_ids:
        session = (await _fit(activity_id))["session"]
        sport = session.get("sport")
        if not sport or (rows and sport != rows[0]["sport"]):
            raise ToolError("Select activities with the same known FIT sport.")
        metrics = trends.performance(session)
        row = {"activity_id": activity_id, "sport": sport, "metrics": metrics}
        if rows:
            base = rows[0]["metrics"]
            row["change_from_first"] = {k: round(v - base[k], 3) for k, v in metrics.items() if k in base}
        rows.append(row)
    return {"activities": rows}


@mcp.tool(annotations=READ)
async def garmin_get_running_dynamics(activity_id: int) -> dict[str, Any]:
    """FIT running averages for step length, ground contact, vertical oscillation and cadence."""
    session = (await _fit(activity_id))["session"]
    if session.get("sport") != "running":
        raise ToolError("Select a running activity.")
    return normalize(analysis.clean({
        "step_length_mm": session.get("avg_step_length"),
        "ground_contact_ms": session.get("avg_stance_time"),
        "vertical_oscillation_mm": session.get("avg_vertical_oscillation"),
        "steps_per_minute": trends.performance(session).get("steps_per_minute"),
    }))


@mcp.tool(annotations=READ)
async def garmin_get_swimming_analysis(activity_id: int) -> dict[str, Any]:
    """FIT swim intervals, stroke distance and SWOLF per active pool length when recorded."""
    fit = await _fit(activity_id)
    if fit["session"].get("sport") != "swimming":
        raise ToolError("Select a swimming activity.")
    return normalize(trends.swimming(fit))


@mcp.tool(annotations=READ)
async def garmin_get_strength_progress(activity_ids: list[int]) -> dict[str, Any]:
    """Compare 1–40 FIT workouts in supplied order by exercise code, reps, max kg and volume (kg × reps)."""
    _validate_ids(activity_ids, 1)
    rows = []
    for activity_id in activity_ids:
        exercises = trends.strength((await _fit(activity_id))["sets"])
        row = {"activity_id": activity_id}
        if exercises:
            row["exercises"] = exercises
            if rows:
                baseline = rows[0].get("exercises", {})
                for key, values in exercises.items():
                    first = baseline.get(key)
                    if first and key != "unknown":
                        values["change_from_first"] = {
                            field: values[field] - first[field]
                            for field in ("sets", "reps", "max_weight_kg", "volume_kg")
                            if field in values and field in first
                        }
        else:
            row["no_data"] = NO_DATA
        rows.append(row)
    return {"activities": rows}


@mcp.tool(annotations=READ)
async def garmin_get_sleep_consistency(
    start_date: str | None = None, end_date: str | None = None
) -> dict[str, Any]:
    """Mean bedtime and duration with standard deviations. Assumes overnight sleep. Default 28 days."""
    start, end = _long_range(start_date, end_date, 28)
    errors = {}
    rows = await _fetch_range("get_daily_sleep_summaries", start, end, errors, "sleep")
    return _report(start, end, errors, **trends.sleep_consistency(rows))


@mcp.tool(annotations=READ)
async def garmin_get_energy_balance(start_date: str | None = None, end_date: str | None = None) -> dict[str, Any]:
    """Logged intake minus expenditure, with daily weight. One summary call per day, default 7, maximum 28."""
    start, end = _long_range(start_date, end_date, 7)
    if (end - start).days >= CHUNK_DAYS:
        raise ToolError("Energy balance supports up to 28 days per call.")
    errors, days, weights = {}, [], {}
    entries = await _section("get", WEIGHT_ENTRIES_PATH.format(start=start, end=end))
    if "error" in entries:
        errors["weight"] = entries["error"]
    for entry in sorted(entries.get("results", []), key=lambda x: x.get("timestampGMT") or 0):
        if (day := _day_of(entry)) and entry.get("weight"):
            weights[day] = entry["weight"]
    for offset in range((end - start).days + 1):
        day = start + offset * trends.DAY
        summary = await _section("get", DAILY_SUMMARY_PATH,
                                 params={"calendarDate": str(day)})
        if "error" in summary:
            errors[str(day)] = summary["error"]
        intake, spent = summary.get("consumedKilocalories"), summary.get("totalKilocalories")
        row = analysis.clean({"date": str(day), "logged_kcal": intake, "spent_kcal": spent,
                              "weight_raw": weights.get(day)})
        if intake and intake > 0 and spent is not None:
            row["balance_kcal"] = intake - spent
        days.append(row)
    return _report(start, end, errors, days=days, weight_raw=trends.trend(weights))


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
