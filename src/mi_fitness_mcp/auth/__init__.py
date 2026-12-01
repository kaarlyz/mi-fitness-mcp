"""Authentication helpers for Mi Fitness cloud API."""

import json
import logging
import os
import re
import uuid
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import keyring
from keyring.errors import KeyringError, PasswordDeleteError
from platformdirs import user_config_dir

logger = logging.getLogger(__name__)


SERVICE_NAME = "mi-fitness-mcp"
ACCOUNT_NAME = "mi_fitness_auth"
LEGACY_USER_ACCOUNT = f"{ACCOUNT_NAME}_user_id"
LEGACY_TOKEN_ACCOUNT = f"{ACCOUNT_NAME}_pass_token"

CREDENTIAL_STORE_ENV = "MI_FITNESS_CREDENTIAL_STORE"
CREDENTIALS_PATH_ENV = "MI_FITNESS_CREDENTIALS_PATH"
ENV_USER_ID = "MI_FITNESS_USER_ID"
ENV_PASS_TOKEN = "MI_FITNESS_PASS_TOKEN"
CredentialStoreMode = Literal["auto", "keyring", "file", "env"]
VALID_CREDENTIAL_STORES: tuple[CredentialStoreMode, ...] = ("auto", "keyring", "file", "env")


@dataclass(frozen=True)
class MiFitnessCredentials:
    user_id: str
    pass_token: str
    version: int = 1


def get_credentials_path() -> Path:
    """Return path for restricted local fallback credentials file."""
    override = os.getenv(CREDENTIALS_PATH_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return Path(user_config_dir(SERVICE_NAME)) / "credentials.json"


def _resolve_store_mode(store: str | None = None) -> CredentialStoreMode:
    raw = (store if store is not None else os.getenv(CREDENTIAL_STORE_ENV, "auto")).strip().lower()
    if not raw:
        return "auto"
    if raw not in VALID_CREDENTIAL_STORES:
        raise ValueError(
            f"Unsupported credential store '{raw}'; expected one of {', '.join(VALID_CREDENTIAL_STORES)}"
        )
    return raw  # type: ignore[return-value]


def _parse_credentials_payload(raw: str) -> MiFitnessCredentials | None:
    try:
        payload = json.loads(raw)
        if payload.get("version") != 1:
            raise ValueError("unsupported credential version")
        user_id = str(payload["user_id"]).strip()
        pass_token = str(payload["pass_token"]).strip()
        if not user_id or not pass_token:
            raise ValueError("empty credentials")
        return MiFitnessCredentials(user_id=user_id, pass_token=pass_token)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        logger.error("Stored Mi Fitness credentials are invalid")
        return None


def _load_file_credentials(path: Path | None = None) -> MiFitnessCredentials | None:
    target = path or get_credentials_path()
    if not target.exists():
        return None
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Failed to read credentials file %s: %s", target, exc)
        return None
    return _parse_credentials_payload(raw)


def _save_file_credentials(
    credentials: MiFitnessCredentials,
    path: Path | None = None,
) -> Path:
    target = path or get_credentials_path()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with suppress(OSError):
        os.chmod(target.parent, 0o700)

    payload = json.dumps(asdict(credentials), indent=2) + "\n"
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_path, target)
    except Exception:
        with suppress(OSError):
            tmp_path.unlink()
        raise
    with suppress(OSError):
        os.chmod(target, 0o600)
    return target


def _delete_file_credentials(path: Path | None = None) -> None:
    target = path or get_credentials_path()
    with suppress(OSError):
        target.unlink(missing_ok=True)


def _load_env_credentials() -> MiFitnessCredentials | None:
    user_id = os.getenv(ENV_USER_ID, "").strip()
    pass_token = os.getenv(ENV_PASS_TOKEN, "").strip()
    if user_id and pass_token:
        return MiFitnessCredentials(user_id=user_id, pass_token=pass_token)
    return None


def get_keyring_status() -> tuple[bool, str]:
    """Check whether an active OS keyring backend is available without accessing secrets."""
    try:
        backend = keyring.get_keyring()
    except Exception as exc:
        return False, type(exc).__name__

    module_name = type(backend).__module__
    class_name = type(backend).__name__
    if module_name.startswith("keyring.backends.fail"):
        return False, "no OS Secret Service / keyring backend"
    if module_name.startswith("keyring.backends.chainer"):
        chained = getattr(backend, "backends", None)
        if not chained:
            return False, "no OS Secret Service / keyring backend"
    return True, f"{module_name}.{class_name}"


class CredentialStore:
    def save(self, credentials: MiFitnessCredentials) -> None:
        keyring.set_password(SERVICE_NAME, ACCOUNT_NAME, json.dumps(asdict(credentials)))

    def load(self) -> MiFitnessCredentials | None:
        raw = keyring.get_password(SERVICE_NAME, ACCOUNT_NAME)
        if raw:
            return _parse_credentials_payload(raw)
        user_id = keyring.get_password(SERVICE_NAME, LEGACY_USER_ACCOUNT)
        pass_token = keyring.get_password(SERVICE_NAME, LEGACY_TOKEN_ACCOUNT)
        if not user_id or not pass_token:
            return None
        credentials = MiFitnessCredentials(user_id=user_id, pass_token=pass_token)
        self.save(credentials)
        self._delete_account(LEGACY_USER_ACCOUNT)
        self._delete_account(LEGACY_TOKEN_ACCOUNT)
        return credentials

    def delete(self) -> None:
        self._delete_account(ACCOUNT_NAME)
        self._delete_account(LEGACY_USER_ACCOUNT)
        self._delete_account(LEGACY_TOKEN_ACCOUNT)

    def _delete_account(self, account: str) -> None:
        with suppress(PasswordDeleteError, KeyringError):
            keyring.delete_password(SERVICE_NAME, account)


credential_store = CredentialStore()


def mask_account_id(account_id: str | None, visible_suffix: int = 4) -> str | None:
    """Mask an account identifier while retaining a short suffix for recognition."""
    if not account_id:
        return None
    if len(account_id) <= visible_suffix:
        return "*" * len(account_id)
    return f"{'*' * (len(account_id) - visible_suffix)}{account_id[-visible_suffix:]}"


def sanitize_diagnostic(
    message: object,
    *,
    user_id: str | None = None,
    pass_token: str | None = None,
) -> str:
    """Remove credential values and cookie-style fields from diagnostic text."""
    sanitized = str(message)
    if pass_token:
        sanitized = sanitized.replace(pass_token, "[REDACTED]")
    if user_id:
        sanitized = sanitized.replace(user_id, mask_account_id(user_id) or "[REDACTED]")
    sanitized = re.sub(
        r"(?i)(passToken|pass_token|token)(\s*[=:]\s*)[^;\s,]+",
        r"\1\2[REDACTED]",
        sanitized,
    )
    if not user_id:
        sanitized = re.sub(
            r"(?i)(userId|user_id)(\s*[=:]\s*)[^;\s,]+",
            r"\1\2[REDACTED]",
            sanitized,
        )
    return sanitized


def save_mi_fitness_token(
    user_id: str,
    pass_token: str,
    *,
    store: str | None = None,
) -> str:
    """Persist credentials to OS keyring or restricted local fallback file."""
    mode = _resolve_store_mode(store)
    credentials = MiFitnessCredentials(user_id=user_id, pass_token=pass_token)

    if mode == "env":
        raise RuntimeError(
            f"Cannot persist credentials when {CREDENTIAL_STORE_ENV}=env"
        )
    if mode == "file":
        _save_file_credentials(credentials)
        return "file"
    if mode == "keyring":
        try:
            credential_store.save(credentials)
        except Exception:
            logger.exception("Failed to save Mi Fitness credentials to OS keyring")
            raise
        _delete_file_credentials()
        return "keyring"

    # auto mode: prefer OS keyring, fall back cleanly to 0600 file on headless/WM distros
    try:
        credential_store.save(credentials)
        _delete_file_credentials()
        return "keyring"
    except KeyringError as exc:
        target = _save_file_credentials(credentials)
        logger.warning(
            "OS keyring unavailable (%s); stored credentials in restricted local file %s",
            type(exc).__name__,
            target,
        )
        return "file"
    except Exception:
        logger.exception("Failed to save Mi Fitness credentials")
        raise


def resolve_credentials_with_source(
    store: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Load credentials and report which backend supplied them."""
    mode = _resolve_store_mode(store)

    if mode == "env":
        creds = _load_env_credentials()
        return (creds.user_id, creds.pass_token, "env") if creds else (None, None, None)

    if mode == "file":
        creds = _load_file_credentials()
        return (creds.user_id, creds.pass_token, "file") if creds else (None, None, None)

    if mode in ("keyring", "auto"):
        try:
            creds = credential_store.load()
            if creds:
                return creds.user_id, creds.pass_token, "keyring"
        except KeyringError as exc:
            logger.debug("OS keyring unavailable (%s); checking fallback sources", type(exc).__name__)
        except Exception:
            logger.exception("Failed to load Mi Fitness credentials from OS keyring")

    if mode == "auto":
        env_creds = _load_env_credentials()
        if env_creds:
            return env_creds.user_id, env_creds.pass_token, "env"
        file_creds = _load_file_credentials()
        if file_creds:
            return file_creds.user_id, file_creds.pass_token, "file"

    return None, None, None


def load_mi_fitness_token() -> tuple[str | None, str | None]:
    """Load Mi Fitness credentials from keyring, environment variables, or local fallback file."""
    user_id, pass_token, _source = resolve_credentials_with_source()
    return user_id, pass_token


def delete_mi_fitness_token() -> None:
    """Remove stored Mi Fitness credentials from keyring and local fallback file."""
    try:
        credential_store.delete()
    except Exception:
        logger.exception("Failed to delete Mi Fitness credentials from keyring")
    _delete_file_credentials()
