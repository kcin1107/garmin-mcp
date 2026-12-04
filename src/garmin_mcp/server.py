"""FastMCP-style server (mcp 2.x ``MCPServer``) exposing Garmin Personal API data."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from garmin_personal_api import GarminPersonalApiError, HttpError
from garmin_personal_api.downloads import save_download
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from .garmin import GarminService

mcp = MCPServer("garmin")
service = GarminService()

DOWNLOAD_DIR = Path("~/Downloads/garmin").expanduser()
DEFAULT_RANGE_DAYS = 7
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
    text = (exc.response_text or "").strip().replace("\n", " ")[:300]
    return f"Garmin API returned HTTP {exc.status_code}" + (f": {text}" if text else "")


def normalize(value: Any) -> dict[str, Any]:
    """Make any Garmin response an object: None -> no_data, list -> results."""
    if value is None or value == [] or value == {}:
        return {"no_data": NO_DATA}
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {"results": value}
    return {"result": value}


async def _call(method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """Call a Garmin client method; convert failures to readable ToolErrors."""
    try:
        return normalize(await service.acall(method, *args, **kwargs))
    except HttpError as exc:
        raise ToolError(_http_message(exc)) from None
    except GarminPersonalApiError as exc:
        raise ToolError(f"Garmin error: {exc}") from None
    except OSError as exc:
        raise ToolError(f"Network or file error ({type(exc).__name__}).") from None


async def _section(method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """Like _call, but a non-401 HTTP error becomes {"error": ...} for that section."""
    try:
        return normalize(await service.acall(method, *args, **kwargs))
    except HttpError as exc:
        if exc.status_code == 401:
            raise ToolError(_http_message(exc)) from None
        return {"error": _http_message(exc)}
    except GarminPersonalApiError as exc:
        raise ToolError(f"Garmin error: {exc}") from None
    except OSError as exc:
        raise ToolError(f"Network or file error ({type(exc).__name__}).") from None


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
    content = await _call_bytes("download_activity", activity_id)
    try:
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        saved = save_download(content, destination)
    except GarminPersonalApiError as exc:
        if destination.exists():
            return existing
        raise ToolError(f"Garmin error: {exc}") from None
    except OSError as exc:
        raise ToolError(f"Cannot save download ({type(exc).__name__}).") from None
    return {"path": str(saved), "bytes": len(content)}


async def _call_bytes(method: str, *args: Any) -> bytes:
    try:
        return await service.acall(method, *args)
    except HttpError as exc:
        raise ToolError(_http_message(exc)) from None
    except GarminPersonalApiError as exc:
        raise ToolError(f"Garmin error: {exc}") from None
    except OSError as exc:
        raise ToolError(f"Network or file error ({type(exc).__name__}).") from None


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
