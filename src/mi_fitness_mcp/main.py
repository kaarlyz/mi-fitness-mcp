"""CLI for Mi Fitness MCP."""

import argparse
import asyncio
import getpass
import os
import secrets
import sys
from contextlib import suppress
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mi_fitness_mcp.auth import (
    VALID_CREDENTIAL_STORES,
    get_credentials_path,
    get_keyring_status,
    load_mi_fitness_token,
    mask_account_id,
    resolve_credentials_with_source,
    sanitize_diagnostic,
    save_mi_fitness_token,
)
from mi_fitness_mcp.config import Config, get_config_path, load_config, save_config
from mi_fitness_mcp.runtime import create_runtime
from mi_fitness_mcp.server import main as server_main
from mi_fitness_mcp.server import main_http as server_main_http

PROGRAM_NAME = "mi-fitness-mcp"


def _validate_timezone(tz_name: str) -> str:
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone '{tz_name}' (e.g. UTC, Asia/Jakarta)") from exc
    return tz_name


def cmd_setup(args):
    print(f"{PROGRAM_NAME} - Setup Wizard")
    print("=" * 50)
    print()
    user_id = args.user_id or os.getenv("MI_FITNESS_USER_ID")
    if not user_id:
        user_id = input("Mi Fitness user_id: ").strip()

    pass_token = args.pass_token
    if pass_token:
        print(
            "⚠️  --pass-token is deprecated because command-line arguments may be visible; "
            "use --pass-token-stdin, MI_FITNESS_PASS_TOKEN, or the hidden prompt.",
            file=sys.stderr,
        )
    elif args.pass_token_stdin:
        pass_token = sys.stdin.readline().strip()
    else:
        pass_token = os.getenv("MI_FITNESS_PASS_TOKEN")
    if not pass_token:
        pass_token = getpass.getpass("Mi Fitness passToken: ").strip()

    existing_config: Config | None = None
    if get_config_path().exists():
        with suppress(Exception):
            existing_config = load_config()

    region = (
        args.region
        or os.getenv("MI_FITNESS_REGION")
        or (existing_config.region if existing_config and existing_config.region else None)
    )
    if not region:
        region = input("Region [ru]: ").strip() or "ru"

    requested_tz = getattr(args, "timezone", None) or os.getenv("MI_FITNESS_TIMEZONE")
    if requested_tz:
        try:
            timezone = _validate_timezone(requested_tz.strip())
        except ValueError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            sys.exit(1)
    elif existing_config and existing_config.timezone:
        timezone = existing_config.timezone
    else:
        timezone = "UTC"

    if not user_id or not pass_token:
        print("❌ Both user_id and passToken are required")
        sys.exit(1)

    credential_store = getattr(args, "credential_store", None)
    if credential_store is not None:
        stored_in = save_mi_fitness_token(user_id, pass_token, store=credential_store)
    else:
        stored_in = save_mi_fitness_token(user_id, pass_token)

    config_kwargs: dict[str, object] = {
        "mode": "mi_fitness_cloud",
        "region": region,
        "timezone": timezone,
    }
    if existing_config is not None:
        config_kwargs["database_path"] = existing_config.database_path
        config_kwargs["busy_timeout"] = existing_config.busy_timeout
    config = Config(**config_kwargs)  # type: ignore[arg-type]
    save_config(config)

    print("✅ Mi Fitness configuration saved!")
    print(f"   User ID: {mask_account_id(user_id)}")
    print(f"   Region: {config.region}")
    print(f"   Timezone: {config.timezone}")
    if stored_in == "file":
        print(f"   Credentials: Local file ({get_credentials_path()}, chmod 600)")
    elif stored_in == "keyring":
        print("   Credentials: OS keyring")
    print(f"   Next step: run '{PROGRAM_NAME} doctor'")


async def cmd_doctor_async(args):
    print(f"{PROGRAM_NAME} - Doctor")
    print("=" * 50)
    print()
    config_path = get_config_path()
    print(f"Config: {config_path}")

    if not config_path.exists():
        print("❌ Configuration not found")
        print(f"   Run: {PROGRAM_NAME} setup")
        sys.exit(1)

    try:
        config = load_config()
        print("✅ Configuration loaded")
        print(f"   Mode: {config.mode}")
        print(f"   Region: {config.region}")
        print(f"   Timezone: {config.timezone}")

        keyring_ok, keyring_detail = get_keyring_status()
        keyring_label = f"✅ {keyring_detail}" if keyring_ok else f"⚠️  unavailable ({keyring_detail})"
        print(f"   OS Keyring: {keyring_label}")

        credentials = load_mi_fitness_token()
        user_id, pass_token = credentials
        if user_id and pass_token:
            resolved_uid, _, source = resolve_credentials_with_source()
            print("✅ Mi Fitness credentials found")
            if source and resolved_uid == user_id:
                print(f"   Credential source: {source}")
            print(f"   User ID: {mask_account_id(user_id)}")
        else:
            print("❌ Mi Fitness credentials not found")
            print(f"   Run: {PROGRAM_NAME} setup")
            if not keyring_ok:
                print(
                    "   Tip: On headless/WM Linux without a Secret Service, setup stores "
                    f"credentials in {get_credentials_path()} (chmod 600), or set "
                    "MI_FITNESS_USER_ID and MI_FITNESS_PASS_TOKEN."
                )

        database_existed = config.database_path.exists()
        runtime = await create_runtime(config, credentials)
        try:
            adapter = runtime.adapter
            if user_id and pass_token and adapter:
                connected = adapter.is_connected()
                print(f"   Cloud connection: {'✅ Connected' if connected else '❌ Failed'}")
                if connected:
                    print(f"   Resolved region: {adapter.region}")
                    print(f"   Data types: {', '.join(adapter.get_available_data_types())}")
                elif adapter.last_error:
                    print(f"   Error category: {adapter.last_error['category']}")

            print()
            print(f"Database: {config.database_path}")
            if database_existed:
                print("✅ Database is accessible")
            else:
                print("ℹ️  Database initialized")
        finally:
            await runtime.close()
    except Exception:
        print("❌ Failed to load configuration or run diagnostics")
        sys.exit(1)


def cmd_doctor(args):
    asyncio.run(cmd_doctor_async(args))


def cmd_paths(args):
    print(f"{PROGRAM_NAME} - Paths & Environment")
    print("=" * 50)
    config_path = get_config_path()
    creds_path = get_credentials_path()
    keyring_ok, keyring_detail = get_keyring_status()

    db_path = Config().database_path
    if config_path.exists():
        with suppress(Exception):
            db_path = load_config().database_path

    user_id, pass_token, source = resolve_credentials_with_source()

    print(f"Config file:      {config_path} ({'exists' if config_path.exists() else 'missing'})")
    print(f"Credentials file: {creds_path} ({'exists' if creds_path.exists() else 'not present'})")
    print(f"Database file:    {db_path} ({'exists' if db_path.exists() else 'missing'})")
    print(f"OS Keyring:       {'available' if keyring_ok else 'unavailable'} ({keyring_detail})")
    if user_id and pass_token:
        print(f"Active auth:      {source} (User ID: {mask_account_id(user_id)})")
    else:
        print("Active auth:      none")


async def cmd_sync_async(args):
    print(f"{PROGRAM_NAME} - Sync")
    print("=" * 50)
    print()

    try:
        config = load_config()
    except Exception:
        print("❌ Failed to load configuration")
        sys.exit(1)

    if config.mode == "not_configured":
        print("❌ Server is not configured")
        print(f"   Run: {PROGRAM_NAME} setup")
        sys.exit(1)

    user_id, pass_token = load_mi_fitness_token()
    if not user_id or not pass_token:
        print("❌ Mi Fitness credentials not found")
        print(f"   Run: {PROGRAM_NAME} setup")
        sys.exit(1)

    runtime = await create_runtime(config, (user_id, pass_token))
    try:
        adapter = runtime.adapter
        sync_service = runtime.sync_service
        if not adapter or not adapter.is_connected() or not sync_service:
            print("❌ Failed to connect to Mi Fitness API")
            sys.exit(1)

        data_types = [args.type] if args.type else adapter.get_available_data_types()
        print(f"Syncing {len(data_types)} data types...")
        print()
        for data_type in data_types:
            try:
                result = await sync_service.sync_data_type(
                    data_type=data_type,
                    start_date=args.start_date,
                    end_date=args.end_date,
                )
                print(
                    f"✅ {data_type}: {result['added']} added, "
                    f"{result['updated']} updated, {result['skipped']} unchanged"
                )
            except Exception as e:
                error = sanitize_diagnostic(e, user_id=user_id, pass_token=pass_token)
                print(f"❌ {data_type}: {error}")

        print()
        print("Sync completed!")
    finally:
        await runtime.close()


def cmd_sync(args):
    asyncio.run(cmd_sync_async(args))


def main():
    parser = argparse.ArgumentParser(
        prog=PROGRAM_NAME, description="MCP server for Mi Fitness data"
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")
    serve_parser = subparsers.add_parser("serve", help="Run MCP server")
    serve_parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    serve_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP bind host when using --transport http (default: 127.0.0.1)",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="HTTP port when using --transport http (default: 8765)",
    )
    serve_parser.add_argument(
        "--auth-token",
        default=None,
        help="Bearer/URL token for HTTP transport (or set MI_FITNESS_MCP_HTTP_TOKEN)",
    )
    serve_parser.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable HTTP token protection (for trusted local testing only)",
    )
    serve_parser.add_argument(
        "--stateless",
        action="store_true",
        help="Run Streamable HTTP transport in stateless mode",
    )
    serve_parser.add_argument(
        "--json-response",
        action="store_true",
        help="Return application/json instead of text/event-stream for Streamable HTTP",
    )

    setup_parser = subparsers.add_parser("setup", help="Configure the server")
    setup_parser.add_argument("--mode", choices=["mi_fitness_cloud"], help="Setup mode")
    setup_parser.add_argument("--user-id", help="Mi Fitness user ID")
    setup_parser.add_argument(
        "--pass-token",
        help="Deprecated/insecure: Mi Fitness passToken in command-line arguments",
    )
    setup_parser.add_argument(
        "--pass-token-stdin",
        action="store_true",
        help="Read Mi Fitness passToken from standard input",
    )
    setup_parser.add_argument("--region", help="Cloud region (e.g. sg, ru, de, i2, us, cn)")
    setup_parser.add_argument(
        "--timezone",
        help="IANA timezone for local date queries (e.g. Asia/Jakarta, UTC)",
    )
    setup_parser.add_argument(
        "--credential-store",
        choices=[store for store in VALID_CREDENTIAL_STORES if store != "env"],
        default=None,
        help="Credential storage backend (default: auto; falls back to chmod 600 file if keyring is unavailable)",
    )

    subparsers.add_parser("doctor", help="Check configuration and diagnose issues")
    subparsers.add_parser("paths", help="Show XDG config, credentials, and database file paths")

    sync_parser = subparsers.add_parser("sync", help="Sync data from source")
    sync_parser.add_argument(
        "--type",
        choices=[
            "daily_activity",
            "sleep",
            "workouts",
            "body_measurements",
            "heart_rate",
            "spo2",
            "stress",
            "daily_metrics",
        ],
        help="Type of data to sync",
    )
    sync_parser.add_argument("--start-date", help="Start date (YYYY-MM-DD)")
    sync_parser.add_argument("--end-date", help="End date (YYYY-MM-DD)")

    args = parser.parse_args()
    if args.command == "serve" or args.command is None:
        transport = getattr(args, "transport", "stdio")
        if transport == "http":
            auth_token = (
                None
                if args.no_auth
                else (
                    args.auth_token
                    or os.getenv("MI_FITNESS_MCP_HTTP_TOKEN")
                    or secrets.token_urlsafe(24)
                )
            )
            base_url = f"http://{args.host}:{args.port}"
            print(f"{PROGRAM_NAME} HTTP MCP server listening on {base_url}", file=sys.stderr)
            if auth_token:
                print(
                    f"  Streamable HTTP URL: {base_url}/t/{auth_token}/mcp",
                    file=sys.stderr,
                )
                print(
                    f"  Legacy SSE URL:      {base_url}/t/{auth_token}/sse",
                    file=sys.stderr,
                )
                print(
                    f"  Or Bearer header on: {base_url}/mcp  (Authorization: Bearer {auth_token})",
                    file=sys.stderr,
                )
            else:
                print(f"  Streamable HTTP URL: {base_url}/mcp (no auth)", file=sys.stderr)
                print(f"  Legacy SSE URL:      {base_url}/sse (no auth)", file=sys.stderr)
            asyncio.run(
                server_main_http(
                    host=args.host,
                    port=args.port,
                    auth_token=auth_token,
                    json_response=args.json_response,
                    stateless=args.stateless,
                )
            )
        else:
            asyncio.run(server_main())
    elif args.command == "setup":
        cmd_setup(args)
    elif args.command == "doctor":
        cmd_doctor(args)
    elif args.command == "paths":
        cmd_paths(args)
    elif args.command == "sync":
        cmd_sync(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
