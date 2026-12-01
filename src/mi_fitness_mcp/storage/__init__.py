"""SQLite storage layer for Mi Fitness MCP."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..models import (
    BodyMeasurement,
    DailyActivity,
    DailyHealthMetric,
    DeviceInfo,
    HeartRateSample,
    SleepSession,
    SpO2Sample,
    StressSample,
    Workout,
)
from .migrations import LATEST_SCHEMA_VERSION, Migration, run_migrations

__all__ = ["Database", "LATEST_SCHEMA_VERSION", "Migration", "WriteOutcome", "run_migrations"]


class WriteOutcome(StrEnum):
    INSERTED = "inserted"
    UPDATED = "updated"
    UNCHANGED = "unchanged"


class Database:
    """SQLite database manager."""

    def __init__(self, db_path: Path | str, busy_timeout: int = 5000):
        """Initialize database.

        Args:
            db_path: Path to SQLite database file
        """
        self.db_path = Path(db_path)
        self.busy_timeout = busy_timeout
        self._batch_conn: sqlite3.Connection | None = None
        self._init_db()

    def _init_db(self) -> None:
        """Initialize database schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        with self._get_connection() as conn:
            run_migrations(conn, self.db_path)

    @contextmanager
    def _get_connection(self):
        """Get database connection with row factory."""
        conn = sqlite3.connect(self.db_path, timeout=self.busy_timeout / 1000)
        conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout}")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _device_key(device_id: str | None) -> str:
        return device_id or ""

    @contextmanager
    def batch_transaction(self):
        """Batch multiple upsert writes into a single SQLite transaction."""
        if self._batch_conn is not None:
            yield
            return
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._batch_conn = conn
            try:
                yield
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                self._batch_conn = None

    @staticmethod
    def _upsert_on_conn(
        conn: sqlite3.Connection,
        table: str,
        lookup: dict[str, Any],
        values: dict[str, Any],
        mutable_fields: tuple[str, ...],
        fallback_to_id: bool = False,
    ) -> WriteOutcome:
        where_clause = " AND ".join(f"{column} = ?" for column in lookup)
        existing = conn.execute(
            f"SELECT * FROM {table} WHERE {where_clause}", tuple(lookup.values())
        ).fetchone()
        matched_lookup = lookup
        if existing is None and fallback_to_id:
            matched_lookup = {"id": values["id"]}
            existing = conn.execute(
                f"SELECT * FROM {table} WHERE id = ?", (values["id"],)
            ).fetchone()
        if existing is None:
            columns = ", ".join(values)
            placeholders = ", ".join("?" for _ in values)
            conn.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )
            return WriteOutcome.INSERTED
        if all(existing[field] == values[field] for field in mutable_fields):
            return WriteOutcome.UNCHANGED
        assignments = ", ".join(f"{field} = ?" for field in mutable_fields)
        where_clause = " AND ".join(f"{column} = ?" for column in matched_lookup)
        conn.execute(
            f"UPDATE {table} SET {assignments}, updated_at = CURRENT_TIMESTAMP "
            f"WHERE {where_clause}",
            tuple(values[field] for field in mutable_fields)
            + tuple(matched_lookup.values()),
        )
        return WriteOutcome.UPDATED

    def _upsert_record(
        self,
        table: str,
        lookup: dict[str, Any],
        values: dict[str, Any],
        mutable_fields: tuple[str, ...],
        fallback_to_id: bool = False,
    ) -> WriteOutcome:
        if self._batch_conn is not None:
            return self._upsert_on_conn(
                self._batch_conn,
                table,
                lookup,
                values,
                mutable_fields,
                fallback_to_id=fallback_to_id,
            )
        with self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            outcome = self._upsert_on_conn(
                conn,
                table,
                lookup,
                values,
                mutable_fields,
                fallback_to_id=fallback_to_id,
            )
            if outcome is WriteOutcome.UNCHANGED:
                conn.rollback()
            else:
                conn.commit()
            return outcome

    def upsert_daily_activity(self, activity: DailyActivity) -> WriteOutcome:
        values = {
            "id": activity.id,
            "provider": activity.provider,
            "source_type": activity.source_type,
            "source_record_id": activity.source_record_id,
            "user_id": activity.user_id,
            "device_id": activity.device_id,
            "device_key": self._device_key(activity.device_id),
            "timezone": activity.timezone,
            "collected_at": activity.collected_at.isoformat() if activity.collected_at else None,
            "date": activity.date,
            "steps": activity.steps,
            "distance_m": activity.distance_m,
            "active_kcal": activity.active_kcal,
            "total_kcal": activity.total_kcal,
            "floors": activity.floors,
            "active_minutes": activity.active_minutes,
        }
        immutable = {"id", "provider", "source_type", "user_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record(
            "daily_activity",
            {
                "user_id": activity.user_id,
                "date": activity.date,
                "device_key": self._device_key(activity.device_id),
            },
            values,
            mutable,
            fallback_to_id=True,
        )

    def insert_daily_activity(self, activity: DailyActivity) -> bool:
        return self.upsert_daily_activity(activity) is WriteOutcome.INSERTED

    def upsert_sleep_session(self, sleep: SleepSession) -> WriteOutcome:
        values = {
            "id": sleep.id,
            "provider": sleep.provider,
            "source_type": sleep.source_type,
            "source_record_id": sleep.source_record_id,
            "user_id": sleep.user_id,
            "device_id": sleep.device_id,
            "timezone": sleep.timezone,
            "collected_at": sleep.collected_at.isoformat() if sleep.collected_at else None,
            "sleep_id": sleep.sleep_id,
            "local_date": sleep.local_date,
            "start_at": sleep.start_at.isoformat(),
            "end_at": sleep.end_at.isoformat(),
            "go_bed_at": sleep.go_bed_at.isoformat() if sleep.go_bed_at else None,
            "leave_bed_at": sleep.leave_bed_at.isoformat() if sleep.leave_bed_at else None,
            "duration_minutes": sleep.duration_minutes,
            "time_asleep_minutes": sleep.time_asleep_minutes,
            "time_awake_minutes": sleep.time_awake_minutes,
            "sleep_score": sleep.sleep_score,
            "sleep_efficiency": sleep.sleep_efficiency,
            "avg_hr": sleep.avg_hr,
            "min_hr": sleep.min_hr,
            "max_hr": sleep.max_hr,
            "avg_spo2": sleep.avg_spo2,
            "min_spo2": sleep.min_spo2,
            "max_spo2": sleep.max_spo2,
            "avg_breath_rate": sleep.avg_breath_rate,
            "is_nap": int(sleep.is_nap),
            "stages": json.dumps([stage.model_dump() for stage in sleep.stages], sort_keys=True),
            "segments": json.dumps(sleep.segments, sort_keys=True),
        }
        immutable = {"id", "provider", "source_type", "user_id", "sleep_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record(
            "sleep_sessions",
            {"user_id": sleep.user_id, "sleep_id": sleep.sleep_id},
            values,
            mutable,
        )

    def insert_sleep_session(self, sleep: SleepSession) -> bool:
        return self.upsert_sleep_session(sleep) is WriteOutcome.INSERTED

    def upsert_workout(self, workout: Workout) -> WriteOutcome:
        values = {
            "id": workout.id,
            "provider": workout.provider,
            "source_type": workout.source_type,
            "source_record_id": workout.source_record_id,
            "user_id": workout.user_id,
            "device_id": workout.device_id,
            "timezone": workout.timezone,
            "collected_at": workout.collected_at.isoformat() if workout.collected_at else None,
            "workout_id": workout.workout_id,
            "local_date": workout.local_date or workout.start_at.date().isoformat(),
            "activity_type": workout.activity_type,
            "sport_category": workout.sport_category,
            "start_at": workout.start_at.isoformat(),
            "end_at": workout.end_at.isoformat(),
            "duration_minutes": workout.duration_minutes,
            "distance_m": workout.distance_m,
            "calories_kcal": workout.calories_kcal,
            "avg_heart_rate_bpm": workout.avg_heart_rate_bpm,
            "max_heart_rate_bpm": workout.max_heart_rate_bpm,
            "avg_pace_sec_per_km": workout.avg_pace_sec_per_km,
            "max_pace_sec_per_km": workout.max_pace_sec_per_km,
            "total_steps": workout.total_steps,
            "extended_metrics": json.dumps(workout.extended_metrics, sort_keys=True),
            "raw_payload": json.dumps(workout.raw_payload, sort_keys=True),
            "metadata": json.dumps(workout.metadata, sort_keys=True),
        }
        immutable = {"id", "provider", "source_type", "user_id", "workout_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record(
            "workouts",
            {"user_id": workout.user_id, "workout_id": workout.workout_id},
            values,
            mutable,
        )

    def insert_workout(self, workout: Workout) -> bool:
        return self.upsert_workout(workout) is WriteOutcome.INSERTED

    def upsert_body_measurement(self, measurement: BodyMeasurement) -> WriteOutcome:
        values = {
            "id": measurement.id,
            "provider": measurement.provider,
            "source_type": measurement.source_type,
            "source_record_id": measurement.source_record_id,
            "user_id": measurement.user_id,
            "device_id": measurement.device_id,
            "device_key": self._device_key(measurement.device_id),
            "timezone": measurement.timezone,
            "collected_at": (
                measurement.collected_at.isoformat() if measurement.collected_at else None
            ),
            "timestamp": measurement.timestamp.isoformat(),
            "timestamp_utc": measurement.timestamp.isoformat(),
            "local_date": measurement.local_date,
            "weight_kg": measurement.weight_kg,
            "bmi": measurement.bmi,
            "body_fat_pct": measurement.body_fat_pct,
            "muscle_mass_kg": measurement.muscle_mass_kg,
            "water_pct": measurement.water_pct,
            "bone_mass_kg": measurement.bone_mass_kg,
            "visceral_fat_score": measurement.visceral_fat_score,
            "basal_metabolism_kcal": measurement.basal_metabolism_kcal,
            "metabolic_age": measurement.metabolic_age,
        }
        immutable = {"id", "provider", "source_type", "user_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record(
            "body_measurements",
            {
                "user_id": measurement.user_id,
                "timestamp": measurement.timestamp.isoformat(),
                "device_key": self._device_key(measurement.device_id),
            },
            values,
            mutable,
            fallback_to_id=True,
        )

    def insert_body_measurement(self, measurement: BodyMeasurement) -> bool:
        return self.upsert_body_measurement(measurement) is WriteOutcome.INSERTED

    def upsert_heart_rate_sample(self, sample: HeartRateSample) -> WriteOutcome:
        values = {
            "id": sample.id,
            "provider": sample.provider,
            "source_type": sample.source_type,
            "source_record_id": sample.source_record_id,
            "user_id": sample.user_id,
            "device_id": sample.device_id,
            "timezone": sample.timezone,
            "collected_at": sample.collected_at.isoformat() if sample.collected_at else None,
            "timestamp": sample.timestamp.isoformat(),
            "timestamp_utc": sample.timestamp.isoformat(),
            "local_date": sample.local_date,
            "bpm": sample.bpm,
            "sample_type": sample.sample_type,
            "metadata": json.dumps(sample.metadata, sort_keys=True),
        }
        immutable = {"id", "provider", "source_type", "user_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record("heart_rate_samples", {"id": sample.id}, values, mutable)

    def insert_heart_rate_sample(self, sample: HeartRateSample) -> bool:
        return self.upsert_heart_rate_sample(sample) is WriteOutcome.INSERTED

    def upsert_spo2_sample(self, sample: SpO2Sample) -> WriteOutcome:
        values = {
            "id": sample.id,
            "provider": sample.provider,
            "source_type": sample.source_type,
            "source_record_id": sample.source_record_id,
            "user_id": sample.user_id,
            "device_id": sample.device_id,
            "timezone": sample.timezone,
            "collected_at": sample.collected_at.isoformat() if sample.collected_at else None,
            "timestamp": sample.timestamp.isoformat(),
            "timestamp_utc": sample.timestamp.isoformat(),
            "local_date": sample.local_date,
            "spo2_pct": sample.spo2_pct,
            "sample_type": sample.sample_type,
            "metadata": json.dumps(sample.metadata, sort_keys=True),
        }
        immutable = {"id", "provider", "source_type", "user_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record("spo2_samples", {"id": sample.id}, values, mutable)

    def insert_spo2_sample(self, sample: SpO2Sample) -> bool:
        return self.upsert_spo2_sample(sample) is WriteOutcome.INSERTED

    def upsert_stress_sample(self, sample: StressSample) -> WriteOutcome:
        values = {
            "id": sample.id,
            "provider": sample.provider,
            "source_type": sample.source_type,
            "source_record_id": sample.source_record_id,
            "user_id": sample.user_id,
            "device_id": sample.device_id,
            "timezone": sample.timezone,
            "collected_at": sample.collected_at.isoformat() if sample.collected_at else None,
            "timestamp": sample.timestamp.isoformat(),
            "timestamp_utc": sample.timestamp.isoformat(),
            "local_date": sample.local_date,
            "stress_score": sample.stress_score,
            "level": sample.level,
            "sample_type": sample.sample_type,
            "metadata": json.dumps(sample.metadata, sort_keys=True),
        }
        immutable = {"id", "provider", "source_type", "user_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record("stress_samples", {"id": sample.id}, values, mutable)

    def insert_stress_sample(self, sample: StressSample) -> bool:
        return self.upsert_stress_sample(sample) is WriteOutcome.INSERTED

    def upsert_daily_metric(self, metric: DailyHealthMetric) -> WriteOutcome:
        device_key = self._device_key(metric.device_id)
        values = {
            "id": metric.id,
            "provider": metric.provider,
            "source_type": metric.source_type,
            "source_record_id": metric.source_record_id,
            "user_id": metric.user_id,
            "device_id": metric.device_id,
            "device_key": device_key,
            "timezone": metric.timezone,
            "collected_at": metric.collected_at.isoformat() if metric.collected_at else None,
            "date": metric.date,
            "metric_key": metric.metric_key,
            "value": metric.value,
            "unit": metric.unit,
            "payload": json.dumps(metric.payload, sort_keys=True),
        }
        immutable = {"id", "provider", "source_type", "user_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record(
            "daily_metrics",
            {
                "user_id": metric.user_id,
                "date": metric.date,
                "metric_key": metric.metric_key,
                "device_key": device_key,
            },
            values,
            mutable,
            fallback_to_id=True,
        )

    def insert_daily_metric(self, metric: DailyHealthMetric) -> bool:
        return self.upsert_daily_metric(metric) is WriteOutcome.INSERTED

    def upsert_device(
        self, device: DeviceInfo, user_id: str, provider: str = "mi_fitness"
    ) -> WriteOutcome:
        values = {
            "id": f"{provider}_device_{user_id}_{device.device_id}",
            "provider": provider,
            "user_id": user_id,
            "device_id": device.device_id,
            "device_name": device.device_name,
            "device_type": device.device_type,
            "model": device.model,
            "firmware_version": device.firmware_version,
            "battery_level": device.battery_level,
            "is_active": int(device.is_active) if device.is_active is not None else None,
            "capabilities": json.dumps(device.capabilities, sort_keys=True),
            "metadata": json.dumps(device.metadata, sort_keys=True),
            "last_sync_at": device.last_sync_at.isoformat() if device.last_sync_at else None,
        }
        immutable = {"id", "provider", "user_id", "device_id"}
        mutable = tuple(field for field in values if field not in immutable)
        return self._upsert_record(
            "devices",
            {"user_id": user_id, "device_id": device.device_id},
            values,
            mutable,
        )

    def update_sync_state(
        self,
        data_type: str,
        last_record_ts: datetime | None = None,
        provider: str = "mi_fitness",
        user_id: str = "unknown",
    ) -> None:
        self.update_sync_success(
            data_type=data_type,
            high_watermark=last_record_ts.isoformat() if last_record_ts else None,
            records_count=0,
            provider=provider,
            user_id=user_id,
        )

    def update_sync_success(
        self,
        data_type: str,
        high_watermark: str | None,
        records_count: int,
        provider: str = "mi_fitness",
        user_id: str = "unknown",
    ) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO sync_state (
                    provider, user_id, data_type, last_sync_at, last_record_timestamp,
                    records_count, last_success_at, high_watermark, last_error
                ) VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, ?, CURRENT_TIMESTAMP, ?, NULL)
                ON CONFLICT(provider, user_id, data_type) DO UPDATE SET
                    last_sync_at = CURRENT_TIMESTAMP,
                    last_record_timestamp = COALESCE(
                        excluded.last_record_timestamp, sync_state.last_record_timestamp
                    ),
                    records_count = excluded.records_count,
                    last_success_at = CURRENT_TIMESTAMP,
                    high_watermark = COALESCE(
                        excluded.high_watermark, sync_state.high_watermark
                    ),
                    last_error = NULL
                """,
                (
                    provider,
                    user_id,
                    data_type,
                    high_watermark,
                    records_count,
                    high_watermark,
                ),
            )
            conn.commit()

    def update_sync_failure(
        self,
        data_type: str,
        error: str,
        provider: str = "mi_fitness",
        user_id: str = "unknown",
    ) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO sync_state (provider, user_id, data_type, last_error)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(provider, user_id, data_type) DO UPDATE SET
                    last_error = excluded.last_error
                """,
                (provider, user_id, data_type, error),
            )
            conn.commit()

    def get_sync_state(
        self,
        data_type: str,
        provider: str = "mi_fitness",
        user_id: str = "unknown",
    ) -> dict[str, Any] | None:
        """Get sync state for a data type."""
        with self._get_connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM sync_state
                WHERE provider = ? AND user_id = ? AND data_type = ?
                """,
                (provider, user_id, data_type),
            ).fetchone()
            return dict(row) if row else None

    def query_daily_activity(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """Query daily activity records."""
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM daily_activity
                WHERE user_id = ? AND date >= ? AND date <= ?
                ORDER BY date
                """,
                (user_id, start_date, end_date),
            ).fetchall()
            return [dict(row) for row in rows]

    def query_sleep_sessions(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """Query sleep session records."""
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sleep_sessions
                WHERE user_id = ?
                AND COALESCE(local_date, date(start_at)) >= ?
                AND COALESCE(local_date, date(start_at)) <= ?
                ORDER BY start_at
                """,
                (user_id, start_date, end_date),
            ).fetchall()
            return [dict(row) for row in rows]

    def query_workouts(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """Query workout records."""
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM workouts
                WHERE user_id = ?
                AND COALESCE(local_date, date(start_at)) >= ?
                AND COALESCE(local_date, date(start_at)) <= ?
                ORDER BY start_at
                """,
                (user_id, start_date, end_date),
            ).fetchall()
            return [dict(row) for row in rows]

    def _query_timestamped_table(
        self,
        table: str,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        with self._get_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM {table}
                WHERE user_id = ?
                AND COALESCE(local_date, date(timestamp)) >= ?
                AND COALESCE(local_date, date(timestamp)) <= ?
                ORDER BY timestamp
                """,
                (user_id, start_date, end_date),
            ).fetchall()
            return [dict(row) for row in rows]

    def query_body_measurements(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """Query body measurement records."""
        return self._query_timestamped_table(
            "body_measurements", user_id, start_date, end_date
        )

    def query_heart_rate_samples(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        return self._query_timestamped_table(
            "heart_rate_samples", user_id, start_date, end_date
        )

    def query_spo2_samples(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """Query blood oxygen saturation samples."""
        return self._query_timestamped_table("spo2_samples", user_id, start_date, end_date)

    def query_stress_samples(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """Query stress measurement samples."""
        return self._query_timestamped_table("stress_samples", user_id, start_date, end_date)

    def query_daily_metrics(
        self,
        user_id: str,
        start_date: str,
        end_date: str,
        metric_keys: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Query normalized daily wellness and readiness metrics."""
        with self._get_connection() as conn:
            if metric_keys:
                placeholders = ", ".join("?" for _ in metric_keys)
                rows = conn.execute(
                    f"""
                    SELECT * FROM daily_metrics
                    WHERE user_id = ? AND date >= ? AND date <= ?
                    AND metric_key IN ({placeholders})
                    ORDER BY date, metric_key
                    """,
                    (user_id, start_date, end_date, *metric_keys),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM daily_metrics
                    WHERE user_id = ? AND date >= ? AND date <= ?
                    ORDER BY date, metric_key
                    """,
                    (user_id, start_date, end_date),
                ).fetchall()
            return [dict(row) for row in rows]

    def query_devices(self, user_id: str) -> list[dict[str, Any]]:
        """Query synced wearable devices for a user."""
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM devices
                WHERE user_id = ?
                ORDER BY COALESCE(is_active, 0) DESC, updated_at DESC
                """,
                (user_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_data_coverage(self, user_id: str) -> list[dict[str, Any]]:
        """Get data coverage statistics across all tracked health tables."""
        coverage_sources = (
            ("daily_activity", "daily_activity", "date"),
            ("sleep", "sleep_sessions", "COALESCE(local_date, date(start_at))"),
            ("workouts", "workouts", "COALESCE(local_date, date(start_at))"),
            ("body_measurements", "body_measurements", "date(timestamp)"),
            ("heart_rate", "heart_rate_samples", "date(timestamp)"),
            ("spo2", "spo2_samples", "COALESCE(local_date, date(timestamp))"),
            ("stress", "stress_samples", "COALESCE(local_date, date(timestamp))"),
            ("daily_metrics", "daily_metrics", "date"),
        )
        with self._get_connection() as conn:
            results = []
            for data_type, table, date_expr in coverage_sources:
                row = conn.execute(
                    f"""
                    SELECT
                        MIN({date_expr}) as first_date,
                        MAX({date_expr}) as last_date,
                        COUNT(DISTINCT {date_expr}) as days_with_data
                    FROM {table}
                    WHERE user_id = ?
                    """,
                    (user_id,),
                ).fetchone()
                if row and row["first_date"]:
                    results.append({"data_type": data_type, **dict(row)})
            return results

    def get_sole_user_id(self) -> str | None:
        """Return the sole cached non-placeholder user_id from sync_state, if unique."""
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT user_id
                FROM sync_state
                WHERE user_id IS NOT NULL AND user_id != 'unknown'
                """
            ).fetchall()
        if len(rows) == 1:
            return str(rows[0]["user_id"])
        return None
