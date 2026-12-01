# Security

## Credential Storage

By default (`--credential-store auto`), `mi-fitness-mcp` prefers the operating system keychain via `keyring` (macOS Keychain, Windows Credential Manager, or Linux Secret Service).

On systems where no OS Secret Service daemon is available (headless servers, tiling window managers without Secret Service enabled, containers, or WSL), `mi-fitness-mcp` supports:
- A restricted local credentials file (`~/.config/mi-fitness-mcp/credentials.json`) created atomically with `0600` permissions (owner read/write only) inside a `0700` directory.
- Environment variables (`MI_FITNESS_USER_ID` and `MI_FITNESS_PASS_TOKEN`).

Account identifiers are masked in CLI output and MCP responses, and `passToken` values are redacted from error diagnostics.

## Safe Usage

- Never commit `.env`, `config.json`, `credentials.json`, or `*.db` files to git.
- Avoid passing `--pass-token` on the command line (shell history and process lists may expose arguments); prefer the hidden prompt, `--pass-token-stdin`, or environment variables.
- When running `--transport http`, bind to `127.0.0.1` unless protected behind TLS/reverse proxy, and keep `--no-auth` strictly for trusted local testing.
- If a `passToken` or HTTP auth token is accidentally exposed, treat it as compromised and rotate it immediately.

## Reporting Issues

If you discover a vulnerability or accidental secret exposure, do not post secrets in a public GitHub issue. Share only the minimum redacted details needed to reproduce the issue.
