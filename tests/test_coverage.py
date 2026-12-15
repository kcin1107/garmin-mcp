"""Exercise the actual SDK routes offline. GARMIN_OPENAPI can point to a fresh JSON export."""
import asyncio
import inspect
import json
import os
from pathlib import Path
import re
from unittest.mock import Mock

from garmin_personal_api import GarminPersonalApiClient

from garmin_mcp import server
from garmin_mcp.garmin import GarminService


def canonical(path):
    return re.sub(r"\{[^}]+\}|\d{4}-\d\d-\d\d|123456789", "{}", path)


def test_api_coverage(monkeypatch, tmp_path):
    paths = Path(__file__).with_name("personal-api-paths.txt").read_text().splitlines()
    if spec := os.getenv("GARMIN_OPENAPI"):
        paths = [p for p, ops in json.loads(Path(spec).read_text())["paths"].items() if "get" in ops]
    client = GarminPersonalApiClient("offline")
    response = Mock(content=b"test")
    response.json.return_value = []
    request = Mock(return_value=response)
    monkeypatch.setattr(client, "_get_response", request)
    service = GarminService(lambda _: "offline", lambda _: client)
    monkeypatch.setattr(server, "service", service)
    monkeypatch.setattr(server, "DOWNLOAD_DIR", tmp_path)
    methods = {n for n, _ in inspect.getmembers(GarminPersonalApiClient, inspect.isfunction)
               if not n.startswith("_") and n not in {"close", "get", "update_bearer_token"}}
    invoked = Mock(wraps=service.call)
    monkeypatch.setattr(service, "call", invoked)
    derived = {"get_day", "get_readiness", "summarize", "get_personal_bests", "analyze_activity",
               "get_training_load", "get_training_distribution", "get_fitness_trends",
               "compare_activities", "get_recovery_trends", "get_running_dynamics",
               "get_swimming_analysis", "get_strength_progress", "get_sleep_consistency",
               "get_energy_balance"}
    with client:
        for tool in asyncio.run(server.mcp.list_tools()):
            if tool.name.removeprefix("garmin_") in derived:
                continue
            fn = getattr(server, tool.name)
            args = [123456789] if "activity_id" in inspect.signature(fn).parameters else []
            asyncio.run(fn(*args))
    assert methods == {c.args[0] for c in invoked.call_args_list} - {"get"}
    assert {canonical(p) for p in paths} == {canonical(c.args[0]) for c in request.call_args_list}
