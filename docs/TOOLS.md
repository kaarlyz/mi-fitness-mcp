# MCP Tools & Data Reference

All tools return a JSON envelope with `"status": "ok"` or `"status": "error"`. Query tools read from the local SQLite cache (`"source": "cache"`) for fast, offline-capable queries, while `sync_data`, `get_profile`, and `get_health_highlights` talk to the Xiaomi Mi Fitness cloud API when connected.

## Supported Data Types (`SYNC_DATA_TYPES`)

- `daily_activity` — daily steps, distance, active calories, floors, active minutes
- `sleep` — sleep sessions, sleep stages (`deep`, `light`, `rem`, `awake`), naps, sleep score, efficiency, respiratory rate, sleep HR & SpO2
- `workouts` — official Xiaomi workout sessions (sport/activity type, duration, distance, calories, pace, cadence, speed, elevation, HR zones, training effect/load, recovery time, VO2 max)
- `body_measurements` — weight, BMI, body fat %, muscle mass, water %, bone mass, visceral fat, basal metabolism
- `heart_rate` — continuous & single HR samples (`resting`, `active`, `passive`, `workout`, `single`, `abnormal`)
- `spo2` — blood oxygen saturation samples (`auto`, `single`, `sleep`)
- `stress` — stress score samples (`auto`, `single`, `high_alert`) and load distribution
- `daily_metrics` — daily band/watch summary metrics (`resting_heart_rate`, `vo2_max`, `training_load`, `pai`, `vitality`, `valid_stand`, `intensity`, `energy`, `floors`, `body_momentum`, `light_sensitivity_value`)

## Tool Catalog (17 Tools)

### Connection & Sync
- **`get_connection_status`** — Check mode, live cloud connectivity, masked account ID, last sync timestamp, and synced data types.
- **`sync_data`** — Sync selected or all data types (`data_types?`, `start_date?`, `end_date?`, `force_full_sync?`). Partial success returns `status: "ok"` alongside `failed_data_types`; total failure returns `status: "error"`.
- **`get_data_coverage`** — Show earliest date, latest date, and number of days with cached data per `data_type`.
- **`get_profile`** — Return masked user profile, configured timezone, and bound wearable devices (queries cloud when connected).

### Daily Activity, Metrics & Highlights
- **`get_daily_summary`** — Daily activity summaries (`date?`, or `start_date` + `end_date`).
- **`query_metric_series`** — Aggregated time series (`metric` [required], `start_date`, `end_date`, `granularity`: `day|week|month`, `aggregation`: `sum|avg|min|max|latest`).
  - Supported metrics: `steps`, `distance_m`, `active_kcal`, `floors`, `active_minutes`, `weight_kg`, `sleep_minutes`, `sleep_score`, `sleep_efficiency`, `avg_breath_rate`, `spo2_pct`, `stress_score`, `resting_heart_rate`, `vo2_max`, `training_load`, `pai`, `vitality`, `valid_stand`, `intensity`, `energy`, `body_momentum`, `light_sensitivity_value`.
- **`query_daily_metrics`** — Query daily band/watch metrics (`start_date`, `end_date`, `metrics?`).
- **`get_health_highlights`** — Fetch Xiaomi Health precomputed summary highlights and multi-week trends from the cloud.

### Sleep, Heart Rate, SpO2, Stress & Body
- **`query_sleep`** — Sleep sessions, stages, respiratory rate, SpO2, HR, and efficiency (`start_date`, `end_date`, `include_segments?`, `include_naps?`).
- **`query_heart_rate`** — Heart rate samples (`start_date`, `end_date`, `sample_type?`, `limit?`).
- **`query_spo2`** — Blood oxygen saturation samples and summary stats (`start_date`, `end_date`, `sample_type?`, `limit?`).
- **`query_stress`** — Stress scores and relaxation/load distribution (`start_date`, `end_date`, `sample_type?`, `limit?`).
- **`query_body_measurements`** — Weight and body composition history (`start_date`, `end_date`, `metrics?`, `latest_only?`).

### Workouts
- **`query_workouts`** — Filter workout sessions (`start_date`, `end_date`, `activity_types?`, `min_duration?`, `min_distance_km?`).
- **`summarize_workouts`** — Aggregate workout volume by `activity_type` or ISO `week`.
- **`get_workout_records`** — Personal records for a date range (`start_date`, `end_date`, `activity_type?`).
- **`compare_workout_periods`** — Compare workout totals across two periods (`first_start_date`, `first_end_date`, `second_start_date`, `second_end_date`).
