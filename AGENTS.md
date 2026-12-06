# AGENTS.md

Guidance for AI coding agents working in this repository. `CLAUDE.md` only contains `@AGENTS.md`, so this file is the single source of truth.

## Project overview

`proxmox` (README title: `proxmox-pyinfra`) is a Python CLI that manages a personal Proxmox VE (PVE) node, "like Terraform, but specific to Proxmox":

- **`proxmox ct <file.hcl>`**: reads an HCL2 container (CT) definition, compares it with the live CT through the PVE API, prints a plan (always a dry run), and with `--apply` / `--store` applies or stores it.
- **`proxmox ct destroy|start|shutdown|stop|restart`**: destroy a CT, or power commands for a CT.
- **`bootstrap { }` block**: shell scripts that run once for a newly created CT (on the node with `systemd-nspawn`, then inside the booted CT with `pct exec`), with an optional `internet { }` check before the `booted` scripts.
- **`proxmox ct configure`**: configures the *inside* of a CT by running pyinfra as a subprocess.
- **`proxmox version`**: prints the PVE version.

Libraries: [proxmoxer](https://github.com/proxmoxer/proxmoxer) (PVE API, plus its `ssh_paramiko` session), [pyinfra](https://github.com/pyinfra-dev/pyinfra) (inside-CT configuration), `python-hcl2` (parsing), `msgpack` (plan files), `paramiko`, `python-dotenv`, `requests`.

The project is no longer a stub: `pyproject.toml` has the hatchling build backend, the `proxmox = "proxmox.cli:main"` script, the `pyinfra.connectors` entry point `pve_lxc`, pytest and coverage settings. Read `README.md` (user documentation) and `configs/ct.hcl` (the full, commented list of every HCL option) before changing behaviour. `PLAN.md`, if present, is an unimplemented review/proposal, not a description of the code.

## Mandatory rules

- **Tests are required.** Every function or member implementation and every behavioral change must come with corresponding `pytest` test case(s). Do not consider a change done until its tests exist and pass.
- **Coverage must stay at or above 80%** (total, across the project). This is the hard floor, enforced by `fail_under` in `pyproject.toml`. The suite is currently at **100% line and branch coverage**: keep it there, and do not leave a new branch untested.
- **Use `uv`** for all dependency and Python management. Assume `uv` is installed on the host. Do not use bare `pip`, `python -m venv`, or `poetry`.
- **Use `.venv`** as the only working Python environment. Do not create other virtualenvs in the repo.
- **Use uv's own CPython** `cpython-3.15.2-linux-x86_64-gnu` for `.venv`, not the system interpreter. `requires-python` is `>=3.15`.
- **Document user-visible changes** in `README.md` and, for HCL options, in `configs/ct.hcl`. Both are part of the interface.
- **Keep this file (`AGENTS.md`) up to date, always.** Any change that makes a statement here untrue, or that adds something a future agent must know, must update `AGENTS.md` in the same change: new, renamed, moved or removed modules; changed data flow; new or changed invariants, conventions, environment variables, CLI commands/flags or tooling (linters, CI, dependencies); changed test helpers or layout; changed coverage numbers or rules. Do not consider a task done until `AGENTS.md` matches the code. When you notice a stale statement while working on something else, fix it too. Never describe planned or hypothetical behaviour as existing.

## Environment setup

```bash
# Create .venv with uv's managed CPython
uv venv --python cpython-3.15.2-linux-x86_64-gnu .venv

# Install project and dev dependencies into .venv
uv sync
```

Run tools through `uv` so they resolve against `.venv`:

```bash
uv run pytest                              # already adds --cov, --cov-report=term-missing, the HTML report and --cov-fail-under=80 (see addopts)
uv run pytest tests/test_bootstrap.py -q   # one file
uv run pytest -q --no-cov -x               # quick run while iterating (then do a full run with coverage before finishing)
```

When adding dependencies, use `uv add <pkg>` for runtime dependencies and `uv add --dev <pkg>` for development tools (e.g. `pytest`, `pytest-cov`). Commit the updated `pyproject.toml` and `uv.lock` together. No linter, formatter or type checker is configured yet; do not assume ruff, mypy or pyright results exist.

## Architecture

Data flow of `proxmox ct <file> --apply`:

```
HCL file(s)
  → ct.load_ct_config          parse (python-hcl2), `includes` merge (_BLOCKS), then validate
  → ct_validation              schema checks; unknown options are rejected
  → ct_model.canonicalize      "canonical form": plain dicts/lists with normalised values (desired state)
  → plan.build_plan            reads the node through ct_state.PveReader (GET only):
        ct_model.config_from_api / firewall_from_api   live state in the same canonical form
        ct_model.complete_with_defaults                what the file leaves out is reset
        ct_model.diff_config                           → list[Change]
        ct_checks.run_checks                           → list[Check] (ok / failed / unchecked)
        ct_params.create_steps / update_steps          → list[Step] (API calls as data)
  → plan_render / planfile     print, or store as a binary plan file
  → apply.apply_plan           _verified_plan (drift check, --force re-plans) → _validate_steps → run steps
                               → wait for Proxmox tasks → re-plan to confirm nothing is left
  → cli.apply_rounds           a second plan/apply round if something is left
  → bootstrap.bootstrap_ct     only for a CT this apply created (or --bootstrap)
  → apply.start_ct             boot, if `boot`/--boot/--configure
  → configure.configure        pyinfra subprocess (--configure)
```

| Module | Owns |
| --- | --- |
| `cli.py` | argparse, prompts, orchestration (`run_ct`, `apply_and_report`, `apply_rounds`, `apply_again`, `run_bootstrap`, `run_destroy`, `run_power`, `run_configure`), error printing |
| `config.py` | `PveConfig` / `SshConfig` from environment and `.env` |
| `pve.py` | creates the proxmoxer client |
| `ssh.py` | `NodeShell`: commands on the node over SSH (agent key, known_hosts only) |
| `ct.py` | HCL loading and include merging, config digest |
| `ct_validation.py` | option schema and value rules (largest module) |
| `ct_model.py` | canonical form, defaults/reset tables, diff, reboot notes |
| `ct_params.py` | turns changes into API parameters (`Step`s) |
| `ct_checks.py` | read-only checks against the node (template, storage, bridge, ...) |
| `ct_raw.py` | raw `lxc.*` and `devN` lines of the CT config file (written over SSH) |
| `ct_state.py` | `PveReader` (read-only API access), `Guest`, `CurrentCt` |
| `plan.py`, `plan_model.py`, `plan_render.py`, `planfile.py` | plan building, data classes, text rendering, binary file format |
| `apply.py` | applying a plan, task waiting, `start_ct` |
| `destroy.py`, `power.py` | destroy / stop, power commands |
| `bootstrap.py` | `bootstrap` block, including the optional internet check |
| `configure.py` | `proxmox ct configure`: which CT, how to reach it, waiting until online, running pyinfra |
| `pyinfra_connector.py` | the `@pve_lxc/<node>/<vmid>` pyinfra connector (`pct exec` over SSH) |
| `pve_firewall_data.py` | generated name tables for the PVE firewall |

### Terms

- **CT**: an LXC container. VMs (`qemu`) are listed by the API but are never managed; code refuses them.
- **Canonical form**: the shared dict representation of both the HCL config and the live CT, so they can be compared. Lists are sorted where order does not matter.
- **desired / prior / wanted**: `desired` is the canonical configuration, `prior` the live state when the plan was made, `wanted` is `desired` completed with resets for what the file leaves out (existing CTs only).
- **Step**: one API call (`POST`/`PUT`/`DELETE`), or `METHOD_SSH` (edit of raw config lines) or `METHOD_DESTROY` (destroy a removed mount point's disk).
- **`prior_digest`** is this tool's hash of the live state (drift detection); **`api_digest`** is Proxmox's own config digest (optimistic lock sent with the config update). Do not confuse them.
- **Check statuses**: `ok`, `failed` (blocks apply), `unchecked` (could not be verified, always reported, never silently treated as fine).

## Invariants: do not break these

- **Planning never changes the node.** `PveReader` only issues `GET`. Writes happen only in `apply`, `destroy`, `power`, `bootstrap`.
- **A plan file is untrusted, executable data.** `apply._validate_steps` restricts methods and paths; raw-option and destroy steps are validated separately. Anything new that can be read from a plan and executed (a new step type, a script, a host that ends up in a command) must be validated at apply time. Example: `bootstrap.internet_check` re-validates the `internet` settings of a stored plan because the host becomes an argument of `ping`.
- **The set of managed things is "the whole truth" for existing CTs.** Whatever the HCL file leaves out is reset to the Proxmox default or removed (`complete_with_defaults`, the `_RESET_*` tables). See README "What the configuration removes". Changes here are behavioural and need README/`configs/ct.hcl` updates.
- **Never import `pyinfra` or `pyinfra_cli` in the CLI process.** pyinfra monkey-patches sockets and threads with gevent. `configure.py` runs it as a subprocess; `pyinfra_connector.py` is loaded by pyinfra only and must stay free of proxmoxer/requests and of other `proxmox` modules. The `inventories/host.py` probe also runs in a separate `python -I` process.
- **Wait loops take injectable `sleep` and `monotonic`.** Tests must never sleep for real. Copy the existing pattern (`wait_for_task`, `wait_until_online`, `_require_internet`).
- **SSH is strict.** `RejectPolicy` + system known_hosts, login through the SSH agent key matching `PROXMOX_SSH_PUBKEY` (the *public* key file); no private key is read from disk. Raw option and device writes use a lock and a content-digest check on the node.
- **Secrets stay out of output and credentials stay out of the repo.** Passwords are shown as `(sensitive)` via `plan_render.shown`. `configure.clean_env` strips the PVE API credentials from pyinfra's environment. Note that plan files can contain a root password, so they are written with mode 0600; and `--json` currently prints the configuration as is.
- **Error handling.** User-facing failures are `ConfigError`, `ApplyError` (and `StateChangedError`), `PlanError`, `PlanFileError`, `ShellError`, plus proxmoxer/requests errors; `cli.main` prints them as `error: ...` and returns 1. Raise one of these with an actionable, full-sentence message instead of letting a raw exception escape. Prompts follow one pattern: ask on a terminal, `--yes` answers yes, no terminal and no `--yes` is an error (see `confirmer`, `confirm_destroy`, `ask_how_to_stop`, `offline_confirmer`).
- **Output conventions.** There is no `logging` usage: library code reports through a `progress` callback (the CLI passes `print`); the CLI prints results. With `--store -` stdout carries the binary plan, so all messages go to stderr; keep that special case working when adding output to `run_ct`.

## Adding or changing a CT option

The option schema is currently spread over several modules. For a new HCL option, check each of these and add tests in the matching test file:

1. `ct_validation.py`: allowed keys and value rules (`_TOP_LEVEL_KEYS` or the block's key tuple).
2. `ct.py`: `_BLOCKS` if it is a block (how includes merge it: `single`, `labelled`, `repeated`; nested blocks go in the inner dict, e.g. `bootstrap` → `internet`).
3. `ct_model.py`: `canonicalize`, the `*_DEFAULTS` and `_RESET_*` tables, `config_from_api` (reading it back), `diff_config`, `_REBOOT_OPTIONS`.
4. `ct_params.py`: API parameter mapping for create and update.
5. `ct_checks.py`: a check, if the value refers to something on the node.
6. `configs/ct.hcl` and `README.md`.

`tests/schema_helpers.py` (`assert_uses_every_schema_option`) and `tests/test_ct.py::test_the_full_config_uses_every_schema_option` keep `FULL_CT` exhaustive: a new option must appear in it. Options of this tool that are not part of the CT (`boot`, `bootstrap`) are never compared with the node.

## Python conventions

These are recommended defaults; follow the existing code when it differs.

- Target the Python version pinned in `.venv` (3.15.2). Use modern syntax, e.g. `X | None` instead of `Optional[X]`.
- Add type hints to all public functions, methods, and class members. The code uses `Any` for the proxmoxer client (`api: Any`); keep that style until a `Protocol` is introduced.
- Keep modules small and focused. The CLI entry point is `cli.py:main`; keep the logic it calls in importable modules so it can be tested without invoking the CLI. `cli.py` dispatches `ct destroy`, `ct start|shutdown|stop|restart` and `ct configure` by hand before argparse, because `ct` takes a positional config file; keep that when adding subcommands.
- Prefer explicit, descriptive names over abbreviations. Use `snake_case` for functions and variables, `PascalCase` for classes, `UPPER_SNAKE_CASE` for constants. Status/kind values are plain string constants (`ACTION_*`, `OP_*`, `CHECK_*`, `METHOD_*`, `VIA_*`), not enums.
- Handle errors explicitly. Raise specific exceptions with actionable messages; do not swallow exceptions silently.
- Do not use mutable default arguments or global mutable state.
- Keep imports at module top level; avoid `import *`.
- Many lines are longer than 100 characters; there is no enforced limit. Match the surrounding code and do not reformat unrelated lines.

## Testing conventions

- Tests live under `tests/`. Files are named `test_*.py` and mostly follow the module they cover (`test_ssh.py`, `test_bootstrap.py`, ...), with larger areas split by topic (`test_cli_plan.py`, `test_cli_configure.py`, `test_ct_include.py`, `test_ct_reference.py`). Put a new test next to the existing tests for that area.
- Write tests so they run without a live PVE node or network access. `tests/conftest.py` enforces this with autouse fixtures: every test runs in an empty temp directory (no real `.env`), the real proxmoxer client and any socket connection raise `AssertionError`.
  - Reuse the helpers: `tests/fake_pve.py` (`FakeApi`, `FakeShell`, `alma_responses`, `forbidden`, ...), `plan_samples.py`, `samples.py`, `hcl_helpers.py`, `schema_helpers.py`, and the `pve` fixture in `test_cli_plan.py`, instead of writing new fakes. Sample HCL files are in `tests/ct/`.
  - Mock or stub pyinfra: the CLI test suite replaces the runner; the connector is tested with fakes.
  - Use `tmp_path` and `monkeypatch` for filesystem and environment interaction.
- Cover both success and failure paths, including invalid input and API error responses.
- Keep tests deterministic: no reliance on wall-clock time (pass fake `sleep`/`monotonic`, see `Clock` in `test_bootstrap.py`), random values without fixed seeds, or test ordering.
- Interactive prompts are tested by monkeypatching `sys.stdin.isatty` and `builtins.input`.

## pyinfra / PVE specifics

- This tool does not define pyinfra operations itself; it runs the user's `deploy.py` (see README "Configuring the inside of a CT with pyinfra"). Where operations or example deploys are written, they should be **idempotent**: running the same deploy twice must produce no further changes. Check for existing state before changing it, and test that behavior where practical. Likewise, the apply must be convergent: after it, planning again should show no changes (`apply_plan` verifies this and `cli.apply_rounds` runs one more round if needed).
- Prefer pyinfra's built-in operations over raw shell commands. When a shell command is unavoidable, make it idempotent (guards, `creates=`, or equivalent).
- Changes to a real PVE node are side effects. Do not run deploys or operations against a live host unless the user asks for it.
- Never commit credentials, API tokens, host secrets, or real IP/hostnames for private infrastructure. Read them from environment variables or local, git-ignored config. The API login comes from `PROXMOX_HOST`, `PROXMOX_USER`, `PROXMOX_TOKEN_NAME`, `PROXMOX_TOKEN_VALUE`, optional `PROXMOX_VERIFY_SSL`; SSH from `PROXMOX_SSH_PUBKEY`, `PROXMOX_SSH_USER`, `PROXMOX_SSH_PORT`. These are read from the environment and a `.env` in the working directory (**the file wins**). `.env` and `/testing` (personal files) are git-ignored; do not read or print their contents.
- Never run anything against a real PVE API yourself. Never even ask the user to do so. Only suggest when printing prompt result summaries if appropriate.
- Commands that work offline and are safe to run: `proxmox ct <file> --json` (parses and validates only) and the test suite.

## Repository hygiene

- **Never commit, amend, tag, or push anything yourself.** Leave changes in the working tree and let the user review and commit them. Only create a commit or push when the user explicitly asks for that specific action.
- Do not commit `.venv/`, caches (`__pycache__/`, `.pytest_cache/`, `.coverage`), or build artifacts. These and `coverage/` are git-ignored; keep them so.
- Keep changes minimal and scoped to the task. Do not reformat unrelated files.
- CI (`.gitlab-ci.yml`) runs `uv run pytest` on the `astral/uv` Python 3.15 image and publishes the coverage report to GitLab Pages for tags. A change that needs a new tool in CI must also update `pyproject.toml`/`uv.lock`.
- Before reporting a task as complete, run the full test suite with coverage (`uv run pytest`) and report the actual result, including any failures.
