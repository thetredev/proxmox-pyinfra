# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project overview

`proxmox` is a Python CLI tool that configures a personal Proxmox VE (PVE) node.

- Configuration/automation: [pyinfra](https://github.com/pyinfra-dev/pyinfra)
- PVE API access: [proxmoxer](https://github.com/proxmoxer/proxmoxer)

The project is early stage. `pyproject.toml` is a stub with open TODOs (build backend, `proxmox` CLI entry point at `cli.py`, pytest, coverage). Check the current state of the tree before assuming a layout.

## Mandatory rules

- **Tests are required.** Every function or member implementation and every behavioral change must come with corresponding `pytest` test case(s). Do not consider a change done until its tests exist and pass.
- **Coverage must stay at or above 80%** (total, across the project). Verify with `uv run pytest --cov --cov-fail-under=80`.
- **Use `uv`** for all dependency and Python management. Assume `uv` is installed on the host. Do not use bare `pip`, `python -m venv`, or `poetry`.
- **Use `.venv`** as the only working Python environment. Do not create other virtualenvs in the repo.
- **Use uv's own CPython** `cpython-3.15.2-linux-x86_64-gnu` for `.venv`, not the system interpreter.

## Environment setup

```bash
# Create .venv with uv's managed CPython
uv venv --python cpython-3.15.2-linux-x86_64-gnu .venv

# Install project and dev dependencies into .venv
uv sync
```

Run tools through `uv` so they resolve against `.venv`:

```bash
uv run pytest
uv run pytest --cov --cov-fail-under=80
```

When adding dependencies, use `uv add <pkg>` for runtime dependencies and `uv add --dev <pkg>` for development tools (e.g. `pytest`, `pytest-cov`). Commit the updated `pyproject.toml` and `uv.lock` together.

## Python conventions

These are recommended defaults; follow the existing code when it differs.

- Target the Python version pinned in `.venv` (3.15.2). Use modern syntax, e.g. `X | None` instead of `Optional[X]`.
- Add type hints to all public functions, methods, and class members. Keep `mypy`/`pyright`-clean where a checker is configured.
- Keep modules small and focused. Put the CLI entry point in `cli.py` as planned in `pyproject.toml`; keep the logic it calls in importable modules so it can be tested without invoking the CLI.
- Prefer explicit, descriptive names over abbreviations. Use `snake_case` for functions and variables, `PascalCase` for classes, `UPPER_SNAKE_CASE` for constants.
- Handle errors explicitly. Raise specific exceptions with actionable messages; do not swallow exceptions silently.
- Do not use mutable default arguments or global mutable state.
- Keep imports at module top level; avoid `import *`.

## Testing conventions

- Tests live under `tests/` and mirror the package structure (e.g. `tests/test_cli.py` for `cli.py`). Name test files `test_*.py`, test functions `test_*`.
- Write tests so they run without a live PVE node or network access:
  - Mock `proxmoxer` API clients and calls; never hit a real PVE host from the test suite.
  - Mock or stub pyinfra operations and host/inventory objects, or test the pure functions that build them.
  - Use `tmp_path` and `monkeypatch` for filesystem and environment interaction.
- Cover both success and failure paths, including invalid input and API error responses.
- Keep tests deterministic: no reliance on wall-clock time, random values without fixed seeds, or test ordering.

## pyinfra / PVE specifics

- pyinfra operations should be **idempotent**: running the same deploy twice must produce no further changes. Check for existing state before changing it, and test that behavior where practical.
- Prefer pyinfra's built-in operations over raw shell commands. When a shell command is unavoidable, make it idempotent (guards, `creates=`, or equivalent).
- Changes to a real PVE node are side effects. Do not run deploys or operations against a live host unless the user asks for it.
- Never commit credentials, API tokens, host secrets, or real IP/hostnames for private infrastructure. Read them from environment variables or local, git-ignored config.
- Never run anything against a real PVE API yourself. Never even ask the user to do so. Only suggest when printing prompt result summaries if appropriate.

## Repository hygiene

- **Never commit, amend, tag, or push anything yourself.** Leave changes in the working tree and let the user review and commit them. Only create a commit or push when the user explicitly asks for that specific action.
- Do not commit `.venv/`, caches (`__pycache__/`, `.pytest_cache/`, `.coverage`), or build artifacts. Ensure they are git-ignored.
- Keep changes minimal and scoped to the task. Do not reformat unrelated files.
- Before reporting a task as complete, run the test suite with coverage and report the actual result, including any failures.
