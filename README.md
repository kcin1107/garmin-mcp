# garmin-mcp

An MCP server that lets Claude (or any MCP client) read your Garmin Connect data: sleep, HRV, Body Battery,
stress, steps, heart rate, workouts and more. It runs locally over stdio and uses Garmin's official
[Personal API client](https://github.com/garmin/connect-personal-api-python).

All tools are read-only, except one that downloads activity files.

## Local setup

Version **0.5.0** includes 43 tools. See the [changelog](CHANGELOG.md) for changes.
Use the local checkout if the release tag is unavailable.

You need [uv](https://docs.astral.sh/uv/) and a Garmin Connect Personal API key.

1. Create a key on the [Personal API Token page](https://connect.garmin.com/app/settings/personalApiToken)
   in Garmin Connect.
2. Save it to `~/.config/garmin/connect-personal-api-key` (the file holds only the key), or set
   `GARMIN_PERSONAL_API_KEY`.
3. Add the server to your MCP client. For Claude Desktop, put one of these configurations in
   `claude_desktop_config.json`. Replace the paths with the output of `which uv` and the absolute path
   to your checkout.

   **Local checkout (43 tools)**

   ```json
   {
     "mcpServers": {
       "Garmin": {
         "command": "/opt/homebrew/bin/uv",
         "args": ["run", "--directory", "/path/to/garmin-mcp", "--frozen", "garmin-mcp"]
       }
     }
   }
   ```

   **Pinned installation (requires the v0.5.0 Git tag)**

   ```json
   {
     "mcpServers": {
       "Garmin": {
         "command": "/opt/homebrew/bin/uvx",
         "args": ["--from", "git+https://github.com/kcin1107/garmin-mcp@v0.5.0", "garmin-mcp"]
       }
     }
   }
   ```

   Use the absolute path to `uvx` (`which uvx` prints it). uv installs the pinned release on first start.

Restart the client and ask something like "How did I sleep this week?"

## Tools

| Area | Tools |
|---|---|
| Overview | `garmin_get_day`, `garmin_get_daily_summary`, `garmin_get_daily_summaries`, `garmin_get_profile` |
| Sleep | `garmin_get_sleep`, `garmin_get_sleep_summaries` |
| HRV | `garmin_get_hrv`, `garmin_get_hrv_summaries` |
| Daily health | `garmin_get_body_battery`, `garmin_get_stress`, `garmin_get_steps`, `garmin_get_heart_rate`, `garmin_get_heart_rate_zones`, `garmin_get_spo2`, `garmin_get_hydration` |
| Fitness | `garmin_get_vo2_max`, `garmin_get_fitness_age` |
| Body | `garmin_get_weight_entries`, `garmin_get_weight`, `garmin_get_weight_goals` |
| Nutrition | `garmin_get_food_log` |
| Cycle | `garmin_get_menstrual_cycle`, `garmin_get_menstrual_day` |
| Analysis | `garmin_analyze_activity`, `garmin_get_personal_bests`, `garmin_get_readiness`, `garmin_summarize` |
| Training | `garmin_get_training_load`, `garmin_get_training_distribution`, `garmin_get_fitness_trends`, `garmin_compare_activities` |
| Recovery | `garmin_get_recovery_trends`, `garmin_get_sleep_consistency`, `garmin_get_energy_balance` |
| Sport analysis | `garmin_get_running_dynamics`, `garmin_get_swimming_analysis`, `garmin_get_strength_progress` |
| Activities | `garmin_search_activities`, `garmin_get_activity`, `garmin_get_activity_workouts`, `garmin_get_activity_types`, `garmin_get_wellness_activities`, `garmin_download_activity` |

`garmin_get_day` returns a full overview of one day in a single call. `garmin_download_activity` saves the
file to `~/Downloads/garmin/<activity_id>.zip` and never overwrites an existing file.

The analysis tools do their own math. `garmin_analyze_activity` downloads one activity file and returns splits,
best efforts, best power, pace drift, time in zones, laps and strength sets. `garmin_get_personal_bests` ranks your
fastest times over standard distances and, for running, estimates race times. It reads your activity files, so its
numbers can differ from Garmin's official records. `garmin_get_readiness` compares one day with the 7 days before it.
`garmin_summarize` gives weekly or monthly wellness or training totals. Personal best effort times are cached in
`~/.cache/garmin-mcp/`, and a call downloads at most 40 new files, so call again if it reports pending activities.

Garmin's Personal API has no endpoints for Training Readiness, Training Status, race predictions or personal
records, so this server can't return Garmin's own versions of them.

### Using the 0.5.0 tools

- **Daily data** — `garmin_get_daily_summary` returns the single-date Garmin response, including
  calorie goals. `garmin_get_weight_entries` preserves multiple weigh-ins on the same day.
- **Training** — Ask for the last 28 days of rolling load or time by sport and heart rate zone.
  Load sums the available per-activity values over 7 and 28 days. Missing values are counted,
  and gaps suppress the week-over-week comparison. Zone times depend on activity summary fields.
- **Trends** — Fitness defaults to 90 days and recovery to 28. Each metric reports its first
  and latest observations, change, mean and sample count. Missing dates are skipped.
  Sleep consistency groups overnight bedtimes across midnight using a noon cutoff.
- **Activity files** — Find IDs with `garmin_search_activities`. Compare 2–40 activities of one sport
  or supply 1–40 strength sessions in chronological order. Changes use the first session as the
  baseline. Strength volume uses recorded weights and reps. Running dynamics and swim analysis
  each take one ID. SWOLF adds seconds and strokes for each active length. Compare like pool lengths.
  These tools download files in memory on each call. Use single-sport files for session metrics.
- **Energy** — Requests one summary per day for up to 28 days (default 7). The balance is logged
  intake minus expenditure. Missing or zero intake yields no balance. Partial food logs can
  understate intake. The latest daily weight stays in Garmin's original units (`weight_raw`).

Range inputs are inclusive. Check `errors` for incomplete results. Availability varies by device and activity.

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

### API coverage

The offline suite checks all 26 dedicated methods of the pinned SDK and two additional GET routes
against [the 28-path inventory](tests/personal-api-paths.txt) from a
[November 21, 2026 Swagger reference](https://github.com/jpinho/garmin-skills/blob/main/skills/garmin-connect/references/endpoints.md).
It exercises actual SDK routing with mocked HTTP responses. To compare a newer JSON export from
[Garmin Swagger](https://developer.garmin.com/gc-developer-program/personal/swagger-docs/), run

```bash
GARMIN_OPENAPI=/path/to/openapi.json uv run --frozen pytest -q tests/test_coverage.py
```

A difference fails the check. Review changed paths and response schemas before updating the snapshot.

### Optional live check

Run `uv run --frozen python -m garmin_mcp.validate_live` with network access and your local
Garmin credentials. This contacts Garmin, uses yesterday and the prior six days for date-based
queries, and picks activity IDs from the latest 100 activities. It can download multiple FIT files.
Downloads and personal bests use a temporary directory. The SDK still uses its usual token cache.

The check prints tool names and statuses only. OK means a serializable response, EMPTY means
no recorded data, and SKIP means no suitable activity was found. The additional `check_` lines compare FIT distance, timer time,
heart rate, cadence and pace with activity summaries, plus rolling load, mean sleep and logged
energy balance with Garmin source values. SKIP means the reference is unavailable or incomplete.
An entirely skipped set of comparisons does not establish accuracy. MISMATCH, failures and partial
results return a nonzero exit code. This checks API fields independently of the Connect user interface.

Local FIT analysis limits decompressed FIT files to 64 MiB and per-second resampling to
seven days of timer time to bound memory use.

## After 0.5.0

The 0.5.0 command uses local stdio. A separate [remote deployment preview](deploy/remote/README.md)
uses Streamable HTTP, Docker Compose, HTTPS and a single-account bearer token.
It has not been tested on a deployed Docker host.

## License

MIT, see [LICENSE](LICENSE).
