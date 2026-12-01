"""Query service for retrieving data from database."""

import json
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Any

from mi_fitness_mcp.storage import Database


class QueryService:
    """Service for querying fitness data from local database."""

    def __init__(self, db: Database, user_id: str):
        """Initialize query service.

        Args:
            db: Database instance
            user_id: User identifier
        """
        self.db = db
        self.user_id = user_id

    def get_daily_summaries(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        """Get daily activity summaries for date range."""
        records = self.db.query_daily_activity(self.user_id, start_date, end_date)

        # Group by date and aggregate
        summaries = {}
        for record in records:
            date = record["date"]
            if date not in summaries:
                summaries[date] = {
                    "date": date,
                    "steps": 0,
                    "distance_m": 0,
                    "active_kcal": 0,
                    "total_kcal": 0,
                    "floors": 0,
                    "active_minutes": 0,
                }

            summaries[date]["steps"] += record.get("steps", 0)
            summaries[date]["distance_m"] += record.get("distance_m", 0)
            summaries[date]["active_kcal"] += record.get("active_kcal", 0)
            if record.get("total_kcal"):
                summaries[date]["total_kcal"] += record["total_kcal"]
            if record.get("floors"):
                summaries[date]["floors"] += record["floors"]
            if record.get("active_minutes"):
                summaries[date]["active_minutes"] += record["active_minutes"]

        return list(summaries.values())

    def get_metric_series(
        self,
        metric: str,
        start_date: str,
        end_date: str,
        granularity: str = "day",
        aggregation: str = "sum",
    ) -> list[dict[str, Any]]:
        """Get time series for an activity, body, sleep, blood oxygen, stress, or daily metric."""
        daily_metric_aliases = {
            "resting_hr_bpm": "resting_heart_rate",
            "resting_heart_rate": "resting_heart_rate",
            "vo2_max": "vo2_max",
            "training_load": "training_load",
            "pai": "pai",
            "vitality": "vitality",
            "valid_stand": "valid_stand",
            "intensity": "intensity",
            "energy": "energy",
            "body_momentum": "body_momentum",
            "light_sensitivity_value": "light_sensitivity_value",
        }

        if metric == "weight_kg":
            records = self.get_body_measurements(start_date, end_date, metrics=[metric])
            date_field = "local_date"
            series = [
                {
                    "date": str(record.get(date_field) or record["timestamp"])[:10],
                    "value": record[metric],
                }
                for record in records
                if record.get(metric) is not None
            ]
        elif metric in ("sleep_minutes", "sleep_score", "sleep_efficiency", "avg_breath_rate"):
            sessions = self.db.query_sleep_sessions(self.user_id, start_date, end_date)
            field = "time_asleep_minutes" if metric == "sleep_minutes" else metric
            series = [
                {
                    "date": str(row.get("local_date") or row["end_at"])[:10],
                    "value": row[field],
                }
                for row in sessions
                if row.get(field) is not None
            ]
        elif metric == "spo2_pct":
            rows = self.db.query_spo2_samples(self.user_id, start_date, end_date)
            series = [
                {
                    "date": str(row.get("local_date") or row["timestamp"])[:10],
                    "value": row["spo2_pct"],
                }
                for row in rows
            ]
        elif metric == "stress_score":
            rows = self.db.query_stress_samples(self.user_id, start_date, end_date)
            series = [
                {
                    "date": str(row.get("local_date") or row["timestamp"])[:10],
                    "value": row["stress_score"],
                }
                for row in rows
            ]
        elif metric in daily_metric_aliases:
            canonical = daily_metric_aliases[metric]
            rows = self.db.query_daily_metrics(
                self.user_id, start_date, end_date, metric_keys=[canonical]
            )
            series = [{"date": row["date"], "value": row["value"]} for row in rows]
        else:
            records = self.get_daily_summaries(start_date, end_date)
            series = [
                {"date": str(record["date"])[:10], "value": record[metric]}
                for record in records
                if record.get(metric) is not None
            ]

        # Apply aggregation if needed
        if granularity == "day":
            series = self._aggregate_by_day(series, aggregation)
        elif granularity == "week":
            series = self._aggregate_by_week(series, aggregation)
        elif granularity == "month":
            series = self._aggregate_by_month(series, aggregation)

        return series

    def _aggregate_by_day(
        self,
        series: list[dict[str, Any]],
        aggregation: str,
    ) -> list[dict[str, Any]]:
        days: dict[str, list[float]] = {}
        for item in series:
            days.setdefault(item["date"], []).append(item["value"])

        result = []
        for day, values in sorted(days.items()):
            if aggregation == "avg":
                value = sum(values) / len(values)
            elif aggregation == "min":
                value = min(values)
            elif aggregation == "max":
                value = max(values)
            elif aggregation == "latest":
                value = values[-1]
            else:
                value = sum(values)
            result.append({"date": day, "value": value})
        return result

    def _aggregate_by_week(
        self,
        series: list[dict[str, Any]],
        aggregation: str,
    ) -> list[dict[str, Any]]:
        """Aggregate daily series by week."""
        weeks = {}

        for item in series:
            date = datetime.strptime(item["date"], "%Y-%m-%d")
            # Get week start (Monday)
            week_start = date - timedelta(days=date.weekday())
            week_key = week_start.strftime("%Y-%m-%d")

            if week_key not in weeks:
                weeks[week_key] = []
            weeks[week_key].append(item["value"])

        result = []
        for week_key, values in sorted(weeks.items()):
            if aggregation == "sum":
                value = sum(values)
            elif aggregation == "avg":
                value = sum(values) / len(values)
            elif aggregation == "min":
                value = min(values)
            elif aggregation == "max":
                value = max(values)
            elif aggregation == "latest":
                value = values[-1]
            else:
                value = sum(values)

            result.append({"date": week_key, "value": value})

        return result

    def _aggregate_by_month(
        self,
        series: list[dict[str, Any]],
        aggregation: str,
    ) -> list[dict[str, Any]]:
        """Aggregate daily series by month."""
        months = {}

        for item in series:
            date = datetime.strptime(item["date"], "%Y-%m-%d")
            month_key = date.strftime("%Y-%m")

            if month_key not in months:
                months[month_key] = []
            months[month_key].append(item["value"])

        result = []
        for month_key, values in sorted(months.items()):
            if aggregation == "sum":
                value = sum(values)
            elif aggregation == "avg":
                value = sum(values) / len(values)
            elif aggregation == "min":
                value = min(values)
            elif aggregation == "max":
                value = max(values)
            elif aggregation == "latest":
                value = values[-1]
            else:
                value = sum(values)

            result.append({"date": month_key + "-01", "value": value})

        return result

    def get_sleep_sessions(
        self,
        start_date: str,
        end_date: str,
        include_naps: bool = True,
        include_segments: bool = False,
    ) -> list[dict[str, Any]]:
        """Get sleep sessions for date range."""
        records = self.db.query_sleep_sessions(self.user_id, start_date, end_date)

        sessions = []
        for record in records:
            is_nap = bool(record.get("is_nap"))
            if not include_naps and is_nap:
                continue

            stages = []
            if record.get("stages"):
                with suppress(json.JSONDecodeError, TypeError):
                    stages = json.loads(record["stages"])

            session: dict[str, Any] = {
                "sleep_id": record["sleep_id"],
                "local_date": record.get("local_date") or str(record["end_at"])[:10],
                "start_at": record["start_at"],
                "end_at": record["end_at"],
                "duration_minutes": record["duration_minutes"],
                "time_asleep_minutes": record["time_asleep_minutes"],
                "time_awake_minutes": record["time_awake_minutes"],
                "sleep_score": record.get("sleep_score"),
                "is_nap": is_nap,
                "stages": stages,
            }
            for optional in (
                "go_bed_at",
                "leave_bed_at",
                "sleep_efficiency",
                "avg_hr",
                "min_hr",
                "max_hr",
                "avg_spo2",
                "min_spo2",
                "max_spo2",
                "avg_breath_rate",
                "device_id",
            ):
                if record.get(optional) is not None:
                    session[optional] = record[optional]
            if include_segments and record.get("segments"):
                with suppress(json.JSONDecodeError, TypeError):
                    session["segments"] = json.loads(record["segments"])

            sessions.append(session)

        return sessions

    def summarize_sleep(
        self,
        start_date: str,
        end_date: str,
        include_segments: bool = False,
        include_naps: bool = True,
    ) -> dict[str, Any]:
        """Get sleep sessions alongside aggregate sleep statistics."""
        sessions = self.get_sleep_sessions(
            start_date,
            end_date,
            include_naps=include_naps,
            include_segments=include_segments,
        )
        night_sessions = [s for s in sessions if not s["is_nap"]]
        scores = [s["sleep_score"] for s in night_sessions if s.get("sleep_score") is not None]
        avg_asleep = (
            round(sum(s["time_asleep_minutes"] for s in night_sessions) / len(night_sessions), 1)
            if night_sessions
            else 0.0
        )
        return {
            "sessions": sessions,
            "summary": {
                "total_sessions": len(sessions),
                "night_sessions": len(night_sessions),
                "nap_sessions": len(sessions) - len(night_sessions),
                "avg_night_asleep_minutes": avg_asleep,
                "avg_sleep_score": round(sum(scores) / len(scores), 1) if scores else None,
            },
        }

    def get_workouts(
        self,
        start_date: str,
        end_date: str,
        activity_types: list[str] | None = None,
        min_duration: int | None = None,
        min_distance_km: float | None = None,
    ) -> list[dict[str, Any]]:
        """Get workouts for date range with optional filters."""
        records = self.db.query_workouts(self.user_id, start_date, end_date)

        workouts = []
        for record in records:
            # Apply filters
            if activity_types and record["activity_type"].lower() not in [
                t.lower() for t in activity_types
            ]:
                continue

            if min_duration and record.get("duration_minutes", 0) < min_duration:
                continue

            if min_distance_km:
                distance_km = (record.get("distance_m") or 0) / 1000
                if distance_km < min_distance_km:
                    continue

            workouts.append(
                {
                    "workout_id": record["workout_id"],
                    "local_date": record.get("local_date"),
                    "activity_type": record["activity_type"],
                    "sport_category": record.get("sport_category"),
                    "start_at": record["start_at"],
                    "end_at": record["end_at"],
                    "duration_minutes": record["duration_minutes"],
                    "distance_m": record.get("distance_m"),
                    "calories_kcal": record.get("calories_kcal"),
                    "avg_heart_rate_bpm": record.get("avg_heart_rate_bpm"),
                    "max_heart_rate_bpm": record.get("max_heart_rate_bpm"),
                    "avg_pace_sec_per_km": record.get("avg_pace_sec_per_km"),
                    "max_pace_sec_per_km": record.get("max_pace_sec_per_km"),
                    "total_steps": record.get("total_steps"),
                    "extended_metrics": (
                        json.loads(record["extended_metrics"])
                        if record.get("extended_metrics")
                        else {}
                    ),
                    "raw_payload": (
                        json.loads(record["raw_payload"]) if record.get("raw_payload") else {}
                    ),
                }
            )

        return workouts

    def summarize_workouts(
        self, start_date: str, end_date: str, group_by: str = "activity_type"
    ) -> dict[str, Any]:
        workouts = self.get_workouts(start_date, end_date)
        groups: dict[str, dict[str, Any]] = {}
        for workout in workouts:
            if group_by == "week":
                workout_date = datetime.fromisoformat(
                    str(workout.get("local_date") or workout["start_at"])
                )
                year, week, _ = workout_date.isocalendar()
                key = f"{year}-W{week:02d}"
            else:
                key = str(workout["activity_type"])
            group = groups.setdefault(
                key,
                {
                    "workout_count": 0,
                    "duration_minutes": 0,
                    "distance_m": 0.0,
                    "calories_kcal": 0.0,
                },
            )
            group["workout_count"] += 1
            group["duration_minutes"] += workout["duration_minutes"] or 0
            group["distance_m"] += workout["distance_m"] or 0
            group["calories_kcal"] += workout["calories_kcal"] or 0

        totals = {
            "workout_count": len(workouts),
            "duration_minutes": sum(workout["duration_minutes"] or 0 for workout in workouts),
            "distance_m": sum(workout["distance_m"] or 0 for workout in workouts),
            "calories_kcal": sum(workout["calories_kcal"] or 0 for workout in workouts),
        }
        return {"start_date": start_date, "end_date": end_date, "totals": totals, "groups": groups}

    def get_workout_records(
        self, start_date: str, end_date: str, activity_type: str | None = None
    ) -> dict[str, Any]:
        workouts = self.get_workouts(
            start_date,
            end_date,
            activity_types=[activity_type] if activity_type else None,
        )
        metrics = {
            "longest_duration": "duration_minutes",
            "longest_distance": "distance_m",
            "most_calories": "calories_kcal",
            "highest_avg_heart_rate": "avg_heart_rate_bpm",
        }
        records = {}
        for label, field in metrics.items():
            candidates = [workout for workout in workouts if workout.get(field) is not None]
            if candidates:
                winner = max(candidates, key=lambda workout: workout[field])
                records[label] = {"value": winner[field], "workout": winner}
        return {"start_date": start_date, "end_date": end_date, "records": records}

    def compare_workout_periods(
        self,
        first_start_date: str,
        first_end_date: str,
        second_start_date: str,
        second_end_date: str,
    ) -> dict[str, Any]:
        first = self.summarize_workouts(first_start_date, first_end_date)["totals"]
        second = self.summarize_workouts(second_start_date, second_end_date)["totals"]
        changes = {}
        for metric in first:
            delta = second[metric] - first[metric]
            changes[metric] = {
                "absolute": delta,
                "percent": round(delta / first[metric] * 100, 1) if first[metric] else None,
            }
        return {"first_period": first, "second_period": second, "changes": changes}

    def get_body_measurements(
        self,
        start_date: str,
        end_date: str,
        metrics: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Get body measurements for date range."""
        records = self.db.query_body_measurements(self.user_id, start_date, end_date)

        measurements = []
        for record in records:
            measurement = {
                "timestamp": record["timestamp"],
                "local_date": record.get("local_date"),
                "weight_kg": record["weight_kg"],
            }

            # Add optional metrics
            optional_fields = [
                "bmi",
                "body_fat_pct",
                "muscle_mass_kg",
                "water_pct",
                "bone_mass_kg",
                "visceral_fat_score",
                "basal_metabolism_kcal",
                "metabolic_age",
            ]

            for field in optional_fields:
                if record.get(field) is not None:
                    measurement[field] = record[field]

            # Filter metrics if specified
            if metrics:
                filtered = {
                    "timestamp": measurement["timestamp"],
                    "local_date": measurement["local_date"],
                }
                for metric in metrics:
                    if metric in measurement:
                        filtered[metric] = measurement[metric]
                measurement = filtered

            measurements.append(measurement)

        return measurements

    def get_heart_rate_samples(
        self,
        start_date: str,
        end_date: str,
        sample_type: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        records = self.db.query_heart_rate_samples(self.user_id, start_date, end_date)

        samples = []
        for record in records:
            if sample_type and record.get("sample_type") != sample_type:
                continue
            item: dict[str, Any] = {
                "timestamp": record["timestamp"],
                "bpm": record["bpm"],
                "sample_type": record.get("sample_type", "passive"),
            }
            if record.get("metadata"):
                with suppress(json.JSONDecodeError, TypeError):
                    parsed_meta = json.loads(record["metadata"])
                    if parsed_meta:
                        item["metadata"] = parsed_meta
            samples.append(item)

        if limit is not None:
            return samples[:limit]
        return samples

    def get_spo2_samples(
        self,
        start_date: str,
        end_date: str,
        sample_type: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Get blood oxygen (SpO2) samples and summary stats."""
        rows = self.db.query_spo2_samples(self.user_id, start_date, end_date)
        samples = [
            {
                "timestamp": row["timestamp"],
                "local_date": row.get("local_date") or str(row["timestamp"])[:10],
                "spo2_pct": row["spo2_pct"],
                "sample_type": row.get("sample_type", "auto"),
            }
            for row in rows
            if not sample_type or row.get("sample_type") == sample_type
        ]
        values = [s["spo2_pct"] for s in samples]
        limited = samples[:limit] if limit is not None else samples
        return {
            "samples": limited,
            "count": len(limited),
            "summary": {
                "total_samples": len(samples),
                "avg_spo2_pct": round(sum(values) / len(values), 1) if values else None,
                "min_spo2_pct": min(values) if values else None,
                "max_spo2_pct": max(values) if values else None,
            },
        }

    def get_stress_samples(
        self,
        start_date: str,
        end_date: str,
        sample_type: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Get stress score samples and zone breakdown."""
        rows = self.db.query_stress_samples(self.user_id, start_date, end_date)
        samples = [
            {
                "timestamp": row["timestamp"],
                "local_date": row.get("local_date") or str(row["timestamp"])[:10],
                "stress_score": row["stress_score"],
                "level": row["level"],
                "sample_type": row.get("sample_type", "auto"),
            }
            for row in rows
            if not sample_type or row.get("sample_type") == sample_type
        ]
        scores = [s["stress_score"] for s in samples]
        level_counts: dict[str, int] = {"relax": 0, "low": 0, "medium": 0, "high": 0}
        for sample in samples:
            lvl = sample["level"]
            level_counts[lvl] = level_counts.get(lvl, 0) + 1
        limited = samples[:limit] if limit is not None else samples
        return {
            "samples": limited,
            "count": len(limited),
            "summary": {
                "total_samples": len(samples),
                "avg_stress_score": round(sum(scores) / len(scores), 1) if scores else None,
                "min_stress_score": min(scores) if scores else None,
                "max_stress_score": max(scores) if scores else None,
                "level_counts": level_counts,
            },
        }

    def get_daily_metrics(
        self,
        start_date: str,
        end_date: str,
        metrics: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Get normalized daily wellness and readiness metrics."""
        rows = self.db.query_daily_metrics(
            self.user_id, start_date, end_date, metric_keys=metrics
        )
        results = []
        for row in rows:
            entry: dict[str, Any] = {
                "date": row["date"],
                "metric_key": row["metric_key"],
                "value": row["value"],
            }
            if row.get("unit") is not None:
                entry["unit"] = row["unit"]
            if row.get("device_id") is not None:
                entry["device_id"] = row["device_id"]
            if row.get("payload"):
                with suppress(json.JSONDecodeError, TypeError):
                    parsed_payload = json.loads(row["payload"])
                    if parsed_payload:
                        entry["payload"] = parsed_payload
            results.append(entry)
        return results

    def get_devices(self) -> list[dict[str, Any]]:
        """Get stored device profiles for the user."""
        rows = self.db.query_devices(self.user_id)
        devices: list[dict[str, Any]] = []
        for row in rows:
            meta = {}
            caps = []
            if row.get("metadata"):
                with suppress(json.JSONDecodeError, TypeError):
                    meta = json.loads(row["metadata"])
            if row.get("capabilities"):
                with suppress(json.JSONDecodeError, TypeError):
                    caps = json.loads(row["capabilities"])
            devices.append(
                {
                    "device_id": row["device_id"],
                    "device_name": row.get("device_name"),
                    "device_type": row.get("device_type"),
                    "model": row["model"],
                    "firmware_version": row.get("firmware_version"),
                    "battery_level": row.get("battery_level"),
                    "is_active": bool(row["is_active"]) if row.get("is_active") is not None else None,
                    "capabilities": caps,
                    "metadata": meta,
                }
            )
        return devices

    def get_data_coverage(self, data_types: list[str] | None = None) -> list[dict[str, Any]]:
        """Get data coverage information."""
        coverage = self.db.get_data_coverage(self.user_id)

        if data_types:
            coverage = [c for c in coverage if c["data_type"] in data_types]

        return coverage
