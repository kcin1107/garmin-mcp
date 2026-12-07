# garmin-mcp

An MCP server that lets Claude (or any MCP client) read your Garmin Connect data: sleep, HRV, Body Battery,
stress, steps, heart rate, workouts and more. It runs locally over stdio and uses Garmin's official
[Personal API client](https://github.com/garmin/connect-personal-api-python).

All tools are read-only, except one that downloads activity files.

## Setup

You need [uv](https://docs.astral.sh/uv/) and a Garmin Connect Personal API key.

1. Create a key on the [Personal API Token page](https://connect.garmin.com/app/settings/personalApiToken)
   in Garmin Connect.
2. Save it to `~/.config/garmin/connect-personal-api-key` (the file holds only the key), or set
   `GARMIN_PERSONAL_API_KEY`.
3. Add the server to your MCP client. For Claude Desktop, put this in `claude_desktop_config.json`:

   ```json
   {
     "mcpServers": {
       "Garmin": {
         "command": "/opt/homebrew/bin/uvx",
         "args": ["--from", "git+https://github.com/kcin1107/garmin-mcp@v0.2.0", "garmin-mcp"]
       }
     }
   }
   ```

   Use the absolute path to `uvx` (`which uvx` prints it). uv installs the pinned release on first start.

Restart the client and ask something like "How did I sleep this week?"

## Tools

| Area | Tools |
|---|---|
| Overview | `garmin_get_day`, `garmin_get_daily_summaries`, `garmin_get_profile` |
| Sleep | `garmin_get_sleep`, `garmin_get_sleep_summaries` |
| HRV | `garmin_get_hrv`, `garmin_get_hrv_summaries` |
| Daily health | `garmin_get_body_battery`, `garmin_get_stress`, `garmin_get_steps`, `garmin_get_heart_rate`, `garmin_get_heart_rate_zones`, `garmin_get_spo2`, `garmin_get_hydration` |
| Fitness | `garmin_get_vo2_max`, `garmin_get_fitness_age` |
| Body | `garmin_get_weight`, `garmin_get_weight_goals` |
| Nutrition | `garmin_get_food_log` |
| Cycle | `garmin_get_menstrual_cycle`, `garmin_get_menstrual_day` |
| Analysis | `garmin_analyze_activity`, `garmin_get_personal_bests`, `garmin_get_readiness`, `garmin_summarize` |
| Activities | `garmin_search_activities`, `garmin_get_activity`, `garmin_get_activity_workouts`, `garmin_get_activity_types`, `garmin_get_wellness_activities`, `garmin_download_activity` |

`garmin_get_day` returns a full overview of one day in a single call. `garmin_download_activity` saves the
file to `~/Downloads/garmin/<activity_id>.zip` and never overwrites an existing file.

The analysis tools do their own math. `garmin_analyze_activity` downloads one activity file and returns splits,
best efforts, best power, pace drift, time in zones, laps and strength sets. `garmin_get_personal_bests` ranks your
fastest times over standard distances and, for running, estimates race times. It reads your activity files, so its
numbers can differ from Garmin's official records. `garmin_get_readiness` compares one day with the 7 days before it.
`garmin_summarize` gives weekly or monthly wellness or training totals. Results of the file analysis are cached in
`~/.cache/garmin-mcp/`, and a call downloads at most 40 new files, so call again if it reports pending activities.

Garmin's Personal API has no endpoints for Training Readiness, Training Status, race predictions or personal
records, so this server can't return Garmin's own versions of them.

## Details

Dates use `YYYY-MM-DD`. Single-day tools default to today, and range tools default to the last 7 days.

The library caches the bearer token in `~/.config/garmin/connect-personal-api-bearer-token.json`. When Garmin
answers with HTTP 401, the server fetches a new token and retries once. Error messages never contain your key
or token.

## Development

```bash
git clone https://github.com/kcin1107/garmin-mcp.git
cd garmin-mcp
uv run --frozen pytest -q
```

The tests use a fake client and make no network calls. To run your local copy, point the client at `uv` with
`["run", "--directory", "/path/to/garmin-mcp", "--frozen", "garmin-mcp"]`.

## License

MIT, see [LICENSE](LICENSE).
