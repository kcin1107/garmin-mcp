# Changelog

## Unreleased

- Remove the remote deployment preview. The server runs locally over stdio only.

## 0.5.0

This release brings the local stdio server from 31 to 43 tools.

- Retrieve a single-day summary and individual weight entries through two additional Garmin routes.
- Compare activity files, examine training load and time in heart rate zones, and track fitness and recovery.
- Analyze running dynamics, pool lengths and SWOLF, strength volume, overnight sleep consistency and logged calorie balance.
- Calculate aerobic decoupling as the percentage decrease in speed per heartbeat relative to the first half. Previous results used the second half as the denominator.
- Strip upstream response text from errors, stop repeated pages and persistent authentication failures, and handle damaged personal best caches.
- Add an offline API coverage test and an optional live check that compares derived metrics with Garmin source fields.

Existing stdio configurations continue to work. For a pinned Git install, change the tag to `v0.5.0` once available.

## 0.2.0

Added FIT analysis, personal bests, readiness comparisons and weekly or monthly summaries.
