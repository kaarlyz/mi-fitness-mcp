"""Sync service for importing data from adapters to database."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import datetime
from typing import Any, cast

from ..adapters.base import DataAdapter
from ..auth import sanitize_diagnostic
from ..storage import Database, WriteOutcome

logger = logging.getLogger(__name__)
_FLUSH_BATCH_SIZE = 1000


class SyncService:
    """Service for synchronizing data from adapters to local database."""

    def __init__(self, adapter: DataAdapter, db: Database):
        """Initialize sync service.

        Args:
            adapter: Data source adapter
            db: Database instance
        """
        self.adapter = adapter
        self.db = db

    async def _iterate_records(self, records: Any) -> AsyncIterator[Any]:
        if hasattr(records, "__aiter__"):
            async for record in records:
                yield record
            return

        for record in records:
            yield record

    def _record_outcome(self, outcome: WriteOutcome, counts: dict[str, int]) -> None:
        counts[outcome.value] += 1

    def _flush_chunk(
        self,
        chunk: list[Any],
        upsert_fn: Any,
        counts: dict[str, int],
        ts_fn: Any,
        last_ts: datetime | None,
    ) -> datetime | None:
        batch_factory = getattr(self.db, "batch_transaction", None)
        batch_ctx = batch_factory() if callable(batch_factory) else nullcontext()
        with batch_ctx:
            for item in chunk:
                self._record_outcome(upsert_fn(item), counts)
                if ts_fn is not None:
                    item_ts = ts_fn(item)
                    if last_ts is None or item_ts > last_ts:
                        last_ts = item_ts
        return last_ts

    async def _sync_devices_best_effort(self, user_id: str) -> None:
        get_devices = getattr(self.adapter, "get_devices", None)
        if not callable(get_devices):
            return
        try:
            devices = await get_devices()
            for device in devices or []:
                self.db.upsert_device(device, user_id=user_id, provider="mi_fitness")
        except Exception as exc:
            logger.debug("Skipping optional device metadata sync: %s", exc)

    async def sync_data_type(
        self,
        data_type: str,
        start_date: str | None = None,
        end_date: str | None = None,
        force_full: bool = False,
    ) -> dict[str, Any]:
        """Synchronize a specific data type.

        Args:
            data_type: Type of data to sync (daily_activity, sleep, workouts, body_measurements)
            start_date: Start date (YYYY-MM-DD), defaults to 30 days ago
            end_date: End date (YYYY-MM-DD), defaults to today
            force_full: Force full sync ignoring last sync state

        Returns:
            Dict with sync statistics
        """
        if not self.adapter.is_connected():
            raise RuntimeError("Adapter not connected")

        # Get last sync state for incremental sync
        last_record_ts = None
        user_id = self.adapter.get_user_id() or "unknown"
        if not force_full:
            state = cast(Any, self.db).get_sync_state(data_type, "mi_fitness", user_id)
            if state and state.get("high_watermark"):
                high_watermark = state["high_watermark"]
                if data_type in ("daily_activity", "daily_metrics"):
                    start_date = high_watermark[:10]
                else:
                    last_record_ts = datetime.fromisoformat(high_watermark)

        if not end_date:
            end_date = datetime.now().strftime("%Y-%m-%d")
        if not start_date:
            start_date = last_record_ts.strftime("%Y-%m-%d") if last_record_ts else "2020-01-01"

        counts = {"inserted": 0, "updated": 0, "unchanged": 0}
        last_ts = None

        sync_handlers: dict[str, tuple[str, Any, Any]] = {
            "daily_activity": (
                "iter_daily_activity",
                self.db.upsert_daily_activity,
                None,
            ),
            "sleep": (
                "iter_sleep_sessions",
                self.db.upsert_sleep_session,
                lambda item: item.end_at,
            ),
            "workouts": (
                "iter_workouts",
                self.db.upsert_workout,
                lambda item: item.start_at,
            ),
            "body_measurements": (
                "iter_body_measurements",
                self.db.upsert_body_measurement,
                lambda item: item.timestamp,
            ),
            "heart_rate": (
                "iter_heart_rate",
                self.db.upsert_heart_rate_sample,
                lambda item: item.timestamp,
            ),
            "spo2": (
                "iter_spo2",
                self.db.upsert_spo2_sample,
                lambda item: item.timestamp,
            ),
            "stress": (
                "iter_stress",
                self.db.upsert_stress_sample,
                lambda item: item.timestamp,
            ),
            "daily_metrics": (
                "iter_daily_metrics",
                self.db.upsert_daily_metric,
                None,
            ),
        }

        try:
            handler = sync_handlers.get(data_type)
            if handler is None:
                raise ValueError(f"Unknown data type: {data_type}")
            iter_attr, upsert_fn, ts_fn = handler
            iterator_fn = getattr(self.adapter, iter_attr)
            records = iterator_fn(start_date, end_date)
            chunk: list[Any] = []
            try:
                async for item in self._iterate_records(records):
                    chunk.append(item)
                    if len(chunk) >= _FLUSH_BATCH_SIZE:
                        last_ts = self._flush_chunk(chunk, upsert_fn, counts, ts_fn, last_ts)
                        chunk.clear()
            finally:
                if chunk:
                    last_ts = self._flush_chunk(chunk, upsert_fn, counts, ts_fn, last_ts)
            await self._sync_devices_best_effort(user_id)
        except Exception as exc:
            error = sanitize_diagnostic(
                exc,
                user_id=user_id,
                pass_token=getattr(self.adapter, "pass_token", None),
            )
            cast(Any, self.db).update_sync_failure(
                data_type, error, "mi_fitness", user_id
            )
            raise

        high_watermark = (
            end_date if data_type in ("daily_activity", "daily_metrics") else None
        )
        if last_ts is not None:
            high_watermark = last_ts.isoformat()
        cast(Any, self.db).update_sync_success(
            data_type,
            high_watermark,
            sum(counts.values()),
            "mi_fitness",
            user_id,
        )

        logger.info(
            f"Synced {data_type}: {counts['inserted']} added, {counts['updated']} updated, "
            f"range {start_date} to {end_date}"
        )

        return {
            "data_type": data_type,
            "added": counts["inserted"],
            "updated": counts["updated"],
            "skipped": counts["unchanged"],
            "start_date": start_date,
            "end_date": end_date,
        }

    def sync_data_type_sync(
        self,
        data_type: str,
        start_date: str | None = None,
        end_date: str | None = None,
        force_full: bool = False,
    ) -> dict[str, Any]:
        """Synchronous wrapper for sync_data_type.

        Use this when calling from synchronous code.
        """
        return asyncio.run(self.sync_data_type(data_type, start_date, end_date, force_full))
