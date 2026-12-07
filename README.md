# garmin-mcp

A small local [MCP](https://modelcontextprotocol.io) server for your Garmin data. It is a thin layer over Garmin's
official Personal API client (`garmin-connect-personal-api-python`) and Anthropic's `mcp` SDK, over stdio.
It exposes 27 `garmin_*` tools: a one-call day overview (`garmin_get_day`), sleep, HRV, Body Battery, stress,
steps, heart rate, SpO2, VO2 Max, weight, nutrition, menstrual cycle, activity search/details and activity
file download. Everything is read-only except `garmin_download_activity`, which saves
`~/Downloads/garmin/<activity_id>.zip` and never overwrites.

Not available (Garmin's Personal API does not offer them): Training Readiness, Training Status, race
predictions, personal records.

## Conventions
- Dates are `YYYY-MM-DD`. Single-day tools default to today; range tools default to the last 7 days ending today.
- Start after end, or a malformed date, is rejected with a clear message.
- Empty answers return `{"no_data": "..."}`; list answers are wrapped as `{"results": [...]}`.
- On HTTP 401 a fresh bearer token is fetched once and the call retried. Other Garmin errors are returned as readable
  tool errors; the key and token are never included.

## Authentication
The Personal API key is read by the library from `GARMIN_PERSONAL_API_KEY` or
`~/.config/garmin/connect-personal-api-key`. The bearer token is cached by the library in
`~/.config/garmin/connect-personal-api-bearer-token.json` (shared with the `gc-personal` CLI).

## Run
    uv run --directory /path/to/garmin-mcp --frozen garmin-mcp

Example Claude desktop config entry (use the absolute path to `uv`):

    "Garmin": {"command": "/opt/homebrew/bin/uv",
               "args": ["run", "--directory", "/path/to/garmin-mcp", "--frozen", "garmin-mcp"]}

## Checks
    uv lock && uv run --frozen pytest -q
    uv run --frozen python -c "import asyncio; from garmin_mcp.server import mcp; print(len(asyncio.run(mcp.list_tools())))"   # 27

Dependencies are pinned exactly in `pyproject.toml`; `uv.lock` is checked in. Note that `mcp` 2.x renamed
`FastMCP` to `MCPServer` (`mcp.server.mcpserver`).

## License
MIT, see [LICENSE](LICENSE).
