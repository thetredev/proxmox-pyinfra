# PLAN.md: review and improvement plan

Scope: everything under `src/proxmox/` (about 6.8k lines, 3,612 statements), `tests/`, `configs/ct.hcl`,
`README.md`, `AGENTS.md`, `pyproject.toml` and `.gitlab-ci.yml`, as of commit `04987ba`.

This is the review plan. Each item carries its implementation status (a line under its heading, and the Status column of the table); the summary is in **Implementation status** at the end.

## Baseline

| Metric | Value |
| --- | --- |
| Tests | 2,997 passed in about 22 s (`uv run pytest`) |
| Coverage | 100 % lines and branches (the gate is set to 80 %) |
| Linter / formatter / type checker | none configured, locally or in CI |
| `logging` usage | none: 37 `print(` calls, all user output goes through `print` or a `progress=print` callback |
| Lines over 100 characters | 99, mostly in `cli.py` (23), `ct_params.py` (18) and `ct_model.py` (13) |
| CLI start-up | about 0.22 s for `proxmox ct x.hcl --json`, of which about 0.14 s is importing `proxmox.cli` (paramiko, requests) |

Overall the codebase is in good shape. The test suite is thorough. Side effects are injectable
(`sleep`, `monotonic`, `connect`, `runner`), which keeps tests deterministic. `conftest.py` makes
it impossible to reach a real PVE API or the network. The plan and apply design is careful: steps
are data, they are validated before they run, Proxmox digests give optimistic locking, and
`flock` guards the CT config. Most of what follows is hardening, consolidation and making the
code easier to read, not fixing broken behaviour.

### Things to keep (do not "optimise" these away)

- `paramiko.RejectPolicy` with known_hosts only (`ssh.py:54`), and login through the SSH agent so no private key is read from disk.
- Plan files are written atomically with mode 0600 (`planfile.py:50-63`).
- `_validate_steps` treats a plan file as executable data (`apply.py:287-362`).
- `PveReader` only ever sends `GET` (`ct_state.py:32`).
- pyinfra never runs inside the CLI process (gevent monkey-patching), and the connector module stays isolated from the rest of the package.
- Every wait loop receives `sleep` and `monotonic` as arguments, so tests never sleep for real.

---

## Priorities at a glance

| ID | Area | Severity | Effort | Summary | Status |
| --- | --- | --- | --- | --- | --- |
| S1 | Security | **High** | S | A `.env` file in the current directory overrides the real environment, so the API token can be sent to another host | Done |
| S2 | Security | **High** | M | Plan files are not authenticated; `bootstrap` scripts from a plan run as root on the node and are never shown | Done |
| S3 | Security | Medium | M | Secrets and scripts are passed as argv on the node (visible in `ps`, 128 KiB limit) | Done |
| S4 | Security / Logic | Medium | S | The CT config file on pmxcfs is rewritten in place, not atomically | Done |
| S5 | Security | Medium | S | Password handling: printed by `--json`, stored in plan files, and redaction only matches one path | Done |
| S6 | Security | Low | S | Terminal escape sequences from node data are printed unescaped | Done |
| S7 | Security | Low | S | TLS: the README recommends `VERIFY_SSL=false`; there is no CA bundle or pinning option | Done |
| S8 | Security | Low | S | Hygiene: `clean_env` uses a deny-list; temp files on the node use default permissions | Done |
| L1 | Logic | Medium | S | `destroy_ct` checks cluster resources right after the task finishes, although the code elsewhere says they lag | Done |
| L2 | Logic | Medium | S | SSH commands have no timeout, and stdout is read before stderr (possible hang) | Done |
| L3 | Logic | Medium | S | A firewall that cannot be read is silently left out of the plan | Done |
| L4 | Logic | Low | S | `bootstrap` assumes the default unprivileged ID map (100000:65536) | Done |
| L5 | Logic | Low | S | `_remove_on_node` can raise in `finally` and hide the real error | Done |
| L6 | Logic | Low | S | Condition expressions that are hard to read (tri-state `--apply`, `keep_zero`, ...) | Done |
| G1 | Logging | Medium | M | Add a `Reporter` and `logging` with `-v`/`-q`/`--debug`, one stream policy, and redaction | Done |
| G2 | Logging | Medium | S | Handle Ctrl-C: report how far an apply got; show `error_locations` only with `--debug` | Done |
| R1 | Readability | Medium | M | Remove the repeated helpers (guest lookup ×9, task wait ×5, "is a CT" check ×7, status polling ×3) | Done |
| R2 | Readability | Medium | L | Keep the option schema in one place; today it is spread over 5 modules with diverging tables | Done |
| R3 | Readability | Medium | M | Split `cli.py`; stop passing `argparse.Namespace` into orchestration code | Done |
| R4 | Readability | Low | S | Use `StrEnum` for the string constants; add a `Protocol` for the API client | Done |
| R5 | Readability | Low | S | Fix stale docstrings, misplaced comments, names and README rendering | Done |
| A1 | AI notes | Medium | S | `AGENTS.md` was rewritten (architecture, invariants, checklist); keep it true as the other items land | Done |
| P1 | Performance | Low | S | Look up one CT and poll its status instead of listing the whole cluster each time | Done |
| P2 | Performance | Low | S | Stream `bootstrap` output; stop the pyinfra connector buffering whole files in memory | Done |
| P3 | Performance | Low | S | Poll tasks adaptively; import heavy modules lazily for offline commands | Done |
| T1 | Tooling | Medium | S | Add ruff (lint and format, line length 120) and `ty` to dev dependencies, `pyproject.toml` and CI | Done |
| T2 | Tooling | Low | S | Coverage data file is published to Pages; raise the coverage gate to match reality | Done |

Effort: S is under half a day, M is about a day, L is several days.

---

## 1. Security

### S1: A `.env` in the current directory can redirect the API token (High)

**Status: done.** Mixed-source guard (`config._require_same_origin`), permission warning; precedence unchanged. Tests in `tests/test_config.py`.

**Where:** `config.py:130-138` (`_merge_sources`), `config.py:10` (`DEFAULT_ENV_FILE = Path(".env")`)

**What:** Values in `./.env` *override* the process environment. Suppose the user keeps
`PROXMOX_TOKEN_VALUE` in their shell environment and runs `proxmox` inside a directory they
cloned or downloaded. If that directory's `.env` sets `PROXMOX_HOST=attacker.example` and
`PROXMOX_VERIFY_SSL=false`, the token goes to the attacker in the `Authorization` header. The same
applies to `proxmox ct configure` and to every other command.

**Why it matters:** Infrastructure repos are often cloned and `cd`'d into. Most tools, including
python-dotenv's own default `override=False`, let the real environment win for exactly this
reason.

**Decision (yours): the `.env` file keeps winning over the environment**, as documented in the
README, and there is no `--env-file` option or XDG default for now. So the precedence stays as it
is, and the risk is reduced in other ways:
1. Refuse to combine *credentials from one source* with a *host from the other*. If `PROXMOX_HOST`
   and `PROXMOX_TOKEN_VALUE` come from different layers (`.env` versus the process environment),
   raise a `ConfigError` that names both sources. This closes the scenario above without changing
   precedence.
2. Warn when `.env` is readable by group or others (`stat().st_mode & 0o077`).
3. Not planned for now: `--env-file PATH`, `~/.config/proxmox/env`, and the environment winning over
   `.env`. Revisit them together with the explicit-subcommand CLI.

**Tests:** the file still wins; a host and a token from mixed sources raise an error; the
permission warning (use `tmp_path` and `chmod`).

### S2: Plan files are trusted code but not authenticated (High)

**Status: done.** Bootstrap scripts are listed in the plan and again before they run. Plans are signed with HMAC-SHA256 (key from `planfile.plan_key_path()`, created on the first `--store`); `PLAN_VERSION` is 2; `--trust-plan` skips the signature. `planfile.check_plan` re-validates the stored configuration, and `ct_params.step_problem` plus the node check validate every step before it runs. README and AGENTS.md updated.

**Where:** `planfile.py:1-9, 41-43`; `cli.py:217-229` (`run_bootstrap` reads
`plan.desired["bootstrap"]`); `apply.py:287-310`; `plan_render.py:128-147`

**What:**
- The SHA-256 in the plan header detects corruption, not tampering. Anyone who can write the
  file can recompute the hash.
- `_validate_steps` checks methods and paths. It does not check:
  - the **parameters** of `POST nodes/<node>/lxc` (create) or `PUT .../config`;
  - `plan.node`, which is put unchecked into API paths and into `/etc/pve/nodes/{node}/lxc/{vmid}.conf`;
  - `plan.desired`, which `--force` re-plans from and which `run_bootstrap` executes.
- `bootstrap` scripts are not part of the diff (`ct_model.diff_config` never looks at them).
  `render_plan` therefore never shows them. `proxmox ct --apply plan.bin` runs shell scripts as
  root on the PVE node that the user never saw in the reviewed plan.

**Why it matters:** The README sells the `--store` / `--apply` workflow (review, then apply
later, possibly from another machine or a CI artefact). That makes the plan file a privileged
artefact.

**Proposed change (in order of value):**
1. **Show what will run.** Add a "Bootstrap" section to `render_plan`: script count, first
   lines, and a SHA-256 for each script. Print it again just before `bootstrap_ct` starts.
2. **Validate everything loaded from a plan,** not only the steps:
   - `plan.node` must match `_DOMAIN_LABEL` and must be one of `reader.nodes()`.
   - Create and config params must be a subset of known API keys (derive the list from
     `ct_params._SCALAR_PARAMS` and the other tables).
   - `plan.desired` must pass `validate_ct_config`-equivalent checks in canonical form, or
     simpler: store the validated HCL text and re-validate it on load.
3. **HMAC-signed plans (decided: yes, as long as nobody has to enter a password or secret).**
   The key is generated automatically on the first `--store` (32 random bytes in
   `~/.config/proxmox/plan.key`, mode 0600, no passphrase, no prompt). Store
   `HMAC-SHA256(key, payload)` next to the plain hash, and refuse unsigned or foreign plans unless
   `--trust-plan` is given. Bump `PLAN_VERSION` to 2. A plan that is applied on another machine
   (or in CI) needs the same key file copied there; the error message must say so.
4. Document the trust model in the README and update the plan-file invariant in `AGENTS.md`.

**Tests:** a tampered node, unknown create params, and a tampered bootstrap are rejected;
the HMAC round trip works; a plan from another key is rejected; the render shows bootstrap
scripts.

### S3: Scripts and config text travel as command-line arguments (Medium)

**Status: done.** The written config and the bootstrap scripts go over stdin (`NodeShell.run(stdin=...)`); they are no longer in argv.

**Where:** `ssh.py:142` (the whole CT config is `$4` of `sh -c`); `bootstrap.py:42, 46`
(`/bin/sh -e -c <script>` for `systemd-nspawn` and `pct exec`); proxmoxer `_exec` uses
`shlex.join` of the argv.

**What:**
- Every argument is visible in `/proc/<pid>/cmdline`: on the node, and inside the CT for
  `pct exec`. Any local user or process can read it with `ps`.
- Linux limits a single argument to 128 KiB (`MAX_ARG_STRLEN`), so a large CT config or a large
  script fails with an obscure error.

**Proposed change:** add `NodeShell.run(command, stdin: bytes | None = None)`, implemented with
`transport.open_session()`, `exec_command`, `sendall(stdin)` and `shutdown_write()`. Then:
- `write_ct_config`: `cat > "$tmp"` from stdin (see S4).
- Bootstrap scripts: `sh -e -s` reading the script from stdin. `pct exec` and
  `systemd-nspawn --pipe` both forward stdin.

**Tests:** the fake session records stdin; the argv no longer contains script text.

### S4: The CT config file is rewritten in place (Medium; also correctness)

**Status: done.** `WRITE_SCRIPT` writes a temporary file next to the config, then `mv`s it into place; a trap removes the temporary file on failure.

**Where:** `ssh.py:29-36` (`printf '%s' "$4" > "$1"`)

**What:** `>` truncates first, then writes. If the SSH session dies, `printf` fails, or pmxcfs
returns an error halfway, the result is an empty or partial `/etc/pve/nodes/.../<vmid>.conf`.
That is a broken CT, and pmxcfs replicates it to the whole cluster. Proxmox's own
`PVE::Tools::file_set_contents` writes a temporary file in the same directory and `rename`s it
into place.

**Proposed change:** while still holding the flock, write to `"$1.tmp.$$"` (from stdin, S3),
then `mv -f "$1.tmp.$$" "$1"`. Add `trap 'rm -f "$1.tmp.$$"' EXIT`. Keep the digest check as it
is.

**Tests:** assert the script text; a test with a fake shell that fails the write shows the
original content is kept (the simulation lives in `tests/fake_pve.py` or `test_ssh.py`).

### S5: Password handling (Medium)

**Status: done.** `--json` hides secrets unless `--show-sensitive` is given. Redaction works on key names anywhere (`report.is_sensitive`). `password_env` and `password_file` are resolved at apply time (`apply._resolve_secrets`), so the plan holds only the reference.

**Where:** `cli.py:111-113` (`--json` dumps the validated config, including `password`);
`ct_model.py:27-36` (`password` goes into `desired`, so into plan files);
`ct_params.py:156-158`; `plan_render.py:20` (`_SENSITIVE = ("password",)`, exact path match only)

**Proposed change:**
1. Redact sensitive keys in `--json` output by default; add `--show-sensitive` for people who
   need them.
2. Turn `_SENSITIVE` into a set of canonical *keys* and redact them wherever they appear in a
   path or nested value, so a future `*.password` or a token-like option is covered too.
3. Add `password_env = "VAR"` or `password_file = "path"` as alternatives to a plaintext
   `password`. Resolve them **at apply time**, so the secret is never written to the plan file;
   the plan stores only the reference. The `configs/ct.hcl` docs already warn about committing
   the plaintext password; this gives users a way out.

**Tests:** `--json` redaction; a plan built with `password_env` contains no secret;
apply resolves it; a missing variable fails before any step runs.

### S6: Terminal escape injection (Low)

**Status: done.** `report.sanitize` is applied to rendered plans, task logs, script output and error messages.

**Where:** `plan_render.format_value` (`plan_render.py:29-41`) escapes only `\`, `"` and
newline. Also: `_task_log_tail` (`apply.py:423-429`), bootstrap output (`bootstrap.py:144-145`),
and error messages that quote node data.

**What:** A CT `description`, a hostname, or a task log line containing `\x1b]...`
sequences is written raw to the terminal. That can rewrite earlier lines or change the
window title. Low risk, but cheap to close.

**Proposed change:** add a `sanitize(text)` helper that replaces C0/C1 control characters
(except `\n` and `\t` where they belong) with `\xNN`. Use it in `format_value`, task logs and
script output. Colour codes stay, because they are added after sanitising.

### S7: TLS verification (Low)

**Status: done.** `PROXMOX_CA_BUNDLE` is passed to requests as `verify`. The README example uses the node's CA. A warning is printed whenever verification is off.

**Where:** `README.md` "TLDR" uses `PROXMOX_VERIFY_SSL=false`; `config.py:39`.

**Proposed change:**
- Add `PROXMOX_CA_BUNDLE=/path/to/pve-root-ca.pem`. proxmoxer passes `verify_ssl` on to
  `requests`' `verify`, which accepts a path; check this against the pinned proxmoxer version
  before relying on it.
- Change the README example to fetch `/etc/pve/pve-root-ca.pem` and use it, and mention
  `false` only as a last resort.
- Print a one-line warning on stderr whenever verification is off.

### S8: Smaller hygiene items (Low)

**Status: done.** The temporary directory on the node is made with `mktemp -d` and removed afterwards; the plan read from stdin is limited to 64 MiB. Of the two ways for `clean_env`, the first was chosen (decided with the user): it stays a deny-list, widened to `PROXMOX_TOKEN*` and `*_TOKEN_VALUE`, so a deploy still sees its own variables. The allow-list is not wanted.

- **`clean_env` uses a deny-list** (`configure.py:34, 522-524`). It strips three names. Also
  strip any `PROXMOX_TOKEN*` and `*_TOKEN_VALUE`, or switch to an allow-list (PATH, HOME,
  SSH_AUTH_SOCK, LANG/LC_*, TERM, PYTHON*, VIRTUAL_ENV, plus a user-configurable extra list).
- **pyinfra connector temp files** (`pyinfra_connector.py:123-146`). The file is uploaded to a
  predictable `/tmp/pyinfra-<hash>` on the node with default permissions, then pushed into the
  CT. Deployed files can contain secrets. Use `mktemp` on the node (mode 0600), or `chmod 600`
  before the upload, and remove the file in `finally` (this already happens).
- **Read the plan from stdin with a size limit** (`cli.py:180-181`), for example 64 MiB, so
  piping in the wrong thing fails fast.

---

## 2. Logic: branches and behaviour that stand out

### L1: `destroy_ct` can report failure for a CT that was destroyed (Medium)

**Status: done.** `destroy_ct` polls with `wait_until` until the CT is gone. A 404, or a "does not exist" answer, counts as gone (`ct_state.does_not_exist`).

**Where:** `destroy.py:129-130`, compared with the comment at `destroy.py:73-74`.

`stop_ct` notes that "the cluster resources lag behind" and polls until they agree.
`destroy_ct` checks `cluster/resources` **once**, right after the task finishes, and raises
`ApplyError("... still exists ...")` if the CT is still listed. That will happen sometimes.

**Change:** poll with a deadline, like `stop_ct` does. Better, use the shared
`wait_until(...)` helper from R1. Treat a 404/500 "does not exist" from
`GET nodes/<node>/lxc/<vmid>/status/current` as proof that the CT is gone.

**Tests:** a fake that lists the CT for one more poll passes; one that keeps listing it times out.

### L2: SSH commands can hang forever (Medium)

**Status: done.** `PublicKeySession.run` has a per-command timeout, reads stdout and stderr as they arrive, and streams lines through `on_output`.

**Where:** `ssh.py:85-87, 105-115`; proxmoxer `SshParamikoSession._exec` reads all of stdout,
*then* all of stderr.

- There is no timeout on any command. A `bootstrap` script that waits for input or hangs on the
  network blocks `--apply` forever. So does a `pct exec` into a frozen CT, or a stuck `pct mount`.
- Reading stdout to EOF before touching stderr can deadlock when a command writes more to
  stderr than the SSH channel window holds (verbose `dnf`/`apt` output is a realistic case).
  paramiko only adjusts the window when stderr is read.

**Change:** implement `run()` directly on the paramiko transport (this is also needed for S3):
- `set_combine_stderr(True)` where separate streams are not needed, or read both streams
  concurrently with `select` on the channel;
- a per-command `timeout` (a default plus an override; bootstrap scripts get a configurable
  `bootstrap.timeout`, for example 30 minutes by default);
- stream output lines to the reporter as they arrive (P2).

### L3: A firewall that cannot be read is silently skipped (Medium)

**Status: done.** When the firewall cannot be read and the configuration has none, an `unchecked` check says so. Network errors propagate.

**Where:** `plan.py:254-259` (`_read_current`)

If `GET .../firewall/...` raises `ResourceException` and the config has no `firewall` block,
the plan goes on without the live firewall. The user is not told. `complete_with_defaults` then
cannot reset firewall rules that exist on the node, so "the HCL file is the whole truth" is
silently not true for the firewall.

**Change:** add `Check("firewall", CHECK_UNCHECKED, "could not be read: <status> (needs VM.Audit / Sys.Audit?)")`
to the plan. Also catch `requests.RequestException` here, or deliberately let it propagate, and
add a comment saying which.

### L4: `bootstrap` assumes the default ID map (Low)

**Status: done.** `ct_raw.id_map` reads `lxc.idmap`; a map that nspawn cannot express is refused. `mounted_root` warns when it falls back; `RequestException` is caught.

**Where:** `bootstrap.py:24-26, 36-41`

`--private-users=100000:65536` is hard-coded. A CT with a custom `lxc.idmap`, or a node with a
non-default `/etc/subuid`, gets files written with the wrong owners in `initial` scripts.

**Change:** read the `lxc.idmap` lines from the CT config (the SSH read already exists in
`NodeShell.read_ct_config`). If there are any, and they are not a single contiguous `u 0 B N` /
`g 0 B N` pair, refuse with a clear message. Otherwise derive base and range from them.

Related: `mounted_root` (`bootstrap.py:49-52`) silently falls back to
`/var/lib/lxc/<vmid>/rootfs` when it cannot parse the `pct mount` output. Log that fallback as a
warning (G1).

Related: `_run_initial` catches `ResourceException` and `ValueError`, but not
`requests.RequestException` (`bootstrap.py:105-108`). Every other API call site catches both.

### L5: An exception raised in `finally` can hide the real error (Low)

**Status: done.** `tasks`/`pyinfra_connector._removed_afterwards` warns about a failed cleanup and re-raises the original error.

**Where:** `pyinfra_connector.py:142-143, 175-176, 179-182`

`_remove_on_node` raises `OSError` from inside `finally`. If `pct push` or `pct pull` already
failed, the user sees "cannot remove /tmp/..." instead of the real failure.

**Change:** clean up on a best-effort basis inside `finally` (log a warning when removal fails).
Raise the cleanup error only when the main operation succeeded.

### L6: Conditions worth rewriting for clarity

**Status: done.** All listed rewrites: `ApplyMode`, `plan.ok`, `_is_unset`, `comparable`, `_resolve_identity`, `_changed_since` (replaces `_digest_or_none`), the dispatch table in `power`, the label handling in `ct.py`, the `match` in `ct_checks`.

These are not bugs, but each one takes a second read.

| Where | Current | Suggested |
| --- | --- | --- |
| `cli.py:95` | `args.apply is not None and args.apply is not True` (`--apply` is None, True or a Path) | Turn it into an explicit mode right after parsing: `mode = ApplyMode.PLAN / PLAN_AND_APPLY / APPLY_STORED` and `plan_path: Path | None`. Every `args.apply is True` check then reads as `mode is ApplyMode.PLAN_AND_APPLY` |
| `cli.py:198` | `if not bootstrapped and (plan.desired.get("boot") or args.boot or args.configure is not None)` | `wants_running = ...`; `if wants_running and not bootstrapped:` |
| `ct_params.py:388` | `if value or (keep_zero and value == 0 and value is not None and not isinstance(value, bool))` (`value == 0` already rules out `None`) | A small `_is_unset(value, keep_zero)` with three early returns: `None`, `False` or empty means unset; `0` is unset unless `keep_zero` |
| `plan.py:194-196` | `comparable = desired if compare_lxc or "lxc" not in desired else {...}` | `comparable = dict(desired)`; `if not compare_lxc: comparable.pop("lxc", None)` |
| `configure.py:618-626` | Two `if vmid is None and hostname is None` blocks with an override in between | `vmid, hostname = _resolve_identity(vmid, hostname, hcl, infra)`, which raises when both are missing |
| `ct.py:477` | `((label, body),) = block.items() if len(block) == 1 else ((None, None),)` | `if len(block) != 1: merged.append(block); continue` and then `(label, body), = block.items()` |
| `ct_checks.py:262-275` | `is_disk` can be `bool`, `None` or `re.Match`; `if` and `if/elif` are mixed | `is_disk = bool(...)`; one `match` on `(key, change.op, change.note)` |
| `apply.py:102, 197` | `any(check.status == CHECK_FAILED ...)` repeated | `if not plan.ok:` (the property exists already, `plan_model.py:84-87`) |
| `ct_model.py:781-782` | `cur = current if existing else {}` and `use_defaults = existing` | Use `existing` directly; callers already pass `{}` for a new CT |
| `power.py:54-77` | `if/elif/else` over the action strings, with `restart` as the implicit `else` | A dispatch dict `{START: _start, ...}`, or `match action:` with an explicit `case RESTART:` |
| `cli.py:256-261` | `_digest_or_none` turns `ConfigError` and `OSError` into `None`, and the reason is lost | Return the error text and include it in the "Not planning again" message |

---

## 3. Logging and diagnostics

### G1: One reporting path, with levels and redaction (Medium)

**Status: done.** `report.Reporter`, `logging` under `proxmox`, `-v`/`-q`/`--debug`/`--log-file`, progress on stderr, redaction in logs and error messages. The SSH debug log shows a script argument as its size and SHA-256 (`ssh.loggable`), never its text.

**Today:**
- 35 `print` calls in `cli.py`. Library code receives `progress=print` or a lambda.
  `bootstrap._run` calls `print` directly (`bootstrap.py:145`), bypassing `progress`.
- Streams are inconsistent. Apply progress goes to stdout. The `--store -` messages go to
  stderr. Bootstrap script output goes to stdout. Warnings are just text with a `warning:`
  prefix (`bootstrap.py:122`).
- There is no verbose or debug mode. When something goes wrong there is no record of which API
  calls were made, with what parameters, or how long they took.

**Proposal:**
1. Add a small `proxmox/report.py` with a `Reporter` protocol, `info()`, `warn()`, `step(i, n, text)`,
   `output(line)` (script output) and `debug()`. Pass it where `progress` goes today; keep
   `Progress = Callable[[str], None]` as an adapter so tests barely change.
2. Back it with the standard `logging` module (`logging.getLogger("proxmox.<module>")`) for
   debug-level detail, configured once in `cli.main`.
3. CLI flags: `-v/--verbose` (debug: every API call with method, path, **redacted** params and
   duration; every SSH command, with argv redacted for script bodies), `-q/--quiet` (warnings and
   errors only), `--debug` (verbose plus `error_locations` plus a full traceback).
4. **Stream policy (decided: yes, progress moves to stderr):** stdout carries only the primary result (rendered plan, `--json`, version,
   binary plan). Everything else goes to stderr: progress, prompts, warnings, script output.
   This makes `--store - | --apply -` and `> file` redirections predictable without the
   special-casing in `confirmer(on_stderr=...)` and `run_ct`. **This is a visible behaviour
   change** (`proxmox ct x.hcl --apply > log.txt` no longer captures the progress; use `2>&1`), so it
   should land as its own commit with tests and a README note.
5. **Redaction in one place:** a `redact(params)` that hides `password`, `ssh-public-keys` (not
   secret, but noisy), `digest`, and any `*token*` key. Use it in debug logs and in error
   messages that echo step params (`apply.py:360, 362`).
6. Optional: `--log-file PATH`, a timestamped debug log for every apply, useful as an audit
   trail of what was changed on the node.

**Tests:** the `caplog` fixture for levels; `capsys` for the stream split; a redaction unit test.

### G2: Interrupts and error output (Medium)

**Status: done.** `ApplyInterrupted` (exit 130) says which step was interrupted; `error_locations` shows only under `--debug`; an unexpected error exits 2 as `internal error`.

- **Ctrl-C during apply** prints a Python traceback, and the user does not learn which steps
  ran. Catch `KeyboardInterrupt` in `apply_plan`'s step loop and re-raise as
  `ApplyError("interrupted during step i/n (...); i-1 earlier step(s) were applied ...")`.
  In `main`, map it to exit code 130.
- **`error_locations`** (`cli.py:708-730, 759-760`) prints `file:line in function` for *every*
  user-facing error, such as a missing config file or a failed check. That is noise for users
  and useful for developers. Show it only with `--debug`.
- **Unexpected exceptions** (`KeyError`, `ValueError` from parsing API data) currently escape
  `main` as a raw traceback. Catch `Exception` last and print
  `internal error: ... (run with --debug for details)`, with exit code 2. With `--debug`, re-raise.

---

## 4. Readability for humans

### R1: Remove the repeated helpers (Medium)

**Status: done.** `PveReader.find_guest`, `tasks.run_task`, `tasks.wait_until`, `tasks.Timing`, `tasks.require_ct`; `ct_raw.DISK_KEY`, `plan_model.parse_change_path`, `ct_validation.ALIAS_REFERENCE`, `ct_model._api_bool` (documented as lenient).

| Pattern | Occurrences | Proposed helper |
| --- | --- | --- |
| `next((g for g in PveReader(api).guests() if g.vmid == vmid), None)` | 9 (`apply`, `bootstrap`, `cli`, `configure`, `destroy`, `plan`) | `PveReader.find_guest(vmid) -> Guest | None` |
| `if isinstance(result, str) and result.startswith("UPID:"): wait_for_task(...)` | 5 | `run_task(api, method, path, params, timing) -> None` in a new `proxmox/tasks.py` |
| `if guest.kind != "lxc": raise ApplyError(...)` | 7 | `require_ct(guest)` |
| "poll `status/current` until X or deadline" | 3 (`power._wait_until_running`, `destroy.stop_ct`, `configure.wait_until_online` in part) | `wait_until(predicate, timeout, interval, sleep, monotonic, describe)` |
| `Timing` kwargs (`poll_interval`, `sleep`, `monotonic`, `task_timeout`) threaded through every signature | ~10 functions | `@dataclass(frozen=True) class Timing` with defaults; one parameter |
| Disk key regex `rootfs|mp[0-9]+|unused[0-9]+` | `destroy.py:27`, `apply.py:334` | One constant in `ct_raw` (or the schema module, R2) |
| `_PATH` change-path regex | `ct_params.py:79`, `ct_checks.py:28` | One `parse_change_path(path) -> (name, label, key)` in `plan_model` |
| Alias-name regex | `ct_model.py:197`, `ct_checks.py:27`, `ct_validation.py:259` (three slightly different versions) | One definition; tests for the edge cases |
| Bool parsing | `config._parse_bool`, `ct_model._to_bool` (different strictness) | Keep both, but name the lenient one `_api_bool` and document why it differs |

`tasks.py` would hold `run_task`, `wait_for_task`, `wait_until` and `Timing`. That also removes
the odd dependency direction today: `power` and `destroy` import from `apply`, and `apply`
imports from `plan`.

### R2: Keep the option schema in one place (Medium–Large)

**Status: done.** `proxmox/schema.py` has every option once (HCL name, API name, kind, default, reset value, create-only, needs reboot, tool option). Derived from it: the allowed keys of `ct_validation`, the defaults and reset tables and `_REBOOT_OPTIONS` of `ct_model`, the API names and step parameters of `ct_params`; `config_from_api` reads options by their API name and kind (`ct_model._read_options`). `tests/test_schema.py` checks the schema and that the derived tables are it. Kept as code on purpose: the value rules (`ct_validation`), and the readers whose values need more than their kind (`description`, `dns`, `trunks`, the MAC address, `features`, which keeps flags the schema does not know).

Adding or changing a single CT option today touches up to six places, each with its own table:

| Module | Tables |
| --- | --- |
| `ct_validation.py` | `_TOP_LEVEL_KEYS`, `_*_KEYS`, `_*_FLAGS`, limits |
| `ct.py` | `_BLOCKS` (how includes merge) |
| `ct_model.py` | `SCALAR_KEYS`, `BLOCK_KEYS`, `_SCALAR_DEFAULTS`, `_BLOCK_DEFAULTS`, `_ITEM_DEFAULTS`, `_FIREWALL_DEFAULTS`, **and** the near-duplicate `_RESET_SCALARS`, `_RESET_BLOCKS`, `_RESET_VOLUME`, `_RESET_MOUNT_POINT`, `_RESET_NETWORK`, `_RESET_DEVICE`, `_RESET_FIREWALL`, plus `_REBOOT_OPTIONS` and the API mapping in `config_from_api` |
| `ct_params.py` | `_SCALAR_PARAMS`, `_CPU_PARAMS`, `_VOLUME_OPTIONS`, `_NETWORK_OPTIONS`, ... |
| `ct_checks.py` | which options get checks |
| `configs/ct.hcl` | user documentation |

The tables have already drifted:
- `_VOLUME_FLAGS` means different things in `ct_model.py:194` (includes `backup` and `keepattrs`)
  and in `ct_validation.py:144` (does not).
- `_FIREWALL_DEFAULTS` and `_RESET_FIREWALL` differ only by the `policy_*` keys.
- `features` defaults are written out twice.

**Proposal (step by step, each step behaviour-preserving):**
1. Merge each `_X_DEFAULTS` / `_RESET_X` pair into one table with an explicit
   "resettable" marker. This is the quick win.
2. Add `proxmox/schema.py` with one `Option` record: canonical name, API name, kind
   (bool/int/str/list/block), default, reset value (or "never reset"), create-only, needs reboot.
   Derive the existing tables from it at import time, so call sites do not change at first.
3. Later, let `ct_params`, `config_from_api` and the validation key lists read the schema
   directly.
4. Add a test that every key in `_TOP_LEVEL_KEYS` is known to the schema, and the reverse.
   This turns future drift into a failing test.

### R3: Split `cli.py` and stop passing `argparse.Namespace` around (Medium)

**Status: done.** The restructuring: `cli/` package (`main`, `parser`, `commands`, `prompts`), `workflow.py`, `ApplyOptions`, `Connection`, `Settings`. Explicit subcommands were decided out of scope and are not done.

`cli.py` (761 lines) mixes argument parsing, interactive prompts, orchestration
(`apply_and_report` → `apply_rounds` → `apply_again` → `run_bootstrap` → `configure_ct`) and
error formatting. The orchestration functions take `args: argparse.Namespace` several layers
deep, which hides which options they actually use.

**Proposal:**
- `proxmox/cli/` package: `main.py` (dispatch and errors), `parser.py` (all `build_*_parser`),
  `prompts.py` (`confirmer`, `confirm_destroy`, `ask_how_to_stop`, `start_stopped_ct`).
  Keep `proxmox.cli:main` as the entry point.
- `proxmox/workflow.py`: `apply_and_report` and friends, taking a frozen
  `ApplyOptions(force, yes, boot, bootstrap, configure, ping, color)` dataclass instead of `args`.
- Load settings once. `configure_ct` calls `SshConfig.from_env` and then `create_shell`, which
  calls it again; each one re-reads `.env`. A `Settings` object (PVE + SSH) built once in `main`
  removes that duplication and makes S1 easier to enforce.
- The manual pre-dispatch in `main()` (`cli.py:736-743`) exists because `ct` takes a positional
  file. Keep it (`AGENTS.md` already explains why). A cleaner but **breaking** option is
  `proxmox ct plan|apply|destroy|configure|start|...`. **Decided: keep the current CLI shape for
  now; explicit subcommands come later** and are out of scope for this plan.

### R4: Types (Low)

**Status: done.** `StrEnum`s for actions, operations, check statuses, methods, power actions, guest kind and status (`GuestStatus`; `Guest.status` stays text, as the API can report other states), the configure `Via`; `pve.Api`/`Resource` and `ssh.Shell` protocols; typed payload loading in `Plan.from_payload`. ty checks `src/` and `tests/`, the tests with a per-file baseline in `[[tool.ty.overrides]]`.

- Use `enum.StrEnum` for `ACTION_*`, `OP_*`, `CHECK_*`, `METHOD_*`, `VIA_*`, the power actions,
  `Guest.kind` and `Guest.status`. `StrEnum` values are `str`, so msgpack payloads and string
  comparisons keep working; no `PLAN_VERSION` bump is needed.
- `api: Any` appears about 20 times. Add a `Protocol` (`__call__(path) -> Resource` with
  `get`/`post`/`put`/`delete`) so `ty` can follow calls (T1).
- `Plan.from_payload` trusts types. After unpacking, check `isinstance` for the scalar fields;
  this ties in with S2.

### R5: Small readability fixes (Low)

**Status: done.** Docstrings, comment placement, the `l` rename, `VMID_ARG`, `ENTER_POLL_INTERVAL`, README typos and `\|` rendering, the project name in `pyproject.toml` and the CLI description, the `ssh.py` docstring.

- `ct_model.py:1-14`: the module docstring says "Only what the configuration sets is managed: an
  option that is not in the file is left alone". That has not been true since
  `complete_with_defaults` (`ct_model.py:724-773`), and the README says the opposite. Rewrite it.
- `ct_raw.py:24`: the comment "how Proxmox reads a raw line" sits above `DEVICES_KEY`, but it
  describes `_LINE` (line 34). Move it.
- `ct_raw.py:145`: the loop variable `l` is hard to tell from `1`; rename it to `line`.
  `ct_raw.py:133` calls `text.splitlines()` twice.
- `ct_model.py:324-326`: stray blank lines.
- `cli.py:402, 556`: repeated `bounded_int(100, 999999999)`. Name it `VMID_ARG` and reuse the
  `_MIN_VMID` and `_MAX_VMID` constants from validation.
- `bootstrap.py:139`: `sleep(DEFAULT_POLL_INTERVAL / 2)` is a magic expression; add a named
  `ENTER_POLL_INTERVAL`.
- Line length: 99 lines are over 100 characters. The limit is 120 (decided), enforced by ruff format (T1) and
  apply it in **one dedicated formatting commit**, separate from behaviour changes, per
  AGENTS.md "do not reformat unrelated files".
- README:
  - `\|` inside fenced code blocks renders literally as a backslash and a pipe (`--store - \| proxmox ct --apply -`).
  - "avalable" is a typo.
  - `$ proxmox ct destroy` is the only command with a `$` prompt.
  - The project name differs between README (`proxmox-pyinfra`), `pyproject.toml` (`proxmox`) and
    the CLI description ("configure my PVE node").
- `ssh.py:1-10`: the module docstring says "Only the raw `lxc.*` lines ... need this". SSH is now
  also used for devices, bootstrap and the ping check. Update it.

---

## 5. Notes for AI agents (`AGENTS.md`)

### A1: Keep `AGENTS.md` current as the plan lands (Medium) - mostly done

**Status: done.** AGENTS.md was rewritten to match the code: modules, data flow, invariants, enums and test patch points.

`AGENTS.md` has been rewritten since this plan was first written. It no longer calls
`pyproject.toml` a stub, and it now contains: the architecture data-flow diagram and module
table, the glossary, the invariants, the "adding or changing a CT option" checklist, the CLI
dispatch quirk, the test helpers and conftest guards, the coverage reality (100 % reached, 80 %
is the hard floor) and the rule that `AGENTS.md` must always be kept up to date.

What is left is to keep it true while this plan is implemented. Each item below changes a
statement in `AGENTS.md` and must update it in the same change (that is now a mandatory rule
there):

- **T1** (ruff, ty, line length 120): replace "no linter, formatter or type checker is configured"
  and the "many lines are longer than 100 characters" bullet, and add the commands
  (`uv run ruff check`, `uv run ruff format --check`, `uv run ty check`).
- **T2** (coverage gate): update the coverage rule if `fail_under` is raised.
- **S1** (mixed-source guard, permission warning): the `.env` sentence in "pyinfra / PVE
  specifics" (the file still wins).
- **S2, S5** (plan trust, HMAC signing and its key file, redaction): the plan-file invariant and the "`--json` prints the
  configuration as is" remark.
- **G1, G2** (Reporter, logging, stream policy): the "no `logging` usage" and output-convention
  bullets (progress on stderr, stdout only for the primary result).
- **R1** (`tasks.py`, `Timing`, `find_guest`), **R3** (cli split, `ApplyOptions`, `Settings`),
  **R2** (`schema.py`): the module table, the data-flow diagram, the "adding a CT option"
  checklist (shrink it once `schema.py` exists) and the "wait loops take `sleep`/`monotonic`"
  invariant.
- **R4** (`StrEnum`, an API `Protocol`): the "plain string constants, not enums" and
  "`api: Any`" statements in "Python conventions".

`CLAUDE.md` stays the one-line `@AGENTS.md` include.

---

## 6. Performance

Performance is **not a real problem** today: a plan is a few dozen GETs, and CLI start-up is
about 0.2 s. Re-parsing HCL for the digest costs about 1 ms after the first parse (the Lark
parser is cached). The items below are cheap, and most of their value is in correctness and
user experience.

### P1: Look up one CT, not the whole cluster (Low)

**Status: done.** `find_guest` for single lookups; `configure` polls the CT's `status/current`; `find_ct` makes one lookup. `stop_ct` still reads the cluster list once on purpose (its cross-check).

`PveReader.guests()` (`GET cluster/resources?type=vm`, every VM and CT in the cluster) is called
for every single-CT lookup, including inside polling loops (`destroy.stop_ct` second loop,
`configure._poll` every 2 s). On a large cluster that is a big response every 2 s.

- `find_guest(vmid)` (R1) can still use `cluster/resources`, but call it once.
- Polling loops should use `nodes/<node>/lxc/<vmid>/status/current`, which several already do.
  Only fall back to the cluster list where the cross-check is the point (`stop_ct` before
  destroy).

### P2: Streaming (Low, mostly user experience)

**Status: done.** Bootstrap output streams as it arrives; `put_file` streams the source without a local copy.

- `bootstrap` output appears only after each script ends (README says so). With L2's
  channel-based `run`, stream lines to `reporter.output()` as they arrive. A 10-minute
  `dnf upgrade` then no longer looks frozen.
- `PveLxcConnector.put_file` (`pyinfra_connector.py:128-130`) reads the whole source into
  memory, then writes it to a local temp file. `SSHConnector.put_file` already accepts a
  filename or IO object; pass `filename_or_io` straight through and drop the local temp file.
  This cuts memory use and disk I/O for large files.

### P3: Small wins (Low)

**Status: done.** Adaptive task polling (0.25 s, doubling, capped at 2 s); the config is read and parsed once for both the config and its digest (`ct.load_ct_config_with_digest`); paramiko, proxmoxer, requests and msgpack are PEP 810 `lazy import`s, so `--json` and `--help` never load them (importing `proxmox.cli` went from about 150 ms to about 65 ms; `tests/test_cli.py` checks it).

- `wait_for_task` polls at a fixed 2 s. Most PVE tasks (start, small resize) finish in under
  a second. Poll at 0.25 s, then 0.5 s, 1 s, and cap at 2 s. That saves about 1.5 s per task
  step with no extra load to speak of.
- Lazy imports: `proxmox ct x.hcl --json` and `--help` import paramiko and requests (about
  50 ms of the 140 ms). Import `ssh` / `create_client` inside the handlers that need them, or
  use module-level `__getattr__`. Only worth it if start-up time ever matters, for example in
  shell completion.
- Parse once (`ct.py:339-372`): `load_ct_config` and `config_digest` each read and parse every
  file. The speed difference is negligible. The real gain is **consistency**: hash the exact
  bytes that were parsed, so a file edited between the two reads cannot produce a plan whose
  digest does not match its content. Return `(config, digest)` from one function.

---

## 7. Tooling and CI

### T1: Lint, format and type-check (Medium)

**Status: done.** ruff for lint and format (line length 120; `T20` outside `cli/`), ty pinned to 1.2.0 and checking `src/` and `tests/`, `[tool.ruff]` and `[tool.ty]` in `pyproject.toml`, the CI `lint` job. The formatting-only commit was superseded: the reformat landed together with the rest in commit `3897b3c`. The rule set has more ignores than planned (listed with reasons in `pyproject.toml`).

- `uv add --dev ruff ty` (decided: ruff for lint and format, `ty` for type checking; no mypy or
  pyright). Configure everything in `pyproject.toml` (`[tool.ruff]`, `[tool.ruff.lint]`,
  `[tool.ruff.format]`, `[tool.ty]`), nothing in separate config files.
  - `line-length = 120` for both lint and format.
  - ruff rule sets: `E,F,W,I,B,UP,SIM,RUF,PL` (minus noisy ones), `S` (bandit) for the
    security rules, `T20` to flag new stray `print` calls outside `cli`.
  - `ty` is young: pin its version in `uv.lock`, and start with a baseline of ignored rules that
    shrinks per module.
- Add a CI job `lint` that runs `ruff check`, `ruff format --check` and `ty check`.
- Land it in this order:
  1. the configuration plus a baseline that ignores existing violations;
  2. a formatting-only commit;
  3. fixes per module.

### T2: Coverage settings and CI artefacts (Low)

**Status: done.** `data_file` is `.coverage`, outside the published HTML; `fail_under` is 98; AGENTS.md states the 80% floor and the 98 gate.

- `pyproject.toml` sets `data_file = "coverage/coverage.out"` inside the HTML directory, which
  CI publishes to GitLab Pages (`.gitlab-ci.yml` `pages` job). The SQLite data file, with
  absolute runner paths, ends up on the public site. Move it to `.coverage` (git-ignored) and
  publish only the HTML.
- Raise `fail_under` from 80 to something close to reality (for example 98) so a drop is noticed.
  `AGENTS.md` keeps 80 % as the hard floor and asks agents to stay at 100 %; update both if the gate changes.
- The CI `test` job `rules:changes` leaves out `README.md` and `AGENTS.md`. That is fine, but if
  doc tests are ever added (for example, checking that README commands parse), include them.

---

## Suggested order of work

Each phase leaves the suite green at 100 % coverage and can be reviewed and committed on its own.

1. **Phase 1, quick security and correctness fixes (1–2 days):** S1 (guard and warning only), S4, S5 (items 1–2), S6,
   L1, L3, L5, G2 (Ctrl-C and `--debug` gating), R5, A1.
2. **Phase 2, SSH execution rework (1–2 days):** a channel-based `NodeShell.run` with stdin,
   timeout and streaming, then S3, L2 and P2 (bootstrap streaming). Then L4.
3. **Phase 3, plan trust (1–2 days):** S2 (show bootstrap scripts first, then validation, then
   HMAC signing with an auto-generated key, `PLAN_VERSION` 2), S5 item 3 (`password_env` / `password_file`).
4. **Phase 4, structure (2–4 days):** R1 (`tasks.py`, `find_guest`, `Timing`), R3 (cli split,
   `ApplyOptions`, `Settings`), G1 (Reporter, logging, stream policy), L6 rewrites, R4 enums.
5. **Phase 5, schema consolidation (3–5 days, optional):** R2 steps 1–4.
6. **Alongside:** T1 and T2 can land at any time; land T1's formatting commit before Phase 4 to
   keep diffs readable.

## Decisions taken

All earlier open questions are answered:

1. **S1 precedence:** the `.env` file keeps winning over the environment; no `--env-file` yet.
   Only the mixed-source guard and the permission warning are added.
2. **S2 signing:** HMAC-signed plans are wanted, provided users never enter a password or secret
   (the key is generated and stored automatically).
3. **G1 stream policy:** progress, prompts, warnings and script output move to stderr; stdout only
   carries the primary result.
4. **R3 CLI shape:** unchanged for now; explicit subcommands are a later, separate change.
5. **T1 tooling:** `ruff` and `ty` (no mypy, no pyright), line length 120, all configured in
   `pyproject.toml`.

No open questions remain.

---

## Implementation status

Every item is done. The work was done in two passes, not in the phases of "Suggested order of
work"; the first pass was committed as `3897b3c`.

**Choices within the plan:**
- S8: of the two ways for `clean_env`, the deny-list (widened) was chosen; the allow-list is not
  wanted, because a deploy would no longer see its own variables.
- R3: explicit `proxmox ct <subcommand>` syntax stays out of scope, as decided.
- T1: the separate formatting commit was superseded by `3897b3c`; the ruff rule set ignores more
  rules than planned (documented in `pyproject.toml`).

**Kept as code, not in the schema (R2):** the value rules of `ct_validation`, and the API readers
that need more than an option's kind (`description`, `dns`, `trunks`, the MAC address, and
`features`, which keeps flags the schema does not know).
