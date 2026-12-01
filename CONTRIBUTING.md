# Contributing

Thanks for contributing to `mi-fitness-mcp`!

## Local Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

## Guidelines

- Keep local configs, databases (`*.db`), credential files (`credentials.json`), `.env`, and captured cloud payloads out of git.
- Never commit real `userId`, `passToken`, `serviceToken`, or `ssecurity` values.
- Keep `README.md`, `docs/`, and `tests/snapshots/list_tools.json` aligned with code changes.
- Keep HTTP/cloud tests offline using `respx` mocks (`tests/conftest.py`).

## Verification

Run all checks before opening a pull request:

```bash
ruff check .
pytest -q
python -m build
```
