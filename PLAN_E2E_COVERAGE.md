# PLAN: roughly 100 % coverage with `pytest --end-to-end-only`

Today the e2e-only run is gated at **80 %** (`END_TO_END_COVERAGE` in `tests/e2e_plugin.py`; it reached 80.55 % @ git commit 55eb076e5c69bc9dffbd58d8d1c16245a908fca4, and the VM modules have only a handful of e2e tests since). The unit suite is at 100 %. Goal: the e2e-only run reaches roughly 100 % too, so that the real node proves every line the fakes prove. "Roughly" is defined in section 5.

Rules that stay: developers run the e2e tests, never an agent unless the user asks (AGENTS.md); an e2e test is a
real command against the lab (`cli.main`), or an offline command that needs no lab; no real sleeps outside the lab waits.

Never run with `--software` yourself. As soon as KVM-accelerated coverage runs reach roughly (100 % - skipped tests), ask the developer to do so themselves.

## 1. Step 0: measure, do not guess

Nothing below has numbers yet. First produce the baseline (AI agent, the whole e2e suite, with KVM):

```
uv run pytest --end-to-end-only --cov-report=json:coverage-e2e.json --cov-report=html:coverage-e2e
uv run python - <<'PY'   # per module: lines and branches missing, worst first
import json
data = json.load(open("coverage-e2e.json"))["files"]
rows = sorted(((f["summary"]["missing_lines"] + f["summary"]["missing_branches"], n, f["summary"]["percent_covered"])
               for n, f in data.items()), reverse=True)
for missing, name, percent in rows[:40]:
    print(f"{missing:5d}  {percent:5.1f}%  {name}")
PY
```

Paste the table into section 6 (one row per module, then keep it current). Every item below is then a row to tick,
not an estimate.

Add `coverage-e2e*` to `.gitignore` if it is not covered by the existing `coverage/` rule.

## 2. Sort every uncovered line into one of four buckets

| Bucket | Meaning | What we do |
| --- | --- | --- |
| A. Offline | pure code (validation, rendering, parser, manual page, scaffold, selection, scalars, `report`) | e2e tests that need no lab (`tests/e2e/test_*_rules.py` style), driven from the tables the unit tests already have |
| B. Lab, happy path | a real command on a real VM/CT that is not run yet | new lab tests (section 3) |
| C. Lab, needs setup | needs something the lab lacks (internet, a directory storage with images, SSH inside a guest, a booted VM) | extend the lab setup (section 4), else bucket D |
| D. Failure injection | a branch only a broken node reaches (task fails, 403, timeout, Ctrl-C, wrong host key, drifted node) | a fault layer (section 4.3), or accepted gap (section 5) |

Most of the 20 % gap is expected in A and B. D is the long tail and decides what "roughly" means.

## 3. Work items by area (bucket A and B)

Order is by expected missing lines, so the biggest wins come first; re-sort after step 0.

1. **VM engine against the lab** (`vm_params`, `vm_checks`, `vm_model`, `vm_planning`, `vm_hcl`, `vm_validation`, `vm_schema`).
   `tests/e2e/test_lab_vms.py` has create / change / detach / shrink / bridge / list / show / import / snapshot. Missing:
   - a VM with **every option** of `tests/vm/snippet.hcl` created, shown, and re-planned to no change (the e2e twin of the
     round-trip unit test; also proves `boot_order`, `hotplug`, `agent`, `cpu`, `startup`, `memory.shares`, tags, `vga`, `tablet`);
   - `import_from` create (needs `PROXMOX_E2E_VM_IMAGE`, section 4.1) and the resize step after it;
   - `efi_disk` and `tpm` create (storage with `images`), then the immutability checks (`efi_disk.type` change fails);
   - disk `volume` of an existing disk, disk option changes (`discard`, `iothread`, `cache`) on a stopped VM, NIC changes (model, tag,
     rate, MTU, `link_down`, `firewall`), removing a NIC;
   - VM firewall: options, rules, aliases, ip sets (the CT's `test_lab_hcl_parts` layers, again for `qemu`);
   - `vm apply --boot`, `vm start|shutdown|stop|restart` (blank disk, never reaches an OS; with `--software` only start/stop);
   - `--replan`, a stored diff file applied after the node drifted (CT has these; the `Plan.kind` paths for `qemu`);
   - `vm destroy` by file, by `--id`, with and without `--prune`, with an unused disk.
2. **Offline validation tables.** `ct_validation`, `vm_validation`, `validation_common`, `firewall`, `ct` / `vm` (includes), `scalars`,
   `selection`. Add `tests/e2e/test_validate_vm_rules.py` and extend `test_validate_rules.py` so that every `Option` of both schemas
   gets one valid and one invalid value through `proxmox ct|vm validate` (the pattern `test_validate_rules.py` already uses with
   `schema.TOP_LEVEL`). Include `--json`, `--show-sensitive`, includes with loops, unknown options at every level.
3. **CLI surface** (`cli/parser.py`, `cli/main.py`, `cli/prompts.py`, `cli/commands.py`). Offline: every `--help`, `-h NAME` rewriting,
   option order, `-fy` clusters, exit codes 1 / 2 / 130 (the last through `ApplyInterrupted` is bucket D), `proxmox version`,
   `proxmox doc|man [install]` into a temp `MANPATH`. With the lab: every prompt (answer yes/no through a fake stdin, the lab is real),
   `confirm_destroy`, `ask_how_to_stop`, `confirm_start`, `confirm_rollback`.
4. **Plan, apply, workflow** (`plan`, `plan_render`, `plan_model`, `planfile`, `apply`, `workflow`, `selection`, `destroy`, `power`,
   `snapshot`, `tasks`). Mostly covered by CT tests; add the VM twins of: second round of `apply_rounds` (a value the node
   normalises differently), `--hcl` is CT only so skip, `diff --live`, `plan -o -` through a pipe, a tampered / foreign-key diff
   file with `--trust-plan`, snapshots nested and failed (`report_kept`) for a VM.
5. **CT leftovers** (`ct_params`, `ct_model`, `ct_checks`, `ct_raw`, `ct_hcl`, `bootstrap`): raw `lxc.*` options and `devN` over SSH
   (needs `lab_ssh_env`), mount points of every kind, `dns`, `features`, `startup`, `unprivileged = false`, `idmap` (`bootstrap`
   private users), `ct_hcl` for all of those through `ct show` (`-u`, `-d`).
6. **SSH layer** (`ssh`, `ssh_session`, `remote`, `selfcheck`): the lab already has an SSH login (`lab_ssh_env`). Add: command with stdin,
   timeout, streamed output, a failing command, unknown host key (an empty `known_hosts`: that one is real, not injected),
   a key the node rejects (agent without the key). `proxmox check` against the lab (`check --prepare-e2e` is already run by
   `test_before_lab.py`).
7. **`configure`, `pyinfra_connector`, `remote.run_in_ct`** (about 1000 lines, almost all bucket C): see 4.2.

## 4. Things the lab needs (bucket C and D)

### 4.1 Lab setup

The facts (from the lab's `storage.cfg`):

- `local`: directory `/var/lib/vz`, content `backup,vztmpl,import,iso,images,rootdir` (both added by the developer with
  `pvesm set local --content`, so VM disks and CT volumes can sit here). It is a `dir` storage: raw VM disks and CT
  volumes on it cannot be snapshotted, which is the no-snapshot case of both the VM and the CT tests.
- `local-lvm`: LVM-thin, content `rootdir,images`. Snapshots work here, so it is the storage for the snapshotted tests.
- The cloud images are in the import directory now (moved from `/var/lib/vz/cloud-images/`), so they are listed as
  `local:import/<file>` volumes. Nothing to copy.
- Single node only, by decision: the multi-node branches are not tested (section 5), and no second node is set up.
- Internet: the lab VM runs a DHCP server with a working WAN, to be configured by the developer. Internet-dependent tests
  skip unless `PROXMOX_E2E_INTERNET=1` is set; the developer sets it once the lab has a route.

Image choice (volume IDs as the lab lists them):

| Test need | Image | Why |
| --- | --- | --- |
| `import_from`, disk resize after import, `vm plan/apply` without a boot | `local:import/alpine-3.25.0-x86_64-tiny-r0.qcow2` (`PROXMOX_E2E_VM_IMAGE`) | small; a blank-disk VM is enough for planning; no boot needed |
| power commands that really boot, guest agent, later `vm exec` | a cloud-init image: `local:import/debian-13-generic-amd64.qcow2` (`PROXMOX_E2E_VM_CLOUD_IMAGE`; `Rocky-10` or `AlmaLinux-10` are bigger) | cloud-init and the agent need a full cloud image |

The `tiny` Alpine image is not a cloud-init image, so it is only used where no guest code runs. Booting a cloud image costs
minutes without KVM: such a test is gated with `software` and skipped there, like the CT boot tests.

- **Variables**: `PROXMOX_E2E_VM_IMAGE=local:import/alpine-3.25.0-x86_64-tiny-r0.qcow2` and
  `PROXMOX_E2E_VM_CLOUD_IMAGE=local:import/debian-13-generic-amd64.qcow2`. Both are set in the developer's `.env`, which the
  e2e tests read like the other `PROXMOX_E2E_*` settings.
- **No-snapshot storage, VMs (done on the lab)**: the developer ran `pvesm set local --content backup,vztmpl,import,iso,images`.
  `local` is a `dir` storage with `images`, so `file_storage` (in `test_lab_vms.py`) takes its first branch and the
  no-snapshot test (`test_a_vm_on_a_storage_without_snapshots_is_changed_without_them`, VM 9123) runs instead of skipping.
  Expected in its output: the warning "continues without snapshots, as if --snapshots off was given" naming `scsi0` on
  `local` ("a dir storage can snapshot only qcow2 disks"), no `--> snapshot:` line, and the memory change applied.
  The developer runs it; an agent does not (AGENTS.md).
  - Follow-up in `test_lab_vms.py`: the fixture's second half (enable `images` on `local` through the API, put the content back)
    is dead on this lab and needs `Datastore.Allocate`. Delete it so that the test never changes the lab; keep the skip for a
    lab without any directory storage that holds images.
  - The CT counterpart, now possible (`local` has `rootdir`): one new test in `tests/e2e/test_lab_snapshots.py` (or a file of its
    own with a unique name), CT 9116. It creates the CT on `local` with `PROXMOX_E2E_TEMPLATE` (create is not guarded, so no
    snapshot is involved), then changes `memory` with the default `--snapshots atomic`. Expected: the warning "continues
    without snapshots, as if --snapshots off was given" naming `rootfs` on `local` ("a dir storage can snapshot no volumes of a
    CT"), no `--> snapshot:` line, and the memory change applied. It is not booted, so it runs with and without KVM.
    Until it exists, the CT path is covered by unit tests only (`test_snapshot.py`, `ct_on("lvm")`, `ct_on("dir")`).
  - Mirror test for the snapshotted side: the same CT change on `local-lvm` still shows `--> snapshot:` (the VM test
    `test_a_vm_on_a_storage_with_snapshots_is_still_snapshotted` does this for VMs).
  - The lab's `local-lvm` stays the snapshotted storage: `test_a_vm_on_a_storage_with_snapshots_is_still_snapshotted` checks
    that the default still snapshots, so both sides of the decision are real on the lab.
- **Internet**: `PROXMOX_E2E_INTERNET=1` (set by the developer). With it, bootstrap's `internet { }` check against a real host
  must succeed; without it the reachable case skips. The unreachable case needs no internet: a non-routable address
  (TEST-NET `192.0.2.1`) with a short `timeout` always fails, so it always runs. The test sets the timeout itself, so no
  waiting beyond the lab's own wait loops.
- **Single node**: nothing to set up. The multi-node branches stay out of scope (section 5).
- **CT with an SSH server and pyinfra-compatible Python** (for `ct configure`, `ct exec --via ssh`, `find_ssh_address`).
  Suggested steps for the developer, once:
  1. Take the Alpine minirootfs of the release the lab uses (`alpine-minirootfs-<version>-x86_64.tar.gz`), unpack it, and in a
     chroot run `apk add --no-cache openssh python3`. Busybox `ping` is already in the rootfs. Enable `sshd` at boot
     (`rc-update add sshd default`) and generate its host keys on first boot (`ssh-keygen -A` in a `local.d` script).
  2. Repack it as `alpine-<version>-ssh.tar.xz` in `/var/lib/vz/template/cache/` (the `local` storage already has `vztmpl`).
  3. Set `PROXMOX_E2E_SSH_TEMPLATE=local:vztmpl/alpine-<version>-ssh.tar.xz`. The test puts the lab's public key
     (`PROXMOX_E2E_SSH_PUBKEY`) into the CT with the CT option `ssh_public_keys`, so no key is baked into the template.
  4. Gate the booting tests with `software` (skip there). Tests that only create and plan a stopped container run either way.

### 4.2 Coverage of code that runs in another process
`pyinfra_connector.py` runs inside pyinfra's subprocess and the `inventories/host.py` probe runs in `python -I`; `configure` starts
them. They count only if the subprocesses write coverage data: set `COVERAGE_PROCESS_START` to the project's coverage config and
add the `coverage` subprocess hook (`[tool.coverage.run] parallel = true`, `patch = ["subprocess"]` on coverage >= 7.10), then
`coverage combine` after the run. Do this first if step 0 shows `configure.py` / `pyinfra_connector.py` far down; it also
proves the connector for real.

### 4.3 Fault injection for bucket D
The branches that handle a failing node (`ApplyError` from a failed task, 403 on firewall or storage, a 500 "does not exist" race,
`wait_until` timeouts, `ShellError`, Ctrl-C) cannot be provoked by a healthy lab. One thin, honest layer, not fakes: a **local
HTTPS/HTTP reverse proxy** (stdlib `http.server` + `http.client`, in `tests/e2e_proxy.py`) in front of the lab's API that a test
configures per path (`fail("POST", r".*/status/start", 500)`, `delay`, `forbid(r".*/firewall")`, `drop_task_result`). The tool talks
to the proxy through `PROXMOX_HOST`, so the real code and the real node answer everything else. This turns most of D into B. For the
SSH side use `ssh_session` against a closed port and a `known_hosts` mismatch; both are real failures, no proxy needed.

## 5. What "roughly 100 %" means, and the ladder

Allowed gaps (each listed in this file with its reason, nothing else is allowed to stay uncovered):
- `lab.py`, `selfcheck.py` lab parts that start QEMU: run by the session itself, the shutdown-failure and kill-message branches are not;
- Ctrl-C handlers (`ApplyInterrupted`, exit 130): a test would have to send a signal to its own process; do it only if cheap;
- multi-node code (`_choose_node` with several nodes, the node-mismatch errors of `find_ct` and `find_target`): the codebase is
  single-node by decision, so these are accepted gaps (deleting that code is a separate change);
- defensive branches `# pragma: no cover` already marks.
Everything else must be reached. Raise the gate as the work lands, never lower it:

| Step | Gate (`END_TO_END_COVERAGE`) | Done when |
| --- | --- | --- |
| baseline | 80 | step 0 table is in section 6 |
| 1 | 85 | items 1-3 of section 3 |
| 2 | 90 | items 4-6, 4.2 |
| 3 | 95 | 4.1 setup items and item 7 (SSH container, internet, cloud image, no-snapshot VM and CT tests run) |
| 4 | 98 | 4.3 fault layer; whole-suite gate and e2e-only gate are then the same number |

When the e2e-only gate reaches 98, `fail_under` has one meaning for both runs and the special case in `e2e_plugin.py` can go.

## 6. Baseline table (fill in after step 0)

| Module | Lines | Missing (lines + branches) | % | Bucket | Item |
| --- | --- | --- | --- | --- | --- |
| | | | | | |

## 7. Housekeeping per item (every MR)
Each new e2e test: unique file name across `tests/`, its own VM/CT IDs (VMs 9120.., CTs 9100.. and 90001..; keep a list in
`AGENTS.md`), cleans up after itself, skips (never fails) when the lab lacks its setup, and `AGENTS.md`'s e2e paragraph names it.
After each batch re-run step 0 and update section 6 and the gate in `tests/e2e_plugin.py` together.
