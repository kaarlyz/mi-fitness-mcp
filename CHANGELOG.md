# Changelog

## Unreleased

### Added & Improved
- **Extended Xiaomi Band / Watch metrics**:
  - `sleep` synchronization and `query_sleep` tool (stages, naps, sleep score, efficiency, respiratory rate, sleep HR & SpO2, segments)
  - `spo2` synchronization and `query_spo2` tool (`auto`, `single`, `sleep`)
  - `stress` synchronization and `query_stress` tool (`auto`, `single`, `high_alert`, relaxation/load distribution)
  - `daily_metrics` synchronization and `query_daily_metrics` tool (`resting_heart_rate`, `vo2_max`, `training_load`, `pai`, `vitality`, `valid_stand`, `intensity`, `energy`, `floors`, `body_momentum`, `light_sensitivity_value`)
  - `get_health_highlights` tool for Xiaomi Health precomputed summary highlights and multi-week trends
  - `query_metric_series` expanded across activity, body, sleep, SpO2, stress, and daily metrics (22 metrics)
  - Bound wearable device tracking (`devices` table & `get_profile` device listing)
- **HTTP transport (`--transport http`)**:
  - Added Starlette/Uvicorn ASGI transport supporting Streamable HTTP (`/mcp`) and Legacy SSE (`/sse` + `/messages`)
  - Token protection via secret path prefix (`/t/<token>/mcp`, `/t/<token>/sse`), `Authorization: Bearer`, `X-API-Key`, or `?token=`, plus `/healthz` and OAuth discovery 404 handling
- **Cross-distro portability & CLI UX**:
  - Automatic fallback when OS keyring / Secret Service is unavailable (such as tiling WMs, headless Linux, SSH, or containers): falls back to `MI_FITNESS_USER_ID`/`MI_FITNESS_PASS_TOKEN` env vars or restricted `credentials.json` (`chmod 600`)
  - Added `--timezone` and `--credential-store` flags to `setup`, preserving existing `timezone`/`database_path`/`busy_timeout` on re-setup
  - Added `mi-fitness-mcp paths` command to inspect XDG file paths and active credential backend
  - Unified all CLI output in English and eliminated spurious deprecated-key warnings on newly saved `config.json` files
  - Added structured guides in `docs/` (`SETUP.md`, `DISTRO_MIGRATION.md`, `TOOLS.md`) and `examples/`

## 0.2.0

- Preserved the `mi-fitness-mcp` CLI (`serve`, `setup`, `doctor`, `sync`), existing MCP tool names/arguments, and `status: ok|error` envelopes
- Added hidden token entry, masked account IDs, and sanitized diagnostics
- Added global/EU region discovery and persisted the accepted Mi Fitness backend
- Added versioned SQLite migrations, idempotent upserts, scoped sync watermarks, and configurable `busy_timeout`
- Added official Xiaomi workout synchronization and `query_workouts`, `summarize_workouts`, `get_workout_records`, `compare_workout_periods`
- Added shared `RuntimeContext` lifecycle management and expanded test/CI coverage

## 0.1.0

- Initial standalone `mi-fitness-mcp` repository
- Xiaomi auth via `userId + passToken`
- Basic cloud sync for daily activity, heart rate, calories, and body measurements
