"""Tests for Smart Band 10 and Mi Fitness APK-derived metrics, sleep, devices, and MCP tools."""

import importlib
import json
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from mi_fitness_mcp import server
from mi_fitness_mcp.adapters.mi_fitness_cloud import MiFitnessCloudAdapter
from mi_fitness_mcp.models import DeviceInfo
from mi_fitness_mcp.services.query_service import QueryService
from mi_fitness_mcp.services.sync_service import SyncService
from mi_fitness_mcp.storage import Database, WriteOutcome

migrations = importlib.import_module("mi_fitness_mcp.storage.migrations")


async def _collect(async_iterable):
    items = []
    async for item in async_iterable:
        items.append(item)
    return items


@pytest.mark.asyncio
async def test_iter_sleep_sessions_parses_band10_segments_nap_and_aggregated_score(monkeypatch):
    adapter = MiFitnessCloudAdapter(user_id="u1", pass_token="p1", timezone="Asia/Jakarta")
    adapter._connected = True
    monkeypatch.setattr(adapter, "is_connected", lambda: True)

    night_sleep = {
        "bedtime": 1795894260,
        "wake_up_time": 1795924620,
        "bed_timestamp": 1795893720,
        "out_bed_timestamp": 1795924620,
        "timezone": 28,
        "duration": 463,
        "sleep_deep_duration": 178,
        "sleep_light_duration": 197,
        "sleep_rem_duration": 88,
        "sleep_awake_duration": 43,
        "awake_count": 2,
        "avg_hr": 57,
        "min_hr": 48,
        "max_hr": 83,
        "avg_spo2": 98,
        "min_spo2": 95,
        "max_spo2": 100,
        "avg_breath": 15,
        "sleep_efficiency": 89,
        "items": [
            {"start_time": 1795894260, "end_time": 1795894680, "state": 3},
            {"start_time": 1795894680, "end_time": 1795896360, "state": 2},
            {"start_time": 1795896360, "end_time": 1795896660, "state": 4},
            {"start_time": 1795905540, "end_time": 1795906260, "state": 5},
        ],
    }
    nap_sleep = {
        "bedtime": 1795982460,
        "wake_up_time": 1795986060,
        "timezone": 28,
        "duration": 60,
        "sleep_deep_duration": 0,
        "sleep_light_duration": 0,
        "sleep_awake_duration": 0,
        "sleep_efficiency": 95,
        "items": None,
    }

    async def fake_fetch(key, start_date, end_date, region=None, max_pages=None):
        assert key == "sleep"
        return [
            {
                "sid": "2070609470",
                "time": 1795894260,
                "zone_name": "Asia/Jakarta",
                "value": json.dumps(night_sleep),
            },
            {
                "sid": "2070609470",
                "time": 1795982460,
                "zone_offset": 25200,
                "value": nap_sleep,
            },
        ]

    async def fake_agg(key, start_date, end_date, tag="daily_report", region=None, max_pages=None):
        assert (key, tag) == ("sleep", "daily_report")
        # 2026-11-29 in UTC+7 for 1795924620? Compute expected wake local date directly
        wake_local = adapter._record_local_date({"time": 1795924620, "zone_offset": 25200})
        assert wake_local is not None
        return [
            {
                "time": 1795924620,
                "zone_offset": 25200,
                "value": json.dumps({"sleep_score": 86, "total_duration": 463}),
            }
        ]

    monkeypatch.setattr(adapter, "_fetch_key", fake_fetch)
    monkeypatch.setattr(adapter, "_fetch_aggregated", fake_agg)

    sessions = await _collect(adapter.iter_sleep_sessions("2026-11-28", "2026-11-30"))
    assert len(sessions) == 2

    night, nap = sessions
    assert night.device_id == "2070609470"
    assert night.is_nap is False
    assert night.sleep_score == 86
    assert night.sleep_efficiency == 89
    assert night.avg_spo2 == 98
    assert night.min_spo2 == 95
    assert night.max_spo2 == 100
    assert night.avg_breath_rate == 15
    assert night.avg_hr == 57
    assert night.time_asleep_minutes == 463
    assert night.time_awake_minutes == 43
    assert [s.stage for s in night.stages] == ["deep", "light", "rem", "awake"]
    assert len(night.segments) == 4
    assert night.segments[0]["stage"] == "light"
    assert nap.is_nap is True
    assert nap.sleep_score is None
    assert nap.duration_minutes == 60


@pytest.mark.asyncio
async def test_iter_spo2_stress_heart_rate_and_daily_metrics(monkeypatch):
    adapter = MiFitnessCloudAdapter(user_id="u1", pass_token="p1", timezone="UTC")
    adapter._connected = True
    monkeypatch.setattr(adapter, "is_connected", lambda: True)

    async def fake_fetch(key, start_date, end_date, region=None, max_pages=None):
        data: dict[str, list[dict[str, Any]]] = {
            "spo2": [{"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"spo2": 98}'}],
            "single_spo2": [{"sid": "band10", "time": 1743503600, "zone_offset": 0, "value": '{"spo2": 96}'}],
            "stress": [{"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"stress": 22}'}],
            "single_stress": [{"sid": "band10", "time": 1743503600, "zone_offset": 0, "value": '{"stress": 65}'}],
            "high_stress": [{"sid": "band10", "time": 1743507200, "zone_offset": 0, "value": '{"stress": 84}'}],
            "heart_rate": [{"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"bpm": 72, "type": 0}'}],
            "single_heart_rate": [{"sid": "band10", "time": 1743503600, "zone_offset": 0, "value": '{"bpm": 91}'}],
            "abnormal_heart_rate": [{"sid": "band10", "time": 1743507200, "zone_offset": 0, "value": '{"bpm": 148, "prev_bpm": 78}'}],
            "resting_heart_rate": [{"sid": "band10", "time": 1743465600, "zone_offset": 0, "value": '{"date_time": 1743465600, "bpm": 54}'}],
            "vo2_max": [{"sid": "band10", "time": 1743465600, "zone_offset": 0, "value": '{"time": 1743465600, "vo2_max": 47, "vo2_max_level": 3}'}],
            "training_load": [{"sid": "band10", "time": 1743465600, "zone_offset": 0, "value": '{"date_time": 1743465600, "wtl_sum": 215, "wtl_sum_optimal_min": 150, "wtl_sum_optimal_max": 350}'}],
            "pai": [{"sid": "band10", "time": 1743465600, "zone_offset": 0, "value": '{"date_time": 1743465600, "daily_pai": 14.5, "total_pai": 88.2}'}],
            "vitality": [{"sid": "band10", "time": 1743465600, "zone_offset": 0, "value": '{"date_time": 1743465600, "daily_low_intensity_vitality": 12, "daily_medium_intensity_vitality": 20, "latest_accumulated_vitality": 76}'}],
            "valid_stand": [
                {"sid": "band10", "time": 1743494400, "zone_offset": 0, "value": '{"start_time": 1743494400, "end_time": 1743498000}'},
                {"sid": "band10", "time": 1743498000, "zone_offset": 0, "value": '{"start_time": 1743498000, "end_time": 1743501600}'},
            ],
            "intensity": [
                {"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"time": 1743500000}'},
                {"sid": "band10", "time": 1743500060, "zone_offset": 0, "value": '{"time": 1743500060}'},
            ],
            "floors": [{"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"floors": 6}'}],
            "energy": [{"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"energy": 81}'}],
            "body_momentum": [{"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"body_momentum": 3}'}],
            "light_sensitivity_value": [{"sid": "band10", "time": 1743500000, "zone_offset": 0, "value": '{"light_sensitivity_value": 120}'}],
        }
        return data.get(key, [])

    monkeypatch.setattr(adapter, "_fetch_key", fake_fetch)

    spo2 = await _collect(adapter.iter_spo2("2025-04-01", "2025-04-01"))
    assert [(s.spo2_pct, s.sample_type) for s in spo2] == [(98, "auto"), (96, "single")]

    stress = await _collect(adapter.iter_stress("2025-04-01", "2025-04-01"))
    assert [(s.stress_score, s.level, s.sample_type) for s in stress] == [
        (22, "relax", "auto"),
        (65, "medium", "single"),
        (84, "high", "high_alert"),
    ]

    hr = await _collect(adapter.iter_heart_rate("2025-04-01", "2025-04-01"))
    assert [(h.bpm, h.sample_type) for h in hr] == [
        (72, "passive"),
        (91, "single"),
        (148, "abnormal"),
    ]
    assert hr[2].metadata == {"prev_bpm": 78}

    metrics = {m.metric_key: m for m in await _collect(adapter.iter_daily_metrics("2025-04-01", "2025-04-01"))}
    assert metrics["resting_heart_rate"].value == 54.0
    assert metrics["vo2_max"].value == 47.0
    assert metrics["training_load"].value == 215.0
    assert metrics["pai"].value == 88.2
    assert metrics["vitality"].value == 76.0
    assert metrics["valid_stand"].value == 2.0
    assert metrics["intensity"].value == 2.0
    assert metrics["floors"].value == 6.0
    assert metrics["energy"].value == 81.0
    assert metrics["body_momentum"].value == 3.0
    assert metrics["light_sensitivity_value"].value == 120.0


@pytest.mark.asyncio
async def test_devices_and_highlights_mask_sensitive_identifiers(monkeypatch):
    adapter = MiFitnessCloudAdapter(user_id="12345678", pass_token="secret", region="sg")
    adapter._connected = True
    monkeypatch.setattr(adapter, "is_connected", lambda: True)

    async def fake_request(base_url, api_path, payload):
        if api_path == "/app/v1/source/get_source_list":
            return {
                "list": [
                    {
                        "sid": "2070609470",
                        "model": "miwear.watch.o66gl",
                        "name": "Xiaomi Smart Band 10",
                        "status": 1,
                        "pd_id": 23039,
                        "detail": {
                            "sn": "63275/DY0000012340",
                            "mac_address": "04:34:C3:D0:70:D3",
                            "token": "must-not-leak",
                            "encrypt_key": "must-not-leak",
                        },
                    }
                ]
            }
        if api_path == "/app/v1/health_summary/get_picked_summary":
            return {"health_summary_items": [{"model": "sleep", "key": "sleep_score"}]}
        raise AssertionError(f"Unexpected path {api_path}")

    monkeypatch.setattr(adapter, "_request", fake_request)

    devices = await adapter.get_devices()
    assert len(devices) == 1
    assert devices[0].device_id == "2070609470"
    assert devices[0].model == "miwear.watch.o66gl"
    assert devices[0].metadata["sn_masked"] == "***2340"
    assert devices[0].metadata["mac_masked"] == "***0:D3"
    assert "must-not-leak" not in json.dumps(devices[0].model_dump())

    highlights = await adapter.get_picked_summary()
    assert highlights == {"health_summary_items": [{"model": "sleep", "key": "sleep_score"}]}


@pytest.mark.asyncio
async def test_end_to_end_sync_storage_query_and_mcp_tools(tmp_path, monkeypatch):
    # Start from a v9 database and verify smooth v9 -> v10 migration
    db_path = tmp_path / "upgrade.db"
    with sqlite3.connect(db_path) as conn:
        migrations.run_migrations(conn, db_path, migrations.MIGRATIONS[:9])

    db = Database(db_path)
    adapter = MiFitnessCloudAdapter(user_id="user-band10", pass_token="tok", timezone="UTC")
    adapter._connected = True
    monkeypatch.setattr(adapter, "is_connected", lambda: True)

    async def fake_devices():
        return [
            DeviceInfo(
                device_id="2070609470",
                device_name="Xiaomi Smart Band 10",
                device_type="band",
                model="miwear.watch.o66gl",
                is_active=True,
            )
        ]

    base = {
        "provider": "mi_fitness",
        "source_type": "cloud_session",
        "source_record_id": None,
        "user_id": "user-band10",
        "device_id": "2070609470",
        "timezone": "UTC",
        "collected_at": None,
    }

    async def fake_sleep(start_date, end_date):
        from mi_fitness_mcp.models import SleepSession, SleepStage

        yield SleepSession(
            id="sleep-1",
            **base,
            sleep_id="s1",
            local_date="2025-04-02",
            start_at=datetime(2025, 4, 1, 22, 30, tzinfo=UTC),
            end_at=datetime(2025, 4, 2, 6, 30, tzinfo=UTC),
            duration_minutes=480,
            time_asleep_minutes=460,
            time_awake_minutes=20,
            sleep_score=87,
            sleep_efficiency=92,
            avg_spo2=98,
            avg_breath_rate=15,
            stages=[SleepStage(stage="deep", minutes=120)],
            segments=[{"stage": "deep", "minutes": 120}],
        )

    async def fake_spo2(start_date, end_date):
        from mi_fitness_mcp.models import SpO2Sample

        yield SpO2Sample(
            id="spo2-1",
            **base,
            timestamp=datetime(2025, 4, 2, 3, 0, tzinfo=UTC),
            local_date="2025-04-02",
            spo2_pct=97,
        )

    async def fake_stress(start_date, end_date):
        from mi_fitness_mcp.models import StressSample

        yield StressSample(
            id="stress-1",
            **base,
            timestamp=datetime(2025, 4, 2, 9, 0, tzinfo=UTC),
            local_date="2025-04-02",
            stress_score=28,
            level="relax",
        )

    async def fake_daily_metrics(start_date, end_date):
        from mi_fitness_mcp.models import DailyHealthMetric

        yield DailyHealthMetric(
            id="metric-rhr-1",
            **base,
            date="2025-04-02",
            metric_key="resting_heart_rate",
            value=55.0,
            unit="bpm",
            payload={"bpm": 55},
        )

    async def fake_summary():
        return {"health_summary_items": [{"model": "sleep", "key": "sleep_score"}]}

    monkeypatch.setattr(adapter, "get_devices", fake_devices)
    monkeypatch.setattr(adapter, "get_picked_summary", fake_summary)
    monkeypatch.setattr(adapter, "iter_sleep_sessions", fake_sleep)
    monkeypatch.setattr(adapter, "iter_spo2", fake_spo2)
    monkeypatch.setattr(adapter, "iter_stress", fake_stress)
    monkeypatch.setattr(adapter, "iter_daily_metrics", fake_daily_metrics)

    sync_service = SyncService(adapter, db)
    for dt in ("sleep", "spo2", "stress", "daily_metrics"):
        res = await sync_service.sync_data_type(dt, "2025-04-01", "2025-04-02")
        assert res["added"] == 1

    # Re-sync is idempotent (UNCHANGED -> skipped)
    assert await sync_service.sync_data_type("spo2", "2025-04-01", "2025-04-02") == {
        "data_type": "spo2",
        "added": 0,
        "updated": 0,
        "skipped": 1,
        "start_date": "2025-04-01",
        "end_date": "2025-04-02",
    }

    # Check direct upsert WriteOutcome semantics for new types
    assert db.upsert_device(DeviceInfo(device_id="2070609470", model="miwear.watch.o66gl"), "user-band10") is WriteOutcome.UPDATED

    query_service = QueryService(db, "user-band10")
    runtime = SimpleNamespace(
        config=SimpleNamespace(mode="mi_fitness_cloud", timezone="UTC"),
        adapter=adapter,
        db=db,
        sync_service=sync_service,
        query_service=query_service,
    )
    monkeypatch.setattr(server, "runtime", cast(Any, runtime))

    sleep_resp = await server._handle_query_sleep(
        {"start_date": "2025-04-01", "end_date": "2025-04-02", "include_segments": True}
    )
    assert sleep_resp["data"]["summary"]["avg_sleep_score"] == 87.0
    assert sleep_resp["data"]["sessions"][0]["avg_spo2"] == 98

    spo2_resp = await server._handle_query_spo2(
        {"start_date": "2025-04-02", "end_date": "2025-04-02"}
    )
    assert spo2_resp["data"]["summary"]["avg_spo2_pct"] == 97.0

    stress_resp = await server._handle_query_stress(
        {"start_date": "2025-04-02", "end_date": "2025-04-02"}
    )
    assert stress_resp["data"]["summary"]["level_counts"]["relax"] == 1

    metrics_resp = await server._handle_query_daily_metrics(
        {"start_date": "2025-04-02", "end_date": "2025-04-02", "metrics": ["resting_heart_rate"]}
    )
    assert metrics_resp["data"]["metrics"][0]["value"] == 55.0

    rhr_series = await server._handle_query_metric_series(
        {
            "metric": "resting_heart_rate",
            "start_date": "2025-04-02",
            "end_date": "2025-04-02",
            "aggregation": "latest",
        }
    )
    assert rhr_series["data"]["series"] == [{"date": "2025-04-02", "value": 55.0}]

    profile_resp = await server._handle_get_profile()
    assert profile_resp["data"]["profile"]["devices"][0]["device_name"] == "Xiaomi Smart Band 10"

    highlights_resp = await server._handle_get_health_highlights()
    assert highlights_resp["data"]["highlights"]["health_summary_items"][0]["key"] == "sleep_score"

    coverage_types = {item["data_type"] for item in db.get_data_coverage("user-band10")}
    assert {"sleep", "spo2", "stress", "daily_metrics"}.issubset(coverage_types)
