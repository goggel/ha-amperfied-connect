# Development Environment Setup

## Quick start

Requires Python 3.13 or newer (current Home Assistant releases need it).

```bash
scripts/setup            # creates .venv and installs requirements_dev.txt
source .venv/bin/activate
scripts/test             # pytest
scripts/lint             # ruff format + ruff check --fix
```

On Windows: `python -m venv .venv`, `.venv\Scripts\activate`, then
`pip install -r requirements_dev.txt`.

`pytest-homeassistant-custom-component` installs the matching, pinned Home Assistant
version, so `requirements_dev.txt` has no separate `homeassistant` entry.

## Dev container

`.devcontainer.json` provides a ready-to-use environment (Python 3.13, Ruff, pytest) for
VS Code "Dev Containers" and GitHub Codespaces. It runs `scripts/setup` on creation.

## Tooling

All tool configuration (Ruff, mypy, pytest) lives in `pyproject.toml`.

```bash
pytest
ruff check .
ruff format .
mypy custom_components/amperfied_connect/
```

## CI

`.github/workflows/ci.yml` runs Ruff and pytest, plus hassfest and the HACS validation
action, on every push to `master` and on pull requests.

## IDE notes

- VS Code: select the `.venv` interpreter; use the Ruff extension for formatting.
- PyCharm: Settings -> Project -> Python Interpreter -> select the existing `.venv`.

## Troubleshooting

- Import errors in the IDE: confirm the `.venv` interpreter is selected and reload the window.
- `.venv` stops working after moving or renaming the repo: delete it and run `scripts/setup`.
- Windows PowerShell execution policy error:
  `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser`
