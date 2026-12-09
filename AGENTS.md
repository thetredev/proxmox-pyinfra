# AGENTS.md

Guidance for AI coding agents working in this repository. `CLAUDE.md` only contains `@AGENTS.md`, so this file is the single source of truth.

## Project overview

`proxmox` (the command; the project and distribution name is `proxmox-cli`) is a Python CLI that manages a personal Proxmox VE (PVE) node, "like Terraform, but specific to Proxmox". It will cover CTs and VMs; **only CTs are implemented today** (see "Terms"):

- **`proxmox ct validate <file.hcl> [--json]`**: parses and validates an HCL2 container (CT) definition offline.
- **`proxmox ct plan <file.hcl> [--id ID] [--output DIFF_FILE]`**: compares the definition with the live CT through the PVE API and prints a plan (always a dry run), or stores it as a signed diff file (`-` is standard output).
- **`proxmox ct apply <diff file> [--boot] [--bootstrap] [-I|-N] [--configure INFRA_DIR [--ping FQDN]] [--replan] [--trust-plan]`**: applies a stored plan (`-` is standard input); `ct apply <config file> --plan` plans the file and applies that plan at once (nothing written; `cli.commands.make_plan` is shared with `ct plan`; `--replan` / `--trust-plan` do not go with it).
- **`proxmox ct destroy <file.hcl> | --id ID | --hostname NAME [--prune]`**: destroys a CT; with `--id` / `--hostname` (mutually exclusive, `-i` / `-h`) the file is not read. `-h NAME` is rewritten to `--hostname NAME` before argparse (`parser._hostname_short_option`); a bare `-h` is the normal help, so every parser lists `-h, --help` (a test checks that).
- **`proxmox pve version`**: the PVE version.
- **`proxmox ct start|shutdown|stop|restart <id>`**: power commands for a CT by ID.
- **`bootstrap { }` block**: shell scripts that run once for a newly created CT (on the node with `systemd-nspawn`, then inside the booted CT with `pct exec`), with an optional `internet { }` check before the `booted` scripts and a per-script `timeout`.
- **`proxmox ct configure <file.hcl> --infra INFRA_DIR [--boot] [--ping FQDN] [-- PYINFRA_ARGS]`**: configures the *inside* of a CT by running pyinfra as a subprocess. The CT is the one the file names (`vmid`, else `hostname`).
- **`proxmox check`**: tries the setup from `.env` / the environment: the PVE API (version, nodes), the SSH agent holding the `PROXMOX_SSH_PUBKEY` key, a quick `echo "hello from proxmox-cli"` over SSH, root, `pct` / `systemd-nspawn` on the node, `pyinfra` and `man` here (`selfcheck.check_setup`, one `Check` per step; exit 1 if one failed).
- **`proxmox doc`** (alias **`man`**): runs `man -l` on `src/proxmox/data/proxmox.1`, the generated manual page. **`proxmox doc|man install`** copies it to `<man dir>/man1/proxmox.1` (`manual.install_page`): a directory of `manpath` below the user's home (`$XDG_DATA_HOME/man`, made if `man` then searches it), else an error saying to run as root; root installs below `/usr/local/share/man`.
- **`proxmox ct init --name NAME [--type ct|vm] [DIR]`**: writes `NAME.hcl` (validates as is; node-specific values marked `CHANGE`) and `infra/deploy.py` into DIR (`scaffold.scaffold_ct`); never overwrites (an existing `NAME.hcl` is an error, an existing `deploy.py` is kept); `--type vm` is refused (not implemented). Offline.
- **`proxmox ct exec ID|HOSTNAME [--via auto|ssh|pct] [--address H] [--ssh-user U] [--ssh-port P] [--wait-timeout S] [-- CMD...]`** (alias **`ct console`**): runs the command (no command: a shell, `pct enter` with `pct`) in a running CT through the local `ssh` with the terminal handed over (`remote.run_in_ct`, `build_ssh_argv`); its exit status is the command's. Never starts the CT; `parse_arguments` splits at the first `--` like for `ct configure`. The connection is chosen by `configure.choose_target`, shared with `configure()`.
- **`proxmox ct snapshot ID|HOSTNAME [-n NAME] [-m TEXT]`**, **`ct rollback ID|HOSTNAME [-s NAME]`** (newest snapshot by default; asks, `--yes`). **Every command that changes a CT runs the `snapshot.Snapshots` routine**: `ct apply` (per step through `apply._run_guarded`, except the create step and `METHOD_DESTROY`; the config `digest` is re-read after the snapshot as it moves; bootstrap: per script in `bootstrap_ct`, described "before bootstrap script N/M"; boot), `ct configure` (the pyinfra run, a boot) and the power commands (not when the CT is in the wanted state). `--snapshots {off,atomic,nested}` (default `atomic`; `parser._snapshot_options`, `commands.snapshot_options`; nested is only ever the explicit choice, never implied). atomic: snapshot, change, remove, per change; nested: all kept until the owner (`Snapshots.run`) sees status 0, then removed. A mounted CT is locked (`CT is locked (mounted)`): `bootstrap._run_chroot` therefore mounts per script, inside the snapshot, when snapshots are on (one probe mount first tells the root). Every snapshot is announced as `--> snapshot: NAME, DESCRIPTION`. After a failure the kept ones are named (`report_kept`). Only snapshots of this run (`Snapshots.kept`) are removed. Tests: `FakeApi.writes` leaves snapshot calls out, `snapshot_writes` has them. `ct destroy` and `ct rollback` take none.
- **`proxmox ct diff <diff file> [--trust-plan]`**: prints a stored plan again (`commands.read_diff_file` + `render_plan`), exit 1 if a check failed; reads nothing from the node (offline apart from the plan key). With `-l/--live/--online` it plans the stored `desired` against the live CT (`apply.replan`, shared with `--replan`), prints that plan and names on stderr the changes that are already in place (left out) and the ones that are new; it only reads the node.
- **`proxmox ct list [-j]`**: the CTs of the node (VMs are not listed). **`ct show ID|HOSTNAME`** prints the live CT as HCL2, **`ct import ID|HOSTNAME [-o FILE]`** writes it to `HOSTNAME.hcl` (never overwrites). Both take `-u/--unique` (no MAC addresses; `storage` + `size` instead of the existing `volume`) and `-d/--with-defaults` (also write the options at their default; the live canonical form is filled from the schema defaults); by default MACs and `volume` + `size` are written. Both use `ct_hcl.render_ct`, the reverse of `canonicalize`: planning the written file against the same CT must find no changes (a test checks it with the fake node, and a round trip of `tests/ct/snippet.hcl` checks every schema option). A new option or block therefore also needs `ct_hcl` (it renders from `schema` tables; a block with an own shape, like `firewall`, needs code there).
- **`proxmox version`**: prints the version of this tool (the installed `proxmox-cli` metadata, i.e. `pyproject.toml`).
- Every command takes `-v`/`--verbose`, `-q`/`--quiet`, `--debug`, `--log-file PATH`, `-f`/`--force` (ask nothing, not even for the ID of a CT to destroy; `ct destroy --id` never asks for it, the ID is on the command line) and `-y`/`--yes` (answer yes to yes/no questions); `--force` implies `--yes`. The short ones combine (`-fy`). Options and arguments of a command may come in any order.
- **CLI shape rule:** `proxmox [options] COMMAND [SUBCOMMAND] [arguments]`. Every parser is a `parser._Parser` (no own `-h`) and `build_parser` calls `add_global_options` once on the finished tree, which adds the one "options of every command" group (`-h, --help`, `-v`, `-q`, `--debug`, `--log-file`, `-f`, `-y`) to every parser, also `ct` and `pve`; never add those options to a single parser by hand (tests check that the group is the same everywhere). `--ping` always defaults to google.com (`apply` remembers whether it was given: `ping_given`). A plan stored in a file is always called a "diff file" in help, messages and the README (code and `AGENTS.md` may say plan file). Every option has a long name; the common ones a short one (`-j` json, `-i` id / infra dir / configure, `-o` output, `-b` boot, `-p` ping, `-I` / `-N` bootstrap internet yes / no). New options follow this shape.

Libraries: [proxmoxer](https://github.com/proxmoxer/proxmoxer) (PVE API, plus its `ssh_paramiko` session class as the base of our SSH login), [pyinfra](https://github.com/pyinfra-dev/pyinfra) (inside-CT configuration), `python-hcl2` (parsing), `msgpack` (plan files), `paramiko`, `python-dotenv`, `requests`.

`pyproject.toml` has the hatchling build backend, the `proxmox = "proxmox.cli:main"` script, the `pyinfra.connectors` entry point `pve_lxc`, and the pytest, coverage, ruff and ty settings. Read `README.md` (user documentation) and `configs/ct.hcl` (the full, commented list of every HCL option) before changing behaviour. `PLAN.md` and `OUTLINE.md`, if present, are working documents for the maintainer; check the code, not them, for what exists. Do not mention them in `README.md`.

## Mandatory rules

- **NEVER run the end-to-end tests yourself.** That is `pytest --end-to-end`, `pytest --end-to-end-only` and everything in `tests/e2e/`: they boot a QEMU VM from a developer's Proxmox lab image and talk to its API and SSH. They are a developer-only option. Do not pass `--end-to-end` or `--end-to-end-only` (not even with `--collect-only`), do not run `tests/e2e/` by naming it, do not start `qemu-system-x86_64` for them, and never ask the user to run them for you. A plain `uv run pytest` skips them (they are collected last and skipped with a reason), which is the only way you run the suite.
- **Tests are required.** Every function or member implementation and every behavioral change must come with corresponding `pytest` test case(s). Do not consider a change done until its tests exist and pass.
- **Coverage must stay at or above 80%** (total, across the project). That is the hard floor of this file. The gate in `pyproject.toml` (`[tool.coverage.report] fail_under`) is set to **98** so that a drop is noticed, and the suite is at **100% line and branch coverage**: keep it there, and do not leave a new branch untested.
- **Lint, format and types must pass**: `uv run ruff check`, `uv run ruff format --check`, `uv run ty check` (CI runs all three in the `lint` job).
- **Use `uv`** for all dependency and Python management. Assume `uv` is installed on the host. Do not use bare `pip`, `python -m venv`, or `poetry`.
- **Use `.venv`** as the only working Python environment. Do not create other virtualenvs in the repo.
- **Use uv's own CPython** `cpython-3.15.2-linux-x86_64-gnu` for `.venv`, not the system interpreter. `requires-python` is `>=3.15`.
- **Regenerate the manual page with `./genman.sh` (in the repository root) as the very last step of every task, always, before the final test run and before you report the task as done.** The page `src/proxmox/data/proxmox.1` is generated from the command line definition and `configs/*.hcl` (and holds the project version); leave the regenerated file in the working tree. `tests/test_manpage.py` fails when it is stale.
- **Document user-visible changes** in `README.md` and, for HCL options, in `configs/ct.hcl`. Both are part of the interface.
- **`README.md` is tool-oriented user documentation and never refers to `PLAN.md` or `OUTLINE.md`** (nor to "the plan" of those documents). It is organised as: what the tool is, features, install, quick start, then reference. "Plan" in the README only means the tool's own plan (the output of `proxmox ct plan` and stored plan files); say so where it could be mistaken, e.g. "the output of `proxmox ct plan <config file>` notes every change that needs a reboot".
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
uv run pytest                              # adds --cov, the terminal and HTML (coverage/) reports; the gate is fail_under
uv run pytest tests/test_bootstrap.py -q   # one file
uv run pytest -q --no-cov -x               # quick run while iterating (then do a full run with coverage before finishing)
uv run ruff check                          # lint (rules: E,F,W,I,B,UP,SIM,RUF,PL,S,T20; see [tool.ruff.lint])
uv run ruff format                         # format (line length 120); CI runs ruff format --check
uv run ty check                            # types of src/ and tests/ (tests: a per-file baseline in [[tool.ty.overrides]])
```

When adding dependencies, use `uv add <pkg>` for runtime dependencies and `uv add --dev <pkg>` for development tools. Commit the updated `pyproject.toml` and `uv.lock` together. `ty` is pinned exactly (`ty==1.2.0`): a new version can add diagnostics, so upgrade it on purpose. The ty baseline for the tests (fakes that keep state as attributes of functions, `SimpleNamespace` stand-ins for pyinfra objects, argparse internals) may shrink, never grow. All tool configuration lives in `pyproject.toml`, not in separate files.

## Architecture

Data flow of `proxmox ct plan <file> -o plan.bin` followed by `proxmox ct apply plan.bin`:

```
cli.main                       global options, logging (report.configure_logging), dispatch
  → cli.commands.run_plan      Settings.from_env (once), connect(): API client + SSH shell
  → ct.load_ct_config_with_digest   parse (python-hcl2) every file once, `includes` merge (_BLOCKS), validate, digest
  → ct_validation              schema checks; unknown options are rejected
  → ct_model.canonicalize      "canonical form": plain dicts/lists with normalised values (desired state)
  → plan.build_plan            reads the node through ct_state.PveReader (GET only):
        ct_model.config_from_api / firewall_from_api   live state in the same canonical form
        ct_model.complete_with_defaults                what the file leaves out is reset
        ct_model.diff_config                           → list[Change]
        ct_checks.run_checks                           → list[Check] (ok / failed / unchecked)
        ct_params.create_steps / update_steps          → list[Step] (API calls as data)
  → plan_render / planfile     print, or store as a signed binary plan file (--output)
  → cli.commands.run_apply     `ct apply`: reads the plan file (planfile.read_plan), builds ApplyOptions
  → workflow.apply_and_report
      → apply.apply_plan       _verified_plan (drift check, --replan re-plans) → node must exist
                               → _validate_steps (ct_params.step_problem) → _resolve_secrets → run steps
                               → tasks: wait for Proxmox tasks → re-plan to confirm nothing is left
      → workflow.apply_rounds  a second plan/apply round if something is left
      → workflow.run_bootstrap only for a CT this apply created (or --bootstrap)
      → power.start_ct         boot, if `boot`/--boot/--configure
      → workflow.configure_ct  configure.configure: pyinfra subprocess (apply --configure)
```

`proxmox ct configure` runs the same `workflow.configure_ct` on its own (it needs no apply).

```
```

| Module | Owns |
| --- | --- |
| `cli/__init__.py` | the entry point `main` (re-exported from `cli/main.py`) |
| `cli/main.py` | global options, logging setup, running the command, error printing, exit codes (0, 1, 2 internal, 130 interrupted), `error_locations` |
| `cli/parser.py` | the argparse command tree (`version`, `check`, `doc|man [install]`, `pve version`, `ct init|list|show|import|exec|snapshot|rollback|validate|plan|diff|apply|configure|destroy|start|shutdown|stop|restart`), `split_global_options` (`-v -q --debug --log-file -f -y`, also combined), `GlobalOptions`, `VMID_ARG` |
| `cli/commands.py` | one function per command (`run_validate`, `run_plan`, `run_apply`, `run_destroy`, `run_power`, `run_configure`, `print_tool_version`, `print_pve_version`); the only place that reads `Settings` and creates the client (`create_client`) and shell (`create_shell`); `COMMANDS` maps a parser's `run` to a function name |
| `cli/prompts.py` | every question (`confirmer`, `offline_confirmer`, `confirm_destroy`, `ask_how_to_stop`, `confirm_start`), asked on stderr |
| `ct_hcl.py` | canonical form -> HCL2 text (`render_ct`) for `ct show` / `ct import`; leaves out defaults (unless `with_defaults`), MACs and the existing volume (if `unique`) and texts HCL2 cannot write (`Rendered.skipped`); multi-line texts are `<<-EOT` heredocs where `heredoc_lines` says they read back unchanged (the parser escapes `"` and `\` in heredocs only), else quoted with `\n` |
| `scaffold.py` | `proxmox ct init`: the `NAME.hcl` and `infra/deploy.py` templates (a test validates the generated file) |
| `selfcheck.py` | `proxmox check`: `check_setup` (injectable settings, client, shell, agent probe, environment) |
| `manual.py` | `proxmox doc install`: where `man` searches (`manpath`), per-user or root install |
| `manpage.py` | generates `src/proxmox/data/proxmox.1` from the argparse tree and `configs/*.hcl`; run `./genman.sh` (it runs `uv run python -m proxmox.manpage`) |
| `workflow.py` | what follows a plan: `apply_and_report`, `apply_rounds`, `apply_again`, `run_bootstrap`, `configure_ct`; `ApplyOptions` and `Connection` (settings, client, shell) instead of `argparse.Namespace` |
| `config.py` | `Settings` (PVE login + lazily the SSH login), `PveConfig` / `SshConfig`, `load_environment` (values with their origin) |
| `report.py` | `Reporter` (progress on stderr, quiet/verbose), `configure_logging`, `sanitize`/`terminal_line` (terminal escapes), `redact`/`hide_secrets`/`is_sensitive` |
| `pve.py` | creates the proxmoxer client wrapped in `LoggedApi` (debug log of every call); the `Api`/`Resource` protocols |
| `ssh.py` | `NodeShell` (and the `Shell` protocol the rest of the code uses): commands on the node over SSH, with stdin, a timeout and streamed output; `WRITE_SCRIPT`, `STDIN_SCRIPT`, `loggable` (argv for the debug log, scripts shown as size and SHA-256) |
| `ssh_session.py` | `PublicKeySession` (login with the agent key matching `PROXMOX_SSH_PUBKEY`, known_hosts only) and running one command in its own channel; a module of its own so paramiko is only imported when a command runs |
| `tasks.py` | `ApplyError`, `Timing`, `run_task`, `wait_for_task` (adaptive polling), `wait_until`, `require_ct`, `api_errors()` |
| `schema.py` | every CT option once: HCL name, API name, `Kind`, default, reset value (`SAME`, `None`, `NEVER`), create-only, needs reboot, tool option; the key lists of `ct_validation`, the tables of `ct_model` and the API names of `ct_params` are derived from it |
| `ct.py` | HCL loading and include merging, config digest |
| `ct_validation.py` | value rules for every option (largest module; the allowed keys come from `schema`); `ALIAS_REFERENCE`, `PASSWORD_KEYS`, `MIN_VMID`/`MAX_VMID` |
| `ct_model.py` | canonical form; views of the schema (`SCALAR_OPTIONS`, `BLOCK_OPTIONS`, `VOLUME_OPTIONS`, `ITEM_OPTIONS`, `FIREWALL_OPTIONS`, the defaults and reset tables, `_REBOOT_OPTIONS`); `config_from_api` (reads options by the schema's API name and kind, `_read_options`); diff; reboot notes |
| `ct_params.py` | turns changes into API parameters (`Step`s; the API names come from `schema`); `step_problem` (what a step may contain) |
| `ct_checks.py` | read-only checks against the node (template, storage, bridge, ...) |
| `ct_raw.py` | raw `lxc.*` and `devN` lines of the CT config file (written over SSH); `id_map`, `DISK_KEY` |
| `ct_state.py` | `PveReader` (read-only API access, `find_guest`, `ct_current`), `Guest`, `GuestKind`, `GuestStatus`, `CurrentCt`, `does_not_exist` |
| `plan.py`, `plan_model.py`, `plan_render.py`, `planfile.py` | plan building; data classes, enums and `parse_change_path`; text rendering (incl. bootstrap scripts); the signed binary file format and its key |
| `apply.py` | applying a plan (`ApplyInterrupted` on Ctrl-C), step validation, secret resolution |
| `destroy.py`, `power.py` | destroying a CT; `start_ct`, `stop_ct`, `power_ct` |
| `scalars.py` | the YAML multiline styles for `{{ NAME <operator> }}` (`apply_operator`: block `\|` `>` with chomping and indentation indicators, flow plain / `'` / `"` with escapes); `ct_validation.render_script` calls it, `PLACEHOLDER` matches the operator |
| `bootstrap.py` | `bootstrap` block, including the optional internet check and the ID map; `bootstrap { variables }` are filled into `{{ NAME }}` placeholders by Python (`ct_validation.check_variables` / `render_script`) before a script goes to the shell |
| `configure.py` | `proxmox ct configure`: which CT, how to reach it, waiting until online (`--wait-timeout`, default `DEFAULT_WAIT_TIMEOUT` = 10; bootstrap's internet check keeps `bootstrap.INTERNET_TIMEOUT` = 300), choosing the SSH address (`find_ssh_address`: RFC 1918 / ULA addresses first, then the only interface with a public address; `--via ssh` errors if none answers, `auto` falls back to `pct exec`; applies to CT addresses, not `PROXMOX_HOST`), running pyinfra |
| `snapshot.py` | `Snapshots` (create, delete, rollback, entries, `around` a change, `run`, `finish`, `report_kept`), `SnapshotOptions`, `guarded`, `snapshot_name` |
| `remote.py` | `proxmox ct exec` / `ct console`: `build_ssh_argv` (local `ssh` command line for `ssh` or `pct` via the node login; the node login uses `-i` with the public key and `IdentitiesOnly`), `run_in_ct`, `run_local` |
| `pyinfra_connector.py` | the `@pve_lxc/<node>/<vmid>` pyinfra connector (`pct exec` over SSH) |
| `pve_firewall_data.py` | generated name tables for the PVE firewall |

### Terms

- **CT**: an LXC container. The tool will in the end manage both CTs and VMs (`qemu`), but only CTs are implemented. VMs are listed by the API and not managed yet; code refuses them (`tasks.require_ct`, `Guest.is_ct`). Do not hard-wire "CT only" into new designs (names, schemas, file formats, messages) where a VM would need the same thing; keep the CT-specific parts in the CT modules (`ct_*`, `schema`, `bootstrap`) so a VM counterpart can sit next to them. Do not describe VM support as existing until it is.
- **Canonical form**: the shared dict representation of both the HCL config and the live CT, so they can be compared. Lists are sorted where order does not matter.
- **desired / prior / wanted / config**: `desired` is the canonical configuration, `prior` the live state when the plan was made, `wanted` is `desired` completed with resets for what the file leaves out (existing CTs only). `Plan.config` is the validated configuration `desired` was made from (stored, and re-checked when a plan file is loaded).
- **Step**: one API call (`POST`/`PUT`/`DELETE`), or `Method.SSH` (edit of raw config lines) or `Method.DESTROY` (destroy a removed mount point's disk). A create step's `password` may be a secret reference `{"env": NAME}` / `{"file": PATH}`, resolved at apply time.
- **`prior_digest`** is this tool's hash of the live state (drift detection); **`api_digest`** is Proxmox's own config digest (optimistic lock sent with the config update). Do not confuse them with the plan file's SHA-256 (damage) and HMAC (signature).
- **Check statuses**: `ok`, `failed` (blocks apply), `unchecked` (could not be verified, always reported, never silently treated as fine; e.g. a firewall the token cannot read).

## Invariants: do not break these

- **Planning never changes the node.** `PveReader` only issues `GET`. Writes happen only in `apply`, `destroy`, `power`, `bootstrap` (through `tasks.run_task` or the SSH shell).
- **A plan file is untrusted, executable data.** It is signed (`planfile`: HMAC-SHA256 with the key in `plan_key_path()`, created on the first `--output`, mode 0600; `--trust-plan` skips only the signature). On load, `planfile.check_plan` re-validates the stored `config`, requires `canonicalize(config) == desired`, a valid node name and secret references the config names. At apply, the node must be in `reader.nodes()`, and `apply._validate_steps` restricts methods, paths and parameters (`ct_params.step_problem`; raw-option and destroy steps separately). Anything new that can be read from a plan and executed (a new step type or parameter, a script, a host that ends up in a command) must be validated at load or apply time. Example: `bootstrap.internet_check` and `script_timeout` re-check the bootstrap settings. A changed plan format bumps `PLAN_VERSION` (now 3).
- **The set of managed things is "the whole truth" for existing CTs.** Whatever the HCL file leaves out is reset to the Proxmox default or removed (`complete_with_defaults`, the option tables in `ct_model`). See README "What the configuration removes". Changes here are behavioural and need README/`configs/ct.hcl` updates.
- **Never import `pyinfra` or `pyinfra_cli` in the CLI process.** pyinfra monkey-patches sockets and threads with gevent. `configure.py` runs it as a subprocess; `pyinfra_connector.py` is loaded by pyinfra only and must stay free of proxmoxer/requests and of other `proxmox` modules. The `inventories/host.py` probe also runs in a separate `python -I` process.
- **Wait loops take a `tasks.Timing`** (clock, pause, timeouts); `NodeShell`'s session takes `sleep`/`monotonic`. Tests must never sleep for real: the autouse fixture `no_real_sleep` replaces `time.sleep` (the defaults look it up when called) and fails a test that asks for more than 30 s in total. Copy the existing pattern (`wait_until`, `wait_for_task`, `wait_until_online`, `_require_internet`).
- **Offline commands load no network library.** `paramiko`, `proxmoxer`, `requests` and `msgpack` are imported with PEP 810 `lazy import` everywhere in `src/`, so `validate --json`, `--help` and `import proxmox.cli` never load them (`tests/test_cli.py` checks it in a fresh interpreter). Do not use them at module level: not as a base class (hence `ssh_session.py`), not in a module-level tuple of exceptions (use `tasks.api_errors()` / `cli.main.user_errors()`: an `except` clause evaluates its expression only when an exception is matched), not in a default argument. `pyinfra_connector.py` is exempt (pyinfra loads it).
- **SSH is strict.** `RejectPolicy` + system known_hosts, login through the SSH agent key matching `PROXMOX_SSH_PUBKEY` (the *public* key file); no private key is read from disk. Data a command needs (scripts, config file content) goes on **stdin**, never in argv (`ps`, `MAX_ARG_STRLEN`); every command has a timeout. Raw option and device writes take Proxmox's lock, check a content digest, and replace the file atomically (temp file + `mv`).
- **Secrets stay out of output and credentials stay out of the repo.** Values of sensitive keys (`password`, anything with `token` or `secret`) are shown as `(sensitive)` (`plan_render.shown`, `report.hide_secrets`, `report.redact` in logs and error messages, `--json` unless `--show-sensitive`). `password_env`/`password_file` keep the password out of plans. `configure.clean_env` strips the PVE API credentials from pyinfra's environment. Plan files are written with mode 0600.
- **Text from the node cannot drive the terminal.** `report.sanitize` shows control characters as `\xNN` in rendered plans, task logs, script output and error messages; colours are added after sanitising.
- **Configuration precedence.** `.env` wins over the environment, but `PROXMOX_HOST` and `PROXMOX_TOKEN_VALUE` must come from the same source (`config._require_same_origin`).
- **Error handling.** User-facing failures are `ConfigError`, `ApplyError` (and `StateChangedError`, `ApplyInterrupted`), `PlanError`, `PlanFileError`, `ShellError`, plus proxmoxer/requests errors; `cli.main` prints them as `error: ...` and returns 1 (`ApplyInterrupted` and Ctrl-C: 130). Anything else is `internal error: ...` with exit 2 (`--debug` re-raises it). Where an error was raised is only shown with `--debug`. Raise one of the user-facing errors with an actionable, full-sentence message instead of letting a raw exception escape. Prompts follow one pattern (`cli/prompts.py`): ask on a terminal (question on stderr), `--yes` answers yes, no terminal and no `--yes` is an error.
- **Output conventions.** Standard output carries only a command's result: the rendered plan (`ct plan`), `validate --json`, the versions, the binary plan of `plan --output -`. Everything else goes to standard error: library code reports progress through a `progress` callback (the CLI passes a `report.Reporter`), warnings and debug detail through `logging` (`logging.getLogger(__name__)` under `proxmox`, set up by `report.configure_logging`). Library code never calls `print` (ruff `T20` enforces it outside `cli/`; `Reporter.info` is the one exception).

## Adding or changing a CT option

For a new HCL option, check each of these and add tests in the matching test file:

1. `schema.py`: the `Option` in its table (`TOP_LEVEL` or the block's), in documentation order: kind, API name, default, reset value (`SAME`, `None` to remove, `NEVER`), `create_only`, `reboot`, `tool`. The allowed keys of `ct_validation`, the defaults/reset tables and `_REBOOT_OPTIONS` of `ct_model`, the API names of `ct_params` (also the parameters a step may carry) and the reading in `config_from_api` follow from it.
2. `ct_validation.py`: the value rules.
3. `ct.py`: `_BLOCKS` if it is a block (how includes merge it: `single`, `labelled`, `repeated`; nested blocks go in the inner dict, e.g. `bootstrap` → `internet`).
4. `ct_model.py`: `canonicalize`; `config_from_api` only if the kind's conversion (`_from_api`) does not fit; `diff_config` for a new kind of block.
5. `ct_params.py`: how it goes into the create and update parameters; `_STEP_SHAPES` for a new API path.
6. `ct_checks.py`: a check, if the value refers to something on the node.
7. `ct_hcl.py`: how `ct show` / `ct import` write it (schema-driven for plain options; a new block kind needs code; `tests/test_ct_hcl.py` round-trips `FULL_CT`).
8. `configs/ct.hcl` and `README.md`.

`tests/schema_helpers.py` (`assert_uses_every_schema_option`) and `tests/test_ct.py::test_the_full_config_uses_every_schema_option` keep `FULL_CT` (`tests/ct/snippet.hcl`) exhaustive, including `bootstrap` and `internet`: a new option must appear in it (`password`, `password_env`, `password_file` are alternatives: exactly one is used). `tests/test_schema.py` checks the schema itself (unique names, a default for every option that resets to it, create-only and tool options never reset, every API name allowed in a step, every scalar read back) and that the derived tables are the schema. Options of this tool that are not part of the CT (`boot`, `bootstrap`) are never compared with the node.

## Python conventions

These are recommended defaults; follow the existing code when it differs.

- Target the Python version pinned in `.venv` (3.15.2). Use modern syntax, e.g. `X | None` instead of `Optional[X]`.
- Add type hints to all public functions, methods, and class members. The API client is typed as `pve.Api` (a `Protocol`: called with a path, returns a `Resource` with `get`/`post`/`put`/`delete`), the node's shell as `ssh.Shell` (`run`, `check`, `read_ct_config`, `write_ct_config`); fakes in the tests satisfy them structurally. `ty check` must pass.
- Keep modules small and focused. The CLI entry point is `proxmox.cli:main`; keep the logic it calls in importable modules (`workflow`, the library modules) so it can be tested without invoking the CLI, and pass settings and options as values (`Settings`, `ApplyOptions`), not `argparse.Namespace`. `cli/parser.py` dispatches `ct destroy`, the command tree is plain argparse subparsers; `ct configure` splits its arguments at the first `--` itself (`parse_arguments`). A new parser gets the global options by being part of the tree (`add_global_options`); they document what `split_global_options` takes out. `main` copies `--yes`/`--force` onto the parsed namespace.
- Prefer explicit, descriptive names over abbreviations. Use `snake_case` for functions and variables, `PascalCase` for classes, `UPPER_SNAKE_CASE` for constants. Kinds and statuses are `enum.StrEnum`s (`plan_model.Action`, `Op`, `CheckStatus`, `Method`; `ct_state.GuestKind`, `GuestStatus`; `power.PowerAction`; `configure.Via`; `schema.Kind`); the older `ACTION_*`, `OP_*`, `CHECK_*`, `METHOD_*`, `VIA_*`, `KIND_*` names are aliases of their members. Data fields that come from plan files or the API stay `str` (members compare equal to their strings).
- Handle errors explicitly. Raise specific exceptions with actionable messages; do not swallow exceptions silently.
- Do not use mutable default arguments or global mutable state.
- Keep imports at module top level; avoid `import *`. Heavy third-party libraries are `lazy import`ed (see the invariants).
- Line length is 120 (ruff format). Do not reformat unrelated code by hand; run `uv run ruff format`.

## Testing conventions

- Tests live under `tests/`. Files are named `test_*.py` and mostly follow the module they cover (`test_ssh.py` also covers `ssh_session`, `test_bootstrap.py`, `test_report.py`, `test_schema.py`, ...), with larger areas split by topic (`test_cli.py` for global options and exit codes, `test_cli_plan.py`, `test_cli_configure.py`, `test_ct_include.py`, `test_ct_reference.py`). `stop_ct` is tested in `test_destroy.py`, `start_ct` in `test_power.py`. Put a new test next to the existing tests for that area.
- **End-to-end tests** (`tests/e2e/`, developer-only, see the mandatory rule above): `pytest --end-to-end` (the plugin `tests/e2e_plugin.py`, loaded by `pytest_plugins` in `tests/conftest.py`) boots the lab VM once (`tests/e2e_lab.py`: QEMU with `snapshot=on`, so the image is never written; the API is forwarded to `127.0.0.1:8006` and SSH to `:2206`; waits for both; at the end `system_powerdown` through QEMU's monitor socket, and if the guest does not power off the run prints "Couldn't cleanly shutdown the Proxmox end-to-end testing VM. Kill it yourself with: kill -9 PID" and kills nothing). `pytest --end-to-end-only` runs only the tests of `tests/e2e/` (the other tests are deselected; the plugin lowers the coverage gate of that run to `END_TO_END_COVERAGE` = 80, since the whole-suite gate of 98 cannot be reached by these alone). Without the options the tests in `tests/e2e/` are marked `end_to_end`, skipped, and ordered after all others; with `--end-to-end` they run last. They call `proxmox.cli.main` in this process, so they count in the coverage results. The autouse guards of `conftest.py` (no real client, no sockets, no real sleep) do not apply to tests with the `end_to_end` marker. Configuration of the developer's machine, from the environment and the repository's `.env` (which wins, as for the tool itself; do not read or print it; `e2e_lab.e2e_environment`): `PROXMOX_E2E_IMAGE` (default `/var/lib/pve-lab/pve.qcow2`), `PROXMOX_E2E_TOKEN_VALUE` (an API token of the lab; `PROXMOX_E2E_USER` default `root@pam`, `PROXMOX_E2E_TOKEN_NAME` default `proxmox-cli`), `PROXMOX_E2E_SSH_PUBKEY` (a public key root of the lab accepts, private half in the SSH agent; the lab's host key goes into a test `HOME`'s `known_hosts`), and for the container lifecycle test `PROXMOX_E2E_TEMPLATE` and `PROXMOX_E2E_STORAGE` (a snapshot-capable storage). A test whose variables are missing skips itself. TLS is never verified in these tests (like `curl -k`: `PROXMOX_VERIFY_SSL=false`, no CA bundle, and the readiness probe skips verification), and the container they create is `tests/ct/e2e.hcl` (nesting always on; the tests fill in the template and storage). The helpers themselves (`e2e_lab`, `e2e_plugin`) are unit-tested in `tests/test_e2e_lab.py` with fakes, no VM. `tests/e2e/test_lab_snapshots.py` covers every snapshot variant (apply atomic / nested / off, create-only, bootstrap per script and a failed one, `ct snapshot` / `ct rollback`, the power commands in each mode, `ct configure`), each test on its own container ID (90001, 90002, ...; helpers in `tests/e2e_cts.py`: `Cts` creates from `tests/ct/e2e.hcl` and destroys at the end, `LabApi` looks at snapshots and config). The chroot test skips when the lab image has no `systemd-nspawn`. The cluster resources list lags behind the CT by seconds (a new CT is listed as `CT<ID>`, `unknown`, or still `stopped` after a start): code that decides from a CT's state uses `PveReader.with_current_status`. A new end-to-end test goes into `tests/e2e/` with a file name that is unique across `tests/`.
- Write tests so they run without a live PVE node or network access. `tests/conftest.py` enforces this with autouse fixtures: every test runs in an empty temp directory (no real `.env`; `XDG_CONFIG_HOME` points into it, so the plan key is the test's own), the real proxmoxer client and any socket connection raise `AssertionError`, `time.sleep` never sleeps (`no_real_sleep`), and the `proxmox` logger is reset after each test (`reset_logging`), so `caplog` sees warnings.
  - Reuse the helpers: `tests/fake_pve.py` (`FakeApi`, which also answers `status/current` from its `cluster/resources` unless a test scripts it; `FakeShell`, a `Shell` whose `run` refuses commands unless a subclass answers them; `alma_responses`, `forbidden`, ...), `plan_samples.py`, `samples.py`, `hcl_helpers.py`, `schema_helpers.py`, and the `pve` fixture in `test_cli_plan.py`, instead of writing new fakes. Sample HCL files are in `tests/ct/`.
  - Patch points for CLI tests: `proxmox.cli.commands.create_client` / `create_shell` (and the command functions there, looked up by name), `proxmox.workflow.configure` / `configure_ct` / `apply_plan`, `proxmox.report.use_color`. Pass `tasks.Timing(sleep=..., monotonic=...)` to anything that waits.
  - Mock or stub pyinfra: the CLI test suite replaces the runner; the connector is tested with fakes.
  - Use `tmp_path` and `monkeypatch` for filesystem and environment interaction.
- Cover both success and failure paths, including invalid input and API error responses.
- Keep tests deterministic: no reliance on wall-clock time (pass a fake clock, see `Clock` in `test_bootstrap.py`), random values without fixed seeds, or test ordering.
- Interactive prompts are tested by monkeypatching `sys.stdin.isatty` and `builtins.input`; the question itself is printed to stderr (check `capsys`), `input()` gets no prompt argument.
- Progress, warnings and questions are on stderr: assert on `capsys.readouterr().err`; only results (plan, JSON, version, binary plan) are on `.out`.

## pyinfra / PVE specifics

- This tool does not define pyinfra operations itself; it runs the user's `deploy.py` (see README "Configuring the inside of a CT with pyinfra"). Where operations or example deploys are written, they should be **idempotent**: running the same deploy twice must produce no further changes. Check for existing state before changing it, and test that behavior where practical. Likewise, the apply must be convergent: after it, planning again should show no changes (`apply_plan` verifies this and `workflow.apply_rounds` runs one more round if needed).
- Prefer pyinfra's built-in operations over raw shell commands. When a shell command is unavoidable, make it idempotent (guards, `creates=`, or equivalent).
- Changes to a real PVE node are side effects. Do not run deploys or operations against a live host unless the user asks for it.
- Never commit credentials, API tokens, host secrets, plan keys or real IP/hostnames for private infrastructure. Read them from environment variables or local, git-ignored config. The API login comes from `PROXMOX_HOST`, `PROXMOX_USER`, `PROXMOX_TOKEN_NAME`, `PROXMOX_TOKEN_VALUE`, optional `PROXMOX_VERIFY_SSL` and `PROXMOX_CA_BUNDLE`; SSH from `PROXMOX_SSH_PUBKEY`, `PROXMOX_SSH_USER`, `PROXMOX_SSH_PORT`. These are read from the environment and a `.env` in the working directory (**the file wins**, but host and token must come from the same source; a `.env` readable by others is warned about). `.env` and `/testing` (personal files) are git-ignored; do not read or print their contents.
- Never run anything against a real PVE API yourself. Never even ask the user to do so. Only suggest when printing prompt result summaries if appropriate.
- Commands that work offline and are safe to run: `proxmox ct validate <file> [--json]` (parses and validates only), `--help`, and the test suite.

## Repository hygiene

- **Never commit, amend, tag, or push anything yourself.** Leave changes in the working tree and let the user review and commit them. Only create a commit or push when the user explicitly asks for that specific action. Do not stage files either.
- Do not commit `.venv/`, caches (`__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.coverage`), or build artifacts. These and `coverage/` (the HTML report) are git-ignored; keep them so.
- Keep changes minimal and scoped to the task. Do not reformat unrelated files.
- CI (`.gitlab-ci.yml`) runs two jobs on the `astral/uv` Python 3.15 image: `lint` (`ruff check`, `ruff format --check`, `ty check`) and `test` (`uv run pytest`). For tags, the `pages` job publishes the HTML coverage report (only HTML: the coverage data file is `.coverage`, outside `coverage/`). A change that needs a new tool in CI must also update `pyproject.toml`/`uv.lock`.
- Before reporting a task as complete, run the full test suite with coverage (`uv run pytest`) and the three lint commands, and report the actual result, including any failures.
