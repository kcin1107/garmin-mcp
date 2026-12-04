"""Tests with a fake Garmin client (no network)."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from garmin_personal_api import GarminPersonalApiError, HttpError
from mcp.server.mcpserver.exceptions import ToolError

from garmin_mcp import server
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
    return svc


def run(coro):
    return asyncio.run(coro)


def last_call():
    return FakeClient.instances[-1].calls[-1]


def test_tool_count_and_annotations():
    tools = run(server.mcp.list_tools())
    assert len(tools) == 27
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
    with pytest.raises(ToolError, match="HTTP 500: server broke"):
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
    assert out["hrv"] == {"error": "Garmin API returned HTTP 404: nope"}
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
    with pytest.raises(ToolError, match="bad thing"):
        run(server.garmin_get_activity(1))
