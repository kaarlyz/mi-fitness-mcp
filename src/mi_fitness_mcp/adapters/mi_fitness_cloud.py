import asyncio
import base64
import binascii
import importlib
import json
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import httpx

from ..models import (
    BodyMeasurement,
    DailyActivity,
    DailyHealthMetric,
    DeviceInfo,
    HeartRateSample,
    SleepSession,
    SleepStage,
    SpO2Sample,
    StressSample,
    Workout,
)
from .base import DataAdapter

time_utils = cast(Any, importlib.import_module("mi_fitness_mcp.time_utils"))
api_window = time_utils.api_window
local_date_for_record = time_utils.local_date_for_record
utc_instant = time_utils.utc_instant
errors = cast(Any, importlib.import_module("mi_fitness_mcp.errors"))
AuthenticationError = errors.AuthenticationError
ProtocolError = errors.ProtocolError
RegionError = errors.RegionError
xiaomi_crypto = cast(
    Any, importlib.import_module("mi_fitness_mcp.adapters.xiaomi_crypto")
)
generate_nonce = xiaomi_crypto.generate_nonce
generate_signature = xiaomi_crypto.generate_signature
generate_signed_nonce = xiaomi_crypto.generate_signed_nonce
rc4_crypt = xiaomi_crypto.rc4_crypt
serialize_encrypted_form = xiaomi_crypto.serialize_encrypted_form

LOGIN_PREFIX = b"&&&START&&&"
KNOWN_REGIONS = ["ru", "cn", "de", "i2", "sg", "us"]
IMPLEMENTED_DATA_TYPES = (
    "daily_activity",
    "sleep",
    "workouts",
    "body_measurements",
    "heart_rate",
    "spo2",
    "stress",
    "daily_metrics",
)
SLEEP_STATE_STAGE_MAP: dict[int, str] = {
    2: "deep",
    3: "light",
    4: "rem",
    5: "awake",
}
_DAILY_POINT_METRIC_KEYS: tuple[tuple[str, str, str | None], ...] = (
    ("resting_heart_rate", "bpm", "bpm"),
    ("vo2_max", "vo2_max", "mL/kg/min"),
    ("training_load", "wtl_sum", "load"),
    ("pai", "total_pai", "pai"),
    ("vitality", "latest_accumulated_vitality", "points"),
)
_DAILY_SERIES_METRIC_SPECS: tuple[tuple[str, str, str | None], ...] = (
    ("valid_stand", "count", "hours"),
    ("intensity", "minutes", "min"),
    ("floors", "floors", "floors"),
    ("energy", "latest", "score"),
    ("body_momentum", "sum", "events"),
    ("light_sensitivity_value", "avg", "lux"),
)
_HEART_RATE_KEYS: tuple[tuple[str, str], ...] = (
    ("heart_rate", "passive"),
    ("single_heart_rate", "single"),
    ("abnormal_heart_rate", "abnormal"),
)
_SPO2_KEYS: tuple[tuple[str, str], ...] = (
    ("spo2", "auto"),
    ("single_spo2", "single"),
)
_STRESS_KEYS: tuple[tuple[str, str], ...] = (
    ("stress", "auto"),
    ("single_stress", "single"),
    ("high_stress", "high_alert"),
)
WORKOUT_METRIC_KEYS = (
    "avg_speed",
    "max_speed",
    "avg_cadence",
    "max_cadence",
    "min_hrm",
    "train_effect",
    "anaerobic_train_effect",
    "train_load",
    "train_load_level",
    "recover_time",
    "vo2_max",
    "rise_height",
    "fall_height",
    "vitality",
    "hrm_warm_up_duration",
    "hrm_fat_burning_duration",
    "hrm_aerobic_duration",
    "hrm_anaerobic_duration",
    "hrm_extreme_duration",
)


def _read_login_payload(text: str) -> dict[str, Any]:
    payload = text.encode()
    if not payload.startswith(LOGIN_PREFIX):
        raise ProtocolError("Unexpected Xiaomi login response")
    try:
        parsed = json.loads(payload[len(LOGIN_PREFIX) :].decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("Malformed Xiaomi login response") from exc
    if not isinstance(parsed, dict):
        raise ProtocolError("Malformed Xiaomi login response")
    return parsed


def _rc4_crypt(key: bytes, payload: bytes) -> bytes:
    return rc4_crypt(key, payload)


def _gen_nonce() -> bytes:
    return generate_nonce()


def _gen_signed_nonce(ssecurity: bytes, nonce: bytes) -> bytes:
    return generate_signed_nonce(ssecurity, nonce)


def _gen_signature(method: str, path: str, values: dict[str, str], signed_nonce: bytes) -> str:
    return generate_signature(method, path, values, signed_nonce)


class MiFitnessCloudAdapter(DataAdapter):
    def __init__(
        self,
        user_id: str | None = None,
        pass_token: str | None = None,
        region: str = "ru",
        timezone: str = "UTC",
        clock: Callable[[], datetime] | None = None,
        persist_region: Callable[[str], None] | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        max_pages: int = 5000,
    ):
        self.user_id = user_id
        self.pass_token = pass_token
        self.region = self._normalize_region(region)
        self.timezone = timezone
        self._clock = clock or (lambda: datetime.now(UTC))
        self._persist_region = persist_region
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(timeout=30.0, follow_redirects=False)
        )
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1")
        self.max_pages = max_pages
        self._cookies = ""
        self._ssecurity = b""
        self._client: httpx.AsyncClient | None = None
        self._connected = False
        self._available_types: list[str] = list(IMPLEMENTED_DATA_TYPES)
        self._data_type_coverage: dict[str, bool | None] = dict.fromkeys(IMPLEMENTED_DATA_TYPES)
        self._data_type_coverage["workouts"] = False
        self.discovery_diagnostics: dict[str, Any] = {}
        self.last_error: dict[str, str] | None = None

    async def connect(self) -> bool:
        if not self.user_id or not self.pass_token:
            self.last_error = {
                "category": "authentication",
                "code": "missing_credentials",
                "message": "Mi Fitness credentials are not configured",
            }
            return False

        await self._close_client()
        self._client = self._client_factory()
        self.last_error = None

        try:
            await self._login_with_token(self.user_id, self.pass_token)
            configured_region = self.region
            self.region = await self._discover_region(configured_region)
            if self.region != configured_region and self._persist_region:
                self._persist_region(self.region)
            await self._discover_data_types()
            self._connected = True
            self.discovery_diagnostics["connection"] = {"status": "connected"}
            return True
        except Exception as exc:
            self._connected = False
            self.last_error = self._sanitize_error(exc)
            self.discovery_diagnostics["connection"] = {
                "status": "error",
                **self.last_error,
            }
            await self._close_client()
            return False

    def _sanitize_error(self, exc: Exception) -> dict[str, str]:
        if isinstance(exc, AuthenticationError):
            return {
                "category": "authentication",
                "code": "invalid_credentials",
                "message": "Xiaomi authentication failed",
            }
        if isinstance(exc, RegionError):
            return {
                "category": "region",
                "code": "region_unavailable",
                "message": "Mi Fitness region endpoint is unavailable",
            }
        if isinstance(exc, (ProtocolError, ValueError, TypeError)):
            return {
                "category": "protocol",
                "code": "invalid_response",
                "message": "Xiaomi returned an invalid response",
            }
        if isinstance(exc, httpx.HTTPError):
            return {
                "category": "network",
                "code": "request_failed",
                "message": "Xiaomi network request failed",
            }
        return {
            "category": "internal",
            "code": "unexpected_error",
            "message": "Mi Fitness connection failed",
        }

    def is_connected(self) -> bool:
        return self._connected and self._client is not None

    def get_user_id(self) -> str | None:
        return self.user_id

    def get_available_data_types(self) -> list[str]:
        return self._available_types.copy()

    def get_data_type_coverage(self) -> dict[str, bool | None]:
        return self._data_type_coverage.copy()

    def _normalize_region(self, region: str) -> str:
        normalized = region.strip().lower()
        if normalized in ("", "cn"):
            return normalized
        if len(normalized) > 63:
            raise ValueError("Region must be a valid hostname label")
        if not normalized[0].isalnum() or not normalized[-1].isalnum():
            raise ValueError("Region must be a valid hostname label")
        if any(not (character.isalnum() or character == "-") for character in normalized):
            raise ValueError("Region must be a valid hostname label")
        if not normalized.isascii():
            raise ValueError("Region must be a valid hostname label")
        return normalized

    def _region_base_url(self, region: str) -> str:
        normalized = self._normalize_region(region)
        if normalized in ("", "cn"):
            return "https://hlth.io.mi.com"
        return f"https://{normalized}.hlth.io.mi.com"

    def _probe_dates(self) -> tuple[str, str]:
        end_date = self._clock().date()
        start_date = end_date - timedelta(days=60)
        return start_date.isoformat(), end_date.isoformat()

    async def _close_client(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def _login_with_token(self, user_id: str, pass_token: str) -> None:
        if not self._client:
            raise ProtocolError("Client not initialized")

        response = await self._client.get(
            "https://account.xiaomi.com/pass/serviceLogin?_json=true&sid=miothealth",
            headers={"Cookie": f"userId={user_id}; passToken={pass_token}"},
        )
        response.raise_for_status()
        payload = _read_login_payload(response.text)
        if (
            not isinstance(payload.get("passToken"), str)
            or not isinstance(payload.get("userId"), (str, int))
            or not isinstance(payload.get("ssecurity"), str)
            or not isinstance(payload.get("location"), str)
        ):
            raise AuthenticationError("Xiaomi login response is missing credentials")
        refreshed_token = str(payload["passToken"])
        refreshed_user_id = str(payload["userId"])
        location = str(payload["location"])
        if not refreshed_token or not refreshed_user_id or not location.startswith("https://"):
            raise AuthenticationError("Xiaomi login response is missing credentials")
        try:
            ssecurity = base64.b64decode(str(payload["ssecurity"]), validate=True)
        except (ValueError, TypeError, binascii.Error) as exc:
            raise ProtocolError("Invalid Xiaomi security token") from exc
        if not ssecurity:
            raise ProtocolError("Invalid Xiaomi security token")

        redirect = await self._client.get(location)
        redirect.raise_for_status()
        cookie_parts = [value.split(";", 1)[0] for value in redirect.headers.get_list("set-cookie")]
        cookies = "; ".join(cookie_parts)
        if not cookies:
            raise AuthenticationError("Xiaomi login did not return session cookies")

        self.pass_token = refreshed_token
        self.user_id = refreshed_user_id
        self._ssecurity = ssecurity
        self._cookies = cookies

    async def _request(
        self, base_url: str, api_path: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if not self._client:
            raise RuntimeError("client not initialized")

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                nonce = _gen_nonce()
                signed_nonce = _gen_signed_nonce(self._ssecurity, nonce)
                content = serialize_encrypted_form(
                    "POST", api_path, payload, self._ssecurity, nonce
                )

                response = await self._client.post(
                    base_url + api_path,
                    headers={
                        "Cookie": self._cookies,
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    content=content,
                )
                response.raise_for_status()
                plaintext = _rc4_crypt(signed_nonce, base64.b64decode(response.text))
                body = json.loads(plaintext)
                if body.get("code") != 0:
                    raise RuntimeError(body.get("message", "unknown mi fitness error"))
                return body.get("result", {})
            except Exception as exc:
                last_error = exc
                if attempt == 2:
                    break
                await asyncio.sleep(0.5 * (attempt + 1))
        if isinstance(last_error, httpx.HTTPError):
            raise last_error
        raise ProtocolError("Mi Fitness request failed") from last_error

    async def _fetch_paginated(
        self,
        base_url: str,
        api_path: str,
        base_payload: dict[str, Any],
        list_key: str,
        error_prefix: str,
        max_pages: int | None = None,
        initial_cursor: str | None = None,
        omit_empty_cursor: bool = False,
    ) -> list[dict[str, Any]]:
        page_limit = max_pages or self.max_pages
        next_key: str | None = initial_cursor
        seen_cursors: set[str] = set()
        items: list[dict[str, Any]] = []
        pages = 0

        while True:
            pages += 1
            payload = dict(base_payload)
            if not (omit_empty_cursor and not next_key):
                payload["next_key"] = next_key

            result = await self._request(base_url, api_path, payload)
            if not isinstance(result, dict):
                raise ProtocolError(f"{error_prefix} result must be an object")
            rows = result.get(list_key, [])
            has_more = result.get("has_more", False)
            cursor = result.get("next_key")
            if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
                raise ProtocolError(f"{error_prefix} {list_key} must be a list of objects")
            if not isinstance(has_more, bool):
                raise ProtocolError(f"{error_prefix} has_more must be a boolean")
            if cursor is not None and not isinstance(cursor, str):
                raise ProtocolError(f"{error_prefix} next_key must be a string")
            items.extend(rows)
            if not has_more:
                break
            if max_pages is not None and pages >= max_pages:
                break
            if not cursor:
                raise ProtocolError(f"{error_prefix} cursor is missing")
            if cursor in seen_cursors:
                raise ProtocolError(f"{error_prefix} cursor repeated")
            if pages >= page_limit:
                raise ProtocolError(f"{error_prefix} exceeded max_pages")
            seen_cursors.add(cursor)
            next_key = cursor

        return items

    async def _fetch_key(
        self,
        key: str,
        start_date: str,
        end_date: str,
        region: str | None = None,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        base_url = self._region_base_url(region or self.region)
        start_time, end_time = api_window(start_date, end_date, self.timezone)
        return await self._fetch_paginated(
            base_url=base_url,
            api_path="/app/v1/data/get_fitness_data_by_time",
            base_payload={"start_time": start_time, "end_time": end_time, "key": key},
            list_key="data_list",
            error_prefix="Mi Fitness pagination",
            max_pages=max_pages,
            initial_cursor=None,
            omit_empty_cursor=True,
        )

    async def _fetch_aggregated(
        self,
        key: str,
        start_date: str,
        end_date: str,
        tag: str = "daily_report",
        region: str | None = None,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        base_url = self._region_base_url(region or self.region)
        start_time, end_time = api_window(start_date, end_date, self.timezone)
        return await self._fetch_paginated(
            base_url=base_url,
            api_path="/app/v1/data/get_aggregated_fitness_data_by_time",
            base_payload={
                "tag": tag,
                "key": key,
                "start_time": start_time,
                "end_time": end_time,
            },
            list_key="data_list",
            error_prefix="Mi Fitness aggregated pagination",
            max_pages=max_pages,
            initial_cursor=None,
            omit_empty_cursor=True,
        )

    async def _fetch_sport_records(
        self,
        start_date: str,
        end_date: str,
        region: str | None = None,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        base_url = self._region_base_url(region or self.region)
        range_start = date.fromisoformat(start_date)
        range_end = date.fromisoformat(end_date)
        records: list[dict[str, Any]] = []

        chunk_start = range_start
        while chunk_start <= range_end:
            chunk_end = min(chunk_start + timedelta(days=29), range_end)
            window_start, window_end = api_window(
                chunk_start.isoformat(), chunk_end.isoformat(), self.timezone
            )
            chunk_records = await self._fetch_paginated(
                base_url=base_url,
                api_path="/app/v1/data/get_sport_records_by_time",
                base_payload={
                    "category": "",
                    "start_time": window_start,
                    "end_time": window_end,
                    "reverse": True,
                    "limit": 20,
                },
                list_key="sport_records",
                error_prefix="Mi Fitness sport pagination",
                max_pages=max_pages,
                initial_cursor="",
                omit_empty_cursor=False,
            )
            records.extend(chunk_records)
            chunk_start = chunk_end + timedelta(days=1)

        return records

    async def _discover_region(self, preferred_region: str) -> str:
        preferred_region = self._normalize_region(preferred_region)
        start_date, end_date = self._probe_dates()
        try:
            items = await self._fetch_key(
                "steps", start_date, end_date, region=preferred_region, max_pages=1
            )
        except Exception as preferred_error:
            accepted_empty: list[str] = []
            errors: dict[str, str] = {preferred_region: str(preferred_error)}
            candidates = [region for region in KNOWN_REGIONS if region != preferred_region]
            for region in candidates:
                try:
                    items = await self._fetch_key(
                        "steps", start_date, end_date, region=region, max_pages=1
                    )
                except Exception as exc:
                    errors[region] = str(exc)
                    continue
                if items:
                    self.discovery_diagnostics["region"] = {
                        "status": "discovered",
                        "configured": preferred_region,
                        "selected": region,
                        "data_observed": True,
                    }
                    return region
                accepted_empty.append(region)
            if len(accepted_empty) == 1:
                selected = accepted_empty[0]
                self.discovery_diagnostics["region"] = {
                    "status": "discovered",
                    "configured": preferred_region,
                    "selected": selected,
                    "data_observed": False,
                }
                return selected
            self.discovery_diagnostics["region"] = {
                "status": "ambiguous",
                "configured": preferred_region,
                "selected": preferred_region,
                "accepted_empty": accepted_empty,
                "errors": errors,
            }
            if not accepted_empty and errors:
                raise RegionError(
                    "No Mi Fitness region endpoint accepted the request"
                ) from preferred_error
            return preferred_region
        self.discovery_diagnostics["region"] = {
            "status": "configured",
            "configured": preferred_region,
            "selected": preferred_region,
            "data_observed": bool(items),
        }
        return preferred_region

    async def _discover_data_types(self) -> list[str]:
        start_date, end_date = self._probe_dates()
        probes = {
            "daily_activity": "steps",
            "sleep": "sleep",
            "body_measurements": "weight",
            "heart_rate": "heart_rate",
            "spo2": "spo2",
            "stress": "stress",
            "daily_metrics": "resting_heart_rate",
        }
        for data_type, key in probes.items():
            try:
                items = await self._fetch_key(
                    key, start_date, end_date, region=self.region, max_pages=1
                )
                self._data_type_coverage[data_type] = bool(items)
            except Exception:
                self._data_type_coverage[data_type] = None
        try:
            workout_items = await self._fetch_sport_records(
                start_date, end_date, region=self.region, max_pages=1
            )
            self._data_type_coverage["workouts"] = bool(workout_items)
        except Exception:
            self._data_type_coverage["workouts"] = False
        self.discovery_diagnostics["coverage"] = self.get_data_type_coverage()
        return self.get_available_data_types()

    async def _safe_fetch_key(
        self, key: str, start_date: str, end_date: str
    ) -> list[dict[str, Any]]:
        try:
            return await self._fetch_key(key, start_date, end_date)
        except Exception:
            return []

    @staticmethod
    def _mask_identifier(value: Any) -> str | None:
        if not value:
            return None
        text = str(value).strip()
        if len(text) <= 4:
            return "****"
        return f"***{text[-4:]}"

    def _record_zone_offset(
        self, item: dict[str, Any], payload: dict[str, Any] | None = None
    ) -> int | None:
        raw_offset = item.get("zone_offset")
        if raw_offset is not None:
            return int(raw_offset)
        if payload and payload.get("timezone") is not None:
            return int(payload["timezone"]) * 900
        return None

    def _record_timestamp(
        self, item: dict[str, Any], payload: dict[str, Any] | None = None
    ) -> int:
        for candidate in (
            payload.get("date_time") if payload else None,
            payload.get("start_time") if payload else None,
            payload.get("time") if payload else None,
            item.get("time"),
        ):
            if candidate is not None:
                return int(candidate)
        return 0

    def _record_datetime(self, item: dict[str, Any]) -> datetime:
        return utc_instant(item.get("time", 0))

    def _record_local_date(self, item: dict[str, Any]) -> str:
        return local_date_for_record(
            item.get("time", 0), self.timezone, item.get("zone_offset")
        )

    def _parse_value(self, item: dict[str, Any]) -> dict[str, Any]:
        raw = item.get("value", "{}")
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            return json.loads(raw)
        return {}

    def _optional_float(self, value: Any) -> float | None:
        if value is None:
            return None
        parsed = float(value)
        return None if parsed == 0 else parsed

    def _optional_int(self, value: Any) -> int | None:
        if value is None:
            return None
        parsed = int(float(value))
        return None if parsed == 0 else parsed

    @staticmethod
    def _stress_level(score: int) -> str:
        if score < 30:
            return "relax"
        if score < 60:
            return "low"
        if score < 80:
            return "medium"
        return "high"

    async def get_devices(self) -> list[DeviceInfo]:
        """Fetch bound wearable devices via Xiaomi's verified device list API."""
        if not self.is_connected():
            return []
        base_url = self._region_base_url(self.region)
        raw_devices: list[dict[str, Any]] = []
        try:
            result = await self._request(
                base_url, "/app/v1/source/get_source_list", {"page_size": 50}
            )
            if isinstance(result, dict):
                candidates = result.get("list") or result.get("data_list") or []
                if isinstance(candidates, list):
                    raw_devices = [item for item in candidates if isinstance(item, dict)]
        except Exception:
            raw_devices = []

        devices: list[DeviceInfo] = []
        for entry in raw_devices:
            detail = entry.get("detail") if isinstance(entry.get("detail"), dict) else {}
            did = str(entry.get("sid") or entry.get("did") or entry.get("identifier") or "")
            model = str(entry.get("model") or "unknown")
            if not did:
                continue
            status = entry.get("status")
            is_active = bool(status == 1) if status is not None else None
            extra = (
                entry.get("extra_values")
                if isinstance(entry.get("extra_values"), dict)
                else {}
            )
            safe_metadata: dict[str, Any] = {
                key: value
                for key, value in {
                    "product_id": entry.get("pd_id"),
                    "sn_masked": self._mask_identifier(detail.get("sn")),
                    "mac_masked": self._mask_identifier(
                        detail.get("mac_address") or detail.get("mac")
                    ),
                    "alias": entry.get("alias") or None,
                    "firmware": extra.get("fw_version") or extra.get("firmware_version"),
                }.items()
                if value is not None
            }
            devices.append(
                DeviceInfo(
                    device_id=did,
                    device_name=str(entry.get("name") or "").strip() or None,
                    device_type="band" if "band" in str(entry.get("name", "")).lower() else "wearable",
                    model=model,
                    firmware_version=safe_metadata.get("firmware"),
                    battery_level=self._optional_int(extra.get("battery")),
                    is_active=is_active,
                    capabilities=[],
                    last_sync_at=None,
                    metadata=safe_metadata,
                )
            )
        return devices

    async def get_picked_summary(self) -> dict[str, Any]:
        """Fetch Xiaomi Health summary highlights from /app/v1/health_summary/get_picked_summary."""
        if not self.is_connected():
            return {}
        base_url = self._region_base_url(self.region)
        result = await self._request(
            base_url,
            "/app/v1/health_summary/get_picked_summary",
            {"basic_data": True, "health_data_report_time": 0},
        )
        return result if isinstance(result, dict) else {}

    async def iter_daily_activity(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[DailyActivity]:
        if not self.is_connected() or not start_date or not end_date:
            return
            yield

        records = await self._fetch_key("steps", start_date, end_date)
        daily: dict[str, dict[str, float]] = defaultdict(
            lambda: {
                "steps": 0,
                "distance_m": 0.0,
                "active_kcal": 0.0,
                "total_kcal": 0.0,
                "floors": 0,
                "active_minutes": 0,
            }
        )
        for item in records:
            payload = self._parse_value(item)
            date_str = self._record_local_date(item)
            daily[date_str]["steps"] += int(payload.get("steps", 0))
            daily[date_str]["distance_m"] += float(payload.get("distance", 0))
            daily[date_str]["active_kcal"] += float(payload.get("calories", 0))

        calorie_records = await self._fetch_key("calories", start_date, end_date)
        calorie_totals: dict[str, float] = defaultdict(float)
        total_kcal_totals: dict[str, float] = defaultdict(float)
        for item in calorie_records:
            payload = self._parse_value(item)
            date_str = self._record_local_date(item)
            calorie_totals[date_str] += float(payload.get("calories", 0))
            if payload.get("total_calories") is not None:
                total_kcal_totals[date_str] += float(payload["total_calories"])

        for date_str, total in calorie_totals.items():
            daily[date_str]["active_kcal"] = total
        for date_str, total in total_kcal_totals.items():
            daily[date_str]["total_kcal"] = total

        for item in await self._safe_fetch_key("floors", start_date, end_date):
            payload = self._parse_value(item)
            date_str = self._record_local_date(item)
            daily[date_str]["floors"] += int(payload.get("floors", 0))

        for item in await self._safe_fetch_key("intensity", start_date, end_date):
            payload = self._parse_value(item)
            date_str = self._record_local_date(item)
            minutes = int(payload.get("duration", payload.get("minutes", 1)) or 1)
            daily[date_str]["active_minutes"] += max(1, minutes)

        for date_str, values in sorted(daily.items()):
            user_id = self.user_id or "unknown"
            yield DailyActivity(
                id=f"mi_fitness_activity_{user_id}_{date_str}",
                provider="mi_fitness",
                source_type="cloud_session",
                source_record_id=None,
                user_id=user_id,
                device_id=None,
                timezone=self.timezone,
                collected_at=None,
                date=date_str,
                steps=int(values["steps"]),
                distance_m=values["distance_m"],
                active_kcal=values["active_kcal"],
                total_kcal=values["total_kcal"] or None,
                floors=int(values["floors"]) or None,
                active_minutes=int(values["active_minutes"]) or None,
            )

    async def _fetch_sleep_scores(
        self, start_date: str, end_date: str
    ) -> dict[str, int]:
        scores: dict[str, int] = {}
        try:
            agg_records = await self._fetch_aggregated(
                "sleep", start_date, end_date, tag="daily_report"
            )
        except Exception:
            return scores
        for item in agg_records:
            payload = self._parse_value(item)
            score = payload.get("sleep_score")
            if score is None:
                continue
            parsed_score = int(score)
            if parsed_score <= 0:
                continue
            day_key = local_date_for_record(
                item.get("time", 0), self.timezone, self._record_zone_offset(item, payload)
            )
            scores[day_key] = parsed_score
        return scores

    async def iter_sleep_sessions(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[SleepSession]:
        """Iterate over verified SleepSegmentReport records from Xiaomi Cloud."""
        if not self.is_connected() or not start_date or not end_date:
            return
            yield

        records = await self._fetch_key("sleep", start_date, end_date)
        day_scores = await self._fetch_sleep_scores(start_date, end_date)
        user_id = self.user_id or "unknown"

        for record in records:
            payload = self._parse_value(record)
            bed_ts = int(payload.get("bedtime") or record.get("time") or 0)
            wake_ts = int(payload.get("wake_up_time") or bed_ts)
            if bed_ts <= 0 and wake_ts <= 0:
                continue
            go_bed_ts = payload.get("bed_timestamp")
            leave_bed_ts = payload.get("out_bed_timestamp")
            zone_offset = self._record_zone_offset(record, payload)
            record_tz = str(record.get("zone_name") or self.timezone)
            wake_local_date = local_date_for_record(wake_ts, record_tz, zone_offset)

            raw_items = payload.get("items") or []
            segments: list[dict[str, Any]] = []
            for seg in raw_items:
                if not isinstance(seg, dict):
                    continue
                state_code = int(seg.get("state", 0))
                stage_name = SLEEP_STATE_STAGE_MAP.get(state_code)
                if not stage_name:
                    continue
                seg_start = int(seg.get("start_time", seg.get("start", 0)))
                seg_end = int(seg.get("end_time", seg.get("end", seg_start)))
                segments.append(
                    {
                        "stage": stage_name,
                        "start_at": utc_instant(seg_start).isoformat(),
                        "end_at": utc_instant(seg_end).isoformat(),
                        "minutes": max(0, round((seg_end - seg_start) / 60)),
                    }
                )

            deep_min = int(payload.get("sleep_deep_duration") or 0)
            light_min = int(payload.get("sleep_light_duration") or 0)
            rem_min = int(payload.get("sleep_rem_duration") or 0)
            awake_min = int(payload.get("sleep_awake_duration") or 0)

            stages: list[SleepStage] = []
            for stage_name, minutes in (
                ("deep", deep_min),
                ("light", light_min),
                ("rem", rem_min),
                ("awake", awake_min),
            ):
                if minutes > 0:
                    stages.append(SleepStage(stage=cast(Any, stage_name), minutes=minutes))

            asleep_min = int(payload.get("duration") or (deep_min + light_min + rem_min))
            elapsed_min = max(0, round((wake_ts - bed_ts) / 60)) if wake_ts > bed_ts else 0
            total_min = max(asleep_min + awake_min, elapsed_min)
            is_nap = (
                bool(payload.get("is_nap"))
                if payload.get("is_nap") is not None
                else (not segments and asleep_min <= 180)
            )
            sleep_score = self._optional_int(payload.get("sleep_score"))
            if sleep_score is None and not is_nap:
                sleep_score = day_scores.get(wake_local_date)

            sid = str(record.get("sid") or "") or None
            native_sleep_id = f"{sid or 'cloud'}_{bed_ts}_{wake_ts}"

            yield SleepSession(
                id=f"mi_fitness_sleep_{user_id}_{native_sleep_id}",
                provider="mi_fitness",
                source_type="cloud_session",
                source_record_id=f"{sid or 'unknown'}:{bed_ts}:{wake_ts}",
                user_id=user_id,
                device_id=sid,
                timezone=record_tz,
                collected_at=None,
                sleep_id=native_sleep_id,
                local_date=wake_local_date,
                start_at=utc_instant(bed_ts),
                end_at=utc_instant(wake_ts),
                go_bed_at=utc_instant(int(go_bed_ts)) if go_bed_ts else None,
                leave_bed_at=utc_instant(int(leave_bed_ts)) if leave_bed_ts else None,
                duration_minutes=total_min,
                time_asleep_minutes=asleep_min,
                time_awake_minutes=awake_min,
                sleep_score=sleep_score,
                sleep_efficiency=self._optional_int(payload.get("sleep_efficiency")),
                avg_hr=self._optional_int(payload.get("avg_hr")),
                min_hr=self._optional_int(payload.get("min_hr")),
                max_hr=self._optional_int(payload.get("max_hr")),
                avg_spo2=self._optional_int(payload.get("avg_spo2")),
                min_spo2=self._optional_int(payload.get("min_spo2")),
                max_spo2=self._optional_int(payload.get("max_spo2")),
                avg_breath_rate=self._optional_int(payload.get("avg_breath")),
                is_nap=is_nap,
                stages=stages,
                segments=segments,
            )

    async def iter_workouts(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[Workout]:
        if not self._connected or not start_date or not end_date:
            return
            yield

        records = await self._fetch_sport_records(start_date, end_date)
        for record in records:
            payload = self._parse_value(record)
            start_ts = int(payload.get("start_time", record.get("time", 0)))
            end_ts = int(payload.get("end_time", start_ts))
            duration_seconds = int(payload.get("duration", max(0, end_ts - start_ts)))
            sid = str(record.get("sid") or "unknown")
            activity_type = str(record.get("key") or record.get("category") or "unknown")
            user_id = self.user_id or "unknown"
            native_id = f"{sid}_{start_ts}_{activity_type}"
            record_timezone = str(record.get("zone_name") or self.timezone)
            extended_metrics = {
                key: payload[key] for key in WORKOUT_METRIC_KEYS if payload.get(key) is not None
            }

            yield Workout(
                id=f"mi_fitness_workout_{user_id}_{native_id}",
                provider="mi_fitness",
                source_type="cloud_session",
                source_record_id=f"{sid}:{start_ts}:{activity_type}",
                user_id=user_id,
                device_id=None if sid == "unknown" else sid,
                timezone=record_timezone,
                collected_at=None,
                workout_id=native_id,
                local_date=local_date_for_record(
                    start_ts, record_timezone, record.get("zone_offset")
                ),
                activity_type=activity_type,
                sport_category=str(record.get("category") or "") or None,
                start_at=utc_instant(start_ts),
                end_at=utc_instant(end_ts),
                duration_minutes=max(0, round(duration_seconds / 60)),
                distance_m=self._optional_float(payload.get("distance")),
                calories_kcal=self._optional_float(payload.get("calories")),
                avg_heart_rate_bpm=self._optional_int(payload.get("avg_hrm")),
                max_heart_rate_bpm=self._optional_int(payload.get("max_hrm")),
                avg_pace_sec_per_km=self._optional_float(payload.get("avg_pace")),
                max_pace_sec_per_km=self._optional_float(payload.get("max_pace")),
                total_steps=self._optional_int(payload.get("steps")),
                extended_metrics=extended_metrics,
                raw_payload=record,
            )

    async def iter_body_measurements(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[BodyMeasurement]:
        if not self.is_connected() or not start_date or not end_date:
            return
            yield

        records = await self._fetch_key("weight", start_date, end_date)
        for item in records:
            payload = self._parse_value(item)
            measured_at = self._record_datetime(item)
            user_id = self.user_id or "unknown"
            yield BodyMeasurement(
                id=f"mi_fitness_weight_{user_id}_{int(item.get('time', 0))}",
                provider="mi_fitness",
                source_type="cloud_session",
                source_record_id=None,
                user_id=user_id,
                device_id=None,
                timezone=self.timezone,
                collected_at=None,
                timestamp=measured_at,
                local_date=self._record_local_date(item),
                weight_kg=float(payload.get("weight", 0)),
                bmi=float(payload["bmi"]) if payload.get("bmi") is not None else None,
                body_fat_pct=self._optional_float(payload.get("body_fat_rate")),
                muscle_mass_kg=self._optional_float(payload.get("muscle_rate")),
                water_pct=self._optional_float(payload.get("moisture_rate")),
                bone_mass_kg=self._optional_float(payload.get("bone_mass")),
                visceral_fat_score=self._optional_int(payload.get("visceral_fat")),
                basal_metabolism_kcal=self._optional_int(payload.get("basal_metabolism")),
                metabolic_age=self._optional_int(payload.get("body_age")),
            )

    async def iter_heart_rate(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[HeartRateSample]:
        if not self.is_connected() or not start_date or not end_date:
            return
            yield

        user_id = self.user_id or "unknown"
        for key, default_type in _HEART_RATE_KEYS:
            records = (
                await self._fetch_key(key, start_date, end_date)
                if key == "heart_rate"
                else await self._safe_fetch_key(key, start_date, end_date)
            )
            for item in records:
                payload = self._parse_value(item)
                bpm = payload.get("bpm")
                if bpm is None:
                    continue
                if key == "heart_rate":
                    sample_type = "passive" if int(payload.get("type", 0)) == 0 else "active"
                else:
                    sample_type = default_type
                ts = int(item.get("time", 0))
                sid = str(item.get("sid") or "") or None
                extra_meta: dict[str, Any] = {}
                if payload.get("prev_bpm") is not None:
                    extra_meta["prev_bpm"] = int(payload["prev_bpm"])
                yield HeartRateSample(
                    id=f"mi_fitness_hr_{user_id}_{ts}_{sample_type}",
                    provider="mi_fitness",
                    source_type="cloud_session",
                    source_record_id=key if key != "heart_rate" else None,
                    user_id=user_id,
                    device_id=sid,
                    timezone=self.timezone,
                    collected_at=None,
                    timestamp=self._record_datetime(item),
                    local_date=self._record_local_date(item),
                    bpm=int(bpm),
                    sample_type=cast(Any, sample_type),
                    metadata=extra_meta,
                )

    async def iter_spo2(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[SpO2Sample]:
        """Iterate over SpO2 blood oxygen measurements."""
        if not self.is_connected() or not start_date or not end_date:
            return
            yield

        user_id = self.user_id or "unknown"
        for key, sample_type in _SPO2_KEYS:
            records = (
                await self._fetch_key(key, start_date, end_date)
                if key == "spo2"
                else await self._safe_fetch_key(key, start_date, end_date)
            )
            for item in records:
                payload = self._parse_value(item)
                spo2_val = payload.get("spo2")
                if spo2_val is None:
                    continue
                pct = int(spo2_val)
                if not 0 < pct <= 100:
                    continue
                ts = self._record_timestamp(item, payload)
                sid = str(item.get("sid") or "") or None
                yield SpO2Sample(
                    id=f"mi_fitness_spo2_{user_id}_{ts}_{sample_type}",
                    provider="mi_fitness",
                    source_type="cloud_session",
                    source_record_id=key,
                    user_id=user_id,
                    device_id=sid,
                    timezone=str(item.get("zone_name") or self.timezone),
                    collected_at=None,
                    timestamp=utc_instant(ts),
                    local_date=local_date_for_record(
                        ts, self.timezone, self._record_zone_offset(item, payload)
                    ),
                    spo2_pct=pct,
                    sample_type=cast(Any, sample_type),
                )

    async def iter_stress(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[StressSample]:
        """Iterate over stress score measurements."""
        if not self.is_connected() or not start_date or not end_date:
            return
            yield

        user_id = self.user_id or "unknown"
        for key, sample_type in _STRESS_KEYS:
            records = (
                await self._fetch_key(key, start_date, end_date)
                if key == "stress"
                else await self._safe_fetch_key(key, start_date, end_date)
            )
            for item in records:
                payload = self._parse_value(item)
                raw_score = payload.get("stress")
                if raw_score is None:
                    continue
                score = int(raw_score)
                if not 0 < score <= 100:
                    continue
                ts = self._record_timestamp(item, payload)
                sid = str(item.get("sid") or "") or None
                yield StressSample(
                    id=f"mi_fitness_stress_{user_id}_{ts}_{sample_type}",
                    provider="mi_fitness",
                    source_type="cloud_session",
                    source_record_id=key,
                    user_id=user_id,
                    device_id=sid,
                    timezone=str(item.get("zone_name") or self.timezone),
                    collected_at=None,
                    timestamp=utc_instant(ts),
                    local_date=local_date_for_record(
                        ts, self.timezone, self._record_zone_offset(item, payload)
                    ),
                    stress_score=score,
                    level=cast(Any, self._stress_level(score)),
                    sample_type=cast(Any, sample_type),
                )

    async def iter_daily_metrics(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> AsyncIterator[DailyHealthMetric]:
        """Iterate over normalized daily wellness metrics from Xiaomi Cloud."""
        if not self.is_connected() or not start_date or not end_date:
            return
            yield

        user_id = self.user_id or "unknown"
        for key, primary_field, unit in _DAILY_POINT_METRIC_KEYS:
            records = (
                await self._fetch_key(key, start_date, end_date)
                if key == "resting_heart_rate"
                else await self._safe_fetch_key(key, start_date, end_date)
            )
            per_day: dict[tuple[str, str | None], tuple[float, dict[str, Any], str]] = {}
            for item in records:
                payload = self._parse_value(item)
                ts = self._record_timestamp(item, payload)
                tz_name = str(item.get("zone_name") or self.timezone)
                date_str = local_date_for_record(
                    ts, tz_name, self._record_zone_offset(item, payload)
                )
                raw_val = payload.get(primary_field)
                if raw_val is None and key == "pai":
                    raw_val = payload.get("daily_pai")
                if raw_val is None and key == "vitality":
                    raw_val = sum(
                        float(payload.get(k) or 0)
                        for k in (
                            "daily_low_intensity_vitality",
                            "daily_medium_intensity_vitality",
                            "daily_high_intensity_vitality",
                        )
                    )
                if raw_val is None:
                    continue
                sid = str(item.get("sid") or "") or None
                per_day[(date_str, sid)] = (float(raw_val), payload, tz_name)

            for (date_str, sid), (val, payload, tz_name) in sorted(per_day.items()):
                sid_part = sid or "cloud"
                yield DailyHealthMetric(
                    id=f"mi_fitness_metric_{user_id}_{date_str}_{key}_{sid_part}",
                    provider="mi_fitness",
                    source_type="cloud_session",
                    source_record_id=key,
                    user_id=user_id,
                    device_id=sid,
                    timezone=tz_name,
                    collected_at=None,
                    date=date_str,
                    metric_key=key,
                    value=val,
                    unit=unit,
                    payload=payload,
                )

        for key, agg_mode, unit in _DAILY_SERIES_METRIC_SPECS:
            records = await self._safe_fetch_key(key, start_date, end_date)
            if not records:
                continue
            grouped: dict[tuple[str, str | None], list[tuple[int, dict[str, Any], str]]] = (
                defaultdict(list)
            )
            for item in records:
                payload = self._parse_value(item)
                ts = self._record_timestamp(item, payload)
                tz_name = str(item.get("zone_name") or self.timezone)
                date_str = local_date_for_record(
                    ts, tz_name, self._record_zone_offset(item, payload)
                )
                sid = str(item.get("sid") or "") or None
                grouped[(date_str, sid)].append((ts, payload, tz_name))

            for (date_str, sid), entries in sorted(grouped.items()):
                entries.sort(key=lambda row: row[0])
                tz_name = entries[-1][2]
                value_num, summary_payload = self._summarize_daily_series_metric(
                    key, agg_mode, entries
                )
                if value_num is None:
                    continue
                sid_part = sid or "cloud"
                yield DailyHealthMetric(
                    id=f"mi_fitness_metric_{user_id}_{date_str}_{key}_{sid_part}",
                    provider="mi_fitness",
                    source_type="cloud_session",
                    source_record_id=key,
                    user_id=user_id,
                    device_id=sid,
                    timezone=tz_name,
                    collected_at=None,
                    date=date_str,
                    metric_key=key,
                    value=value_num,
                    unit=unit,
                    payload=summary_payload,
                )

    @staticmethod
    def _summarize_daily_series_metric(
        key: str,
        agg_mode: str,
        entries: list[tuple[int, dict[str, Any], str]],
    ) -> tuple[float | None, dict[str, Any]]:
        if key == "valid_stand":
            hours = [
                {
                    "start_time": int(p.get("start_time", ts)),
                    "end_time": int(p.get("end_time", ts + 3600)),
                }
                for ts, p, _ in entries
            ]
            return float(len(hours)), {"stand_hours": len(hours), "hours": hours}
        if key == "intensity":
            minutes = sum(
                max(1, int(p.get("duration", p.get("minutes", 1)) or 1))
                for _, p, _ in entries
            )
            return float(minutes), {"active_minutes": minutes, "events": len(entries)}
        field_map = {
            "floors": "floors",
            "energy": "energy",
            "body_momentum": "body_momentum",
            "light_sensitivity_value": "light_sensitivity_value",
        }
        field = field_map[key]
        nums = [float(p[field]) for _, p, _ in entries if p.get(field) is not None]
        if not nums:
            return None, {}
        detail: dict[str, Any] = {
            "count": len(nums),
            "min": min(nums),
            "max": max(nums),
            "avg": round(sum(nums) / len(nums), 2),
            "latest": nums[-1],
        }
        if agg_mode in ("floors", "sum"):
            total = float(sum(nums))
            detail["sum"] = total
            return total, detail
        if agg_mode == "avg":
            return detail["avg"], detail
        return float(nums[-1]), detail

    async def close(self) -> None:
        await self._close_client()
        self._connected = False
