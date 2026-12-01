# Setup & Usage Guide

This guide covers installing `mi-fitness-mcp`, retrieving your Xiaomi credentials, configuring cloud sync, and running the MCP server over `stdio` or HTTP.

## 1. Requirements

- Python `>= 3.11` (tested on `3.11`, `3.12`, `3.13`, and `3.14`)
- A Xiaomi account linked with Mi Fitness / Xiaomi Smart Band or Watch

## 2. Installation

### Option A: `pip` + virtual environment

```bash
git clone https://github.com/kaarlyz/mi-fitness-mcp.git
cd mi-fitness-mcp
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

For development and tests:

```bash
pip install -e '.[dev]'
```

### Option B: `uv` (recommended for isolated CLI or development)

```bash
git clone https://github.com/kaarlyz/mi-fitness-mcp.git
cd mi-fitness-mcp
uv sync
```

## 3. Obtaining `userId` and `passToken`

1. Open `https://account.xiaomi.com` in your browser and sign in.
2. Open browser DevTools (`F12`) → **Application** (Chrome/Edge) or **Storage** (Firefox) → **Cookies** → `https://account.xiaomi.com`.
3. Copy the values of:
   - `userId`
   - `passToken`

> Treat `passToken` like a password. Never commit it to git or paste it into public logs or shell history.

## 4. Configuring the Server

Run the interactive setup wizard:

```bash
mi-fitness-mcp setup \
  --mode mi_fitness_cloud \
  --user-id "<userId>" \
  --region sg \
  --timezone Asia/Jakarta
```

You will be prompted silently for `passToken`. For scripts or pipelines, pass it via stdin or environment variables:

```bash
printf '%s\n' "$MI_FITNESS_PASS_TOKEN" | mi-fitness-mcp setup \
  --mode mi_fitness_cloud \
  --user-id "<userId>" \
  --region sg \
  --timezone Asia/Jakarta \
  --pass-token-stdin
```

### Cloud Regions

Xiaomi hosts Mi Fitness backends by account region (`cn`, `de`, `i2`, `ru`, `sg`, `us`). Pick your region if known; otherwise `mi-fitness-mcp` will probe and persist an accepted global/EU backend automatically during connection.

### Credential Storage (`auto` / `keyring` / `file` / `env`)

By default (`--credential-store auto`), `mi-fitness-mcp` stores credentials in your OS keyring (macOS Keychain, Windows Credential Manager, or Linux Secret Service such as GNOME Keyring / KDE Wallet).

If no OS Secret Service daemon is running (for example on Hyprland/Sway/i3, minimal Linux, SSH, WSL, or containers), `auto` automatically falls back to a restricted local file (`~/.config/mi-fitness-mcp/credentials.json` with `chmod 600`) instead of failing.

You can also force a backend via `--credential-store file` or `MI_FITNESS_CREDENTIAL_STORE`:

- `auto` (default): OS keyring → environment variables (`MI_FITNESS_USER_ID` + `MI_FITNESS_PASS_TOKEN`) → restricted local `credentials.json`
- `keyring`: OS keyring only
- `file`: restricted local `credentials.json` (`0600`) only
- `env`: read `MI_FITNESS_USER_ID` and `MI_FITNESS_PASS_TOKEN` from environment variables at runtime

## 5. Verifying & Syncing

Check paths, credential backend, cloud connectivity, and SQLite database status:

```bash
mi-fitness-mcp paths
mi-fitness-mcp doctor
```

Run an initial sync (defaults to recent dates or specify a range):

```bash
mi-fitness-mcp sync --start-date 2026-01-01 --end-date 2026-12-31
```

Or sync a single data type:

```bash
mi-fitness-mcp sync --type sleep --start-date 2026-11-01 --end-date 2026-11-30
```

## 6. Running the MCP Server

### Standard `stdio` Transport (for local MCP clients)

```bash
mi-fitness-mcp serve
```

Point your MCP client (Claude Desktop, Cursor, Antigravity, Zed, etc.) to the executable in your `.venv`:

```json
{
  "mcpServers": {
    "mi-fitness": {
      "command": "/path/to/mi-fitness-mcp/.venv/bin/mi-fitness-mcp",
      "args": ["serve"]
    }
  }
}
```

### HTTP Transport (Streamable HTTP + Legacy SSE)

For remote clients, web clients, or running as a background user service:

```bash
mi-fitness-mcp serve --transport http --host 127.0.0.1 --port 8765
```

When started without `--auth-token` or `--no-auth`, it generates a random secret token and prints ready-to-use URLs to `stderr`:

- Streamable HTTP with prefix token: `http://127.0.0.1:8765/t/<token>/mcp`
- Legacy SSE with prefix token: `http://127.0.0.1:8765/t/<token>/sse`
- Standard Bearer header endpoint: `http://127.0.0.1:8765/mcp` (`Authorization: Bearer <token>`)
- Health check: `GET /healthz`

For a persistent token across restarts, set `MI_FITNESS_MCP_HTTP_TOKEN` or pass `--auth-token`. See [examples/mi-fitness-mcp.service](../examples/mi-fitness-mcp.service) for a Linux `systemd --user` service template.
