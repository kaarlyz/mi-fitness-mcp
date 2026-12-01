# Distro Migration & Headless Linux Guide

`mi-fitness-mcp` follows the XDG Base Directory Specification (via `platformdirs`), making it straightforward to move your configuration and historical fitness database when switching Linux distros or moving between machines.

## 1. Where Files Live

Run `mi-fitness-mcp paths` on any machine to inspect exact locations:

| Purpose | Default Linux XDG Path | Contains Secrets? |
|---|---|---|
| Server config | `~/.config/mi-fitness-mcp/config.json` | No |
| Fallback credentials (only if OS keyring unavailable) | `~/.config/mi-fitness-mcp/credentials.json` (`chmod 600`) | **Yes (`passToken`)** |
| Local SQLite cache | `~/.local/share/mi-fitness-mcp/mi_fitness.db` | No (personal health metrics) |

(On macOS, `platformdirs` uses `~/Library/Application Support/mi-fitness-mcp`; on Windows, `%LOCALAPPDATA%\mi-fitness-mcp` / `%APPDATA%\mi-fitness-mcp`.)

## 2. Moving to a New Linux Distro

### Step 1: Back up your data on the old machine

Copy your config and SQLite database (optionally excluding `credentials.json` if you prefer to re-run `setup` on the new machine):

```bash
tar -czf mi-fitness-backup.tar.gz \
  -C "$HOME" \
  .config/mi-fitness-mcp/config.json \
  .local/share/mi-fitness-mcp/mi_fitness.db
```

### Step 2: Restore on the new distro

```bash
tar -xzf mi-fitness-backup.tar.gz -C "$HOME"
```

If your username/home path changed on the new distro and `config.json` contains an absolute `database_path` pointing to the old home directory, update `database_path` in `~/.config/mi-fitness-mcp/config.json` (or remove the `database_path` line so it resolves automatically via XDG).

### Step 3: Install & re-authenticate

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
mi-fitness-mcp setup --region sg --timezone Asia/Jakarta
mi-fitness-mcp doctor
```

Because `mi_fitness.db` was restored, all previously synced history and sync watermarks are preserved immediately without re-downloading months of data.

## 3. Window Managers & Headless Linux (`NoKeyringError` / Secret Service)

On minimal distributions or tiling window managers (Hyprland, Sway, i3, dwm), or inside Docker/WSL/SSH sessions, an OS Secret Service daemon (`org.freedesktop.secrets`) may not be running or may be disabled in desktop dotfiles.

### Option A: Use the built-in restricted file store (automatic)

`mi-fitness-mcp` automatically detects when no OS keyring backend is available and stores credentials in `~/.config/mi-fitness-mcp/credentials.json` with `0600` permissions (`-rw-------`). You can also force it explicitly:

```bash
mi-fitness-mcp setup --credential-store file --region sg --timezone Asia/Jakarta
```

### Option B: Pass credentials via environment variables (containers / systemd)

```bash
export MI_FITNESS_CREDENTIAL_STORE=env
export MI_FITNESS_USER_ID="<userId>"
export MI_FITNESS_PASS_TOKEN="<passToken>"
mi-fitness-mcp doctor
```

### Option C: Enable an OS Secret Service daemon

- **KDE / `ksecretd` / KWallet**: Ensure `~/.config/kwalletrc` does **not** disable the wallet or Secret Service API:
  ```ini
  [Wallet]
  Enabled=true

  [org.freedesktop.secrets]
  apiEnabled=true
  ```
  (Note: some Hyprland dotfile installers symlink `~/.config/kwalletrc` with `Enabled=false` and `apiEnabled=false`, which breaks `SecretStorage` for all keyring-based apps.)
- **GNOME Keyring**: Ensure `gnome-keyring-daemon` is installed and started in your PAM or compositor session.
