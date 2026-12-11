# PLAN: `proxmox vm`, virtual machines (QEMU)

Working document. Nothing here exists yet unless it says "today". The code is the truth for what exists.

Goal: `proxmox vm …` does for QEMU VMs what `proxmox ct …` does for CTs, with the same workflow
(validate → plan → signed diff file → apply → bootstrap → configure), the same invariants (planning only
reads, the file is the whole truth, plan files are untrusted, secrets never shown, no real sleeps in tests)
and the same CLI shape. Where a VM differs from a CT, this plan says how and why.

---

## 1. The hard part first: reaching the inside of a VM

A CT is a process tree on the node, so `pct exec` / `pct enter` / `pct push` and `systemd-nspawn` on its
rootfs always work, and `GET lxc/<vmid>/interfaces` always knows its addresses. A VM is a black box. All
we have is:

| Channel | What it gives | Needs in the guest | Interactive | Exit status | Notes |
| --- | --- | --- | --- | --- | --- |
| **QEMU guest agent** (QGA), API `agent/*` or `qm guest …` on the node | exec, addresses, OS info, host name, file read/write, fs-freeze, shutdown | `qemu-guest-agent` running, and `agent: 1` (virtio-serial) in the VM config | no (no PTY) | yes | the best channel we have; everything automated builds on it |
| **SSH into the VM** | everything, a PTY | sshd + the user's key + a reachable address | yes | yes | what pyinfra wants; we cannot assume it |
| **Serial console** (`serial0: socket`, `qm terminal`) | a login prompt on ttyS0 | getty on ttyS0 (cloud images: usually) | yes | **no** | for people, never for automation (see 1.3) |
| **cloud-init** (`ide2: <storage>:cloudinit`, `ci*` options) | user, keys, password, static IPs, DNS, vendor/user data at first boot | cloud-init (all common cloud images) | n/a | n/a | one-way, no output; the way to get the agent and/or sshd + key in |
| **Offline disk edit** (`virt-customize`, `qemu-nbd` + mount) | the `chroot` equivalent | nothing | n/a | yes | needs libguestfs on the node, depends on the filesystem; not in the first version (see 1.4) |

### 1.1 Equivalent of `pct exec`: the guest agent

**Decision: the guest agent is the VM's `pct exec`.** Two ways to reach it, and both are used:

1. **`qm guest exec` over the node SSH login** (as `pct exec` is today), for scripts and pyinfra:
   ```
   qm guest exec <vmid> --pass-stdin 1 --timeout <s> -- /bin/sh -c 'script=$(cat); eval "$script"'
   ```
   - Data goes on **stdin** (`--pass-stdin`, forwarded as QGA `input-data`), never in argv. That fits
     the invariant, and `ssh.STDIN_SCRIPT` works unchanged. `--pass-stdin` takes **at most 1 MiB**:
     `bootstrap`/`vm_validation` must refuse a rendered script above that, with a message that says so.
   - The output is JSON on stdout: `{"exitcode": N, "exited": 1, "out-data": "...", "err-data": "...",
     "out-truncated": ...}`. Parse it in `guest_agent.py` and raise a `ShellError` on bad JSON.
   - Root on the node, so the API token needs no extra guest-agent privilege. This is the same login
     `pct` uses today (`PROXMOX_SSH_PUBKEY`).
   - **Timeout:** `--timeout` (default 30 s) only bounds the *wait*. When it runs out, `qm` returns
     `{"pid": N}` and **the process keeps running in the guest**, and QGA has no "kill". So:
     - wrap the script as `timeout <s> sh -c …` inside the guest (coreutils/busybox `timeout`; Linux
       guests only, see 6.4), and
     - pass `qm … --timeout <s + margin>` and the SSH command timeout `s + 2·margin`, so the guest kills
       the script before we stop waiting. A `{"pid": …}` answer is then a `ShellError` saying that the
       script may still be running in the VM.
   - **No streaming:** QGA gives the output only when the process has exited. A 20-minute bootstrap
     script prints nothing until it ends. First version: show the output at the end, and print a
     heartbeat line ("still running, 60 s …") through `progress`. Later: run it with `--timeout 0`
     (returns a pid), redirect to a log file in the guest, and poll `tail -c +OFFSET` with a second exec
     plus `qm guest exec-status <pid>`, all through `tasks.Timing`.
   - QGA caps the captured output (`out-truncated`). Report truncation; never treat it as success
     silently.
2. **The API** (`GET nodes/<n>/qemu/<id>/agent/<cmd>`), for everything that only **reads**, so
   `PveReader` stays GET-only: `agent/info` (doubles as the agent ping: it fails with "QEMU guest agent
   is not running" until the agent is up), `agent/network-get-interfaces`, `agent/get-osinfo`,
   `agent/get-host-name`. Privileges: **PVE 9** dropped `VM.Monitor`. Read-only agent commands need
   `VM.GuestAgent.Audit`, exec needs `VM.GuestAgent.Unrestricted`. **PVE 8** used `VM.Monitor`.
   `proxmox check` should tell which one the token lacks (`GET access/permissions`), and failures must
   say "needs VM.GuestAgent.Audit (PVE 9) or VM.Monitor (PVE 8)". `POST agent/ping` exists too, but it
   is a POST, so not in `PveReader`.

Why not use `POST agent/exec` + `GET agent/exec-status` for scripts too? It would work without the node
SSH login, but it needs `VM.GuestAgent.Unrestricted` on the token (arbitrary root code in the guest through
an API token is a bigger grant than most users want), and the pyinfra connector cannot use it (no
proxmoxer/requests in the connector). Keep it as a later option (`--via api`) if someone has no node SSH.

**Agent enabled ≠ agent running.** `agent: 1` in the config only adds the virtio-serial port. Whether
something answers there is only known at runtime (`agent/info`). The plan can check the first and must say
`unchecked` for the second.

### 1.2 Is the VM running, and does it have non-local addresses?

Same shape as `configure._poll` / `wait_until_online`, with a VM-specific `_poll_vm`:

1. **Running:** `GET nodes/<n>/qemu/<id>/status/current`. Running means `status == "running"` **and**
   `qmpstatus == "running"`. `paused`, `prelaunch`, `suspended`, `inmigrate` and `postmigrate` are
   reasons to keep waiting (or, for `paused`/`suspended`, an error naming the state). The answer also has
   `agent` (enabled in the config) and `lock`. Use `PveReader.with_current_status` (the cluster list lags,
   as for CTs) through a kind-aware `guest_current`.
2. **Booted far enough:** `GET agent/info` succeeds. Until then the reason is "the guest agent does not
   answer yet". That is not an error while waiting: the OS boots, then the agent starts.
3. **Addresses:** `GET agent/network-get-interfaces` returns
   `[{"name": "ens18", "hardware-address": "bc:24:11:…", "ip-addresses": [{"ip-address": "10.0.0.5",
   "ip-address-type": "ipv4", "prefix": 24}, …]}, …]`. **`configure._raw_addresses` already reads this
   format today** (`ip-addresses`), so `_addresses`, `has_global_address`, `is_internal` (RFC 1918/ULA
   first) and `find_ssh_address` work unchanged. VM-specific parts:
   - **Match interfaces by MAC, not by name.** The guest calls it `ens18`/`eth0`/`enp6s18`. Keep only
     interfaces whose `hardware-address` equals a `netN` `macaddr` of the VM config, in `netN` order. That
     drops `docker0`, `virbr0`, `tailscale0`, bridges in the guest and similar, which a CT never had.
     The `--address` override stays. Name the interface `net0 (ens18)` in messages.
   - The guest reports `lo` too. `_LOOPBACK_NAMES` and the loopback filter handle it.
4. **Without a guest agent** (not installed, not enabled, Windows without drivers), in this order:
   1. `--address` (explicit; as today).
   2. **Static cloud-init addresses** from the config (`ipconfigN: ip=10.0.0.5/24,gw=…`): known without
      asking the guest, but not proof of liveness. The SSH probe (`ssh_responds`, which reads the
      `SSH-` banner) is the liveness check.
   3. **SDN IPAM/DHCP** (PVE ≥ 8.1, only for VMs on an SDN zone with DHCP): `GET cluster/sdn/ipams/<ipam>/status`
      maps MAC → IP. Cheap to add, read-only. Later.
   4. **The node's neighbour table** over SSH: `ip -j neigh show` (and `ip -j -6 neigh`), filtered by the
      VM's MACs. Best effort only: an entry exists only after traffic, and it can be stale. Show it as a
      hint ("the node has seen 10.0.0.5 for net0's MAC"), and only use it with the SSH probe.
   5. Nothing: `vm exec`/`vm configure` fail with an actionable error. It should name the three fixes
      (install/enable the guest agent, give a static `cloud_init` address, or pass `--address`).
   DHCP with a DHCP server we cannot ask, and no agent: we cannot know the address. Say so in the README.

### 1.3 Serial console: interactive only

`vm console` without SSH uses `ssh -t <node> qm terminal <vmid> --iface serial0` (via `remote.build_ssh_argv`,
like `pct enter`; leave with Ctrl+O). Needs `serial0: socket` in the VM (the HCL option `serial "serial0"
{ type = "socket" }`, and `vga = "serial0"` for cloud images that log to ttyS0) and a getty on ttyS0.

Not for automation: there is no exit status, you must log in (a password on the console, against the
"no secrets in argv/output" rule), kernel messages mix with the output, and the echo, line endings and
prompt differ per distro. Expect-style scraping would be fragile and untestable. **Decision: serial is a
console for people, never a transport for `exec -- CMD`, bootstrap or pyinfra.**

### 1.4 "We can't be sure sshd runs with the user's key": the strategy

The tool must not *assume* SSH. It should give the user declarative ways to *make* it true, and pick the
best channel at runtime:

1. **cloud-init `ssh_public_keys` + `user`** (`sshkeys`, `ciuser`): the Proxmox-native way, works with every
   cloud image (Debian genericcloud, Ubuntu cloud, Alma/Rocky GenericCloud, Fedora Cloud, Alpine
   `nocloud`). The plan can't verify the image runs cloud-init: when `cloud_init` is set and the boot disk
   is not from `import_from`/`clone`, note that the image must have cloud-init.
   - Gotcha: the API wants `sshkeys` **URL-encoded** (percent-encoding, `%20` for space, no `+`). Decode
     in `config_from_api`, encode in `vm_params`; test the round trip with a key that has a comment.
   - Do **not** quietly inject `PROXMOX_SSH_PUBKEY` (the *node* login key) into VMs. It must be explicit
     in the file (`ssh_public_keys = [file("~/.ssh/id_ed25519.pub")]`-like). `vm init` may write the
     user's public key into the scaffold as a visible line.
2. **Getting the guest agent in when the image lacks it** (Debian genericcloud and Ubuntu cloud images do
   *not* ship `qemu-guest-agent`): a cloud-init **vendor snippet**. `cloud_init { vendor_data = <<-EOT
   #cloud-config\npackages: [qemu-guest-agent]\nruncmd: [[systemctl, enable, --now, qemu-guest-agent]]
   EOT }`. Proxmox only takes it as a file on a `snippets` storage (`cicustom: vendor=local:snippets/…`),
   so the tool writes it over SSH as a new `Method.SSH`-style step: a fixed name per VM
   `proxmox-cli-<vmid>-vendor.yaml`, the content on stdin, temp file + `mv`, a content digest. The step
   validation must allow only that path pattern, on a storage named in the config with `snippets` content
   (check in `vm_checks`). Offer `cloud_init { install_agent = true }` as a shorthand that generates
   exactly this snippet. **Recommended default for `vm init`.**
3. **Bootstrap `boot` scripts through the agent** (1.1) can then install sshd, add keys, etc. Same as a
   CT's `boot` scripts.
4. **`--via auto`** for `vm exec`/`vm configure`: SSH if an SSH server answers on a VM address, else the
   agent (`--via agent`), else an error that says which of 1-3 is missing. `--via serial` is accepted only
   by `vm console` / `vm exec` without a command.
5. **Not in the first version: offline customisation** (the `chroot` equivalent). `virt-customize -a
   <disk>` needs `libguestfs-tools` on the node (not installed by default; it boots its own appliance), and
   with LVM-thin, ZFS or Ceph disks it needs the volume path (`pvesm path`). Without libguestfs it means
   `qemu-nbd` + mounting a guest filesystem as root on the node, which is risky (LVM name clashes with the
   node's own VGs, encrypted or unknown filesystems). If it comes later: `bootstrap { offline = [...] }`,
   only for a stopped VM, only with `virt-customize` present (checked in `proxmox check`). The first
   version's `bootstrap` VM schema has **no `chroot`** key: an error that points to `cloud_init`.

---

## 2. HCL format: `configs/vm.hcl`

A new reference file, written in the same style as `configs/ct.hcl` (every option, a disabled example,
tested by `tests/test_vm_reference.py`). Shared blocks keep the CT's names and rules: `tags`,
`description`, `startup`, `firewall`, `includes`, `bootstrap.variables`, `internet`.

Identity and placement: `name` (API `name`; a VM has no `hostname` option, and cloud-init uses the name as
the guest hostname), `vmid`, `node`, `pool`, `description`, `tags`, `protection`, `start_on_boot`
(`onboot`), `template`, `startup { order up down }`.

**Where the disk comes from** (create-only, at most one):
- `clone { source = 9000 | "debian-13-tpl", full = true, storage = "local-lvm" }`: `POST
  qemu/<source>/clone` (`newid`, `name`, `full`, `storage`, `pool`, `target`), then `PUT config` for
  everything else. Clone-specific: the source must be a VM (`template = 1` for linked clones), on this
  node or on shared storage (check).
- `disk "scsi0" { import_from = "local:import/debian-13-genericcloud-amd64.qcow2" }`: `import-from=` in
  the create call (PVE ≥ 8.2 for the `import` content type; an absolute path is root@pam-only, so allow
  only volume IDs). Check: the volume exists (`GET storage/<s>/content?content=import`).
- `cdrom = "local:iso/…"`: an installer, done by hand. bootstrap/configure then need the agent or SSH
  installed by the user.
- none: empty disks.

**Hardware:** `machine` (`q35`/`pc`, with version), `bios` (`seabios`/`ovmf`), `efi_disk { storage,
pre_enrolled_keys, type }` (`efidisk0`), `tpm { storage, version }` (`tpmstate0`), `ostype` (`l26`,
`win11`, …), `cpu { cores sockets type limit units affinity numa }` (`cores`, `sockets`, `cpu`, `cpulimit`,
`cpuunits`, `affinity`, `numa`), `memory { dedicated minimum shares }` (`memory`, `balloon`, `shares`),
`scsi_controller` (`scsihw`, default `virtio-scsi-single` for new VMs from the GUI but `lsi` in the API:
**the file's default must be the API's**, that's what "the whole truth" resets to), `boot_order`
(`boot: order=scsi0;net0`; **not** `boot`, which is already this tool's "start after apply" option),
`vga`, `serial "serial0" { type = "socket" }`, `agent { enabled fstrim_cloned_disks freeze_fs_on_backup
type }`, `kvm` (bool, default true; `false` for the software lab, see 7), `hotplug` (list), `tablet`, `acpi`.

**Disks:** `disk "<bus><n>" { storage size volume cache discard iothread ssd backup replicate read_only
import_from }`. Labels are `scsiN`/`virtioN`/`sataN`/`ideN`, validated against Proxmox's limits; the
label is the slot, which is simpler than the CT's free-slot search. `volume` is never reset, and `size`
only grows (`PUT resize`, same rule as the CT rootfs). A removed disk becomes `unusedN`, so
`--destroy-removed-disks` and `Method.DESTROY` carry over unchanged.

**Network:** `network "net0" { model bridge mac_address firewall vlan_tag trunks rate_limit mtu queues
link_down }` (`netN: virtio=MAC,bridge=…`). The MAC is the key of the model's property string
(`virtio=BC:24:…`), unlike CT's `hwaddr=`. **No IPs here**: they belong to the guest (`cloud_init.ip`).

**`cloud_init { … }`:** `drive` (storage, the bus slot `ide2`/`scsi1`), `type` (`citype`), `user`
(`ciuser`), `password` / `password_env` / `password_file` (`cipassword`, never readable back: the API
shows `**********`, so it's create-only, like the CT `password`; a change can only be forced, see open
question 4), `ssh_public_keys` (`sshkeys`), `upgrade` (`ciupgrade`), `ip "net0" { ip gateway ip6 gateway6 }`
(`ipconfig0: ip=…/24,gw=…,ip6=auto|dhcp|…`), `dns { domain servers }` (`searchdomain`/`nameserver`),
`user_data`, `network_data`, `meta_data`, `vendor_data` (texts → snippets, 1.4) or `custom { user = "local:snippets/x.yaml" }`
(existing snippets), `install_agent` (tool option).
- Cloud-init changes reach a *running* VM only through the drive, which Proxmox rebuilds at start (or `PUT
  qemu/<id>/cloudinit`), and the guest applies them per instance. `GET qemu/<id>/cloudinit` shows what's
  pending. Plan note: "cloud-init changes take effect at the next boot". Mark every `cloud_init` option
  `reboot=True`.

**`firewall { … }`:** identical to the CT's (the API is the same below `qemu/<id>/firewall`). Shared code,
see 4.

**`bootstrap { boot = [...], variables, timeout, internet { } }`:** only `boot` scripts (through the agent),
no `chroot` (1.4). The internet check runs `ping` through the agent too.

**Not in the first version (rejected as unknown, listed in `vm.hcl` as "not yet"):** `hostpci`, `usb`,
`audio`, `args` (raw QEMU args, root@pam only; if ever, then over SSH like `ct_raw`), `hookscript`,
`virtiofs`, memory/CPU hotplug details, `vmstate` snapshots, migration, HA.

---

## 3. CLI: `proxmox vm …`

Mirror the `ct` tree command for command, through the same `_Parser`/`add_global_options` machinery, the
same options and short options, and `-h NAME` → `--hostname NAME` (it matches the VM `name`):

| Command | VM-specific notes |
| --- | --- |
| `vm init --name NAME [DIR]` | writes `NAME.hcl` (import_from a cloud image, `cloud_init` with `install_agent = true` and the user's key line marked `CHANGE`, `serial0`, `agent { enabled = true }`) and `infra/deploy.py`. There is no `--type` on `ct init`; `vm init` is the VM command (open question 10). |
| `vm list [-j]`, `vm show`, `vm import` | `ct list` keeps listing only CTs. `show`/`import`: `cipassword` is skipped (`Rendered.skipped`), `sshkeys` decoded, `import_from`/`clone` are not in the config, so `volume` + `size` (or `storage` + `size` with `-u`). |
| `vm validate`, `vm plan`, `vm diff`, `vm apply`, `vm destroy` | as for CTs. A CT diff file given to `vm apply` is an error naming the right command (and the other way round). |
| `vm start\|shutdown\|stop\|restart` | `shutdown` uses the agent when `agent: 1`, else ACPI. A guest without ACPI handling never stops: `--timeout` then fails, nothing is killed (as today). Add `--force-stop` (`forceStop=1`) later if wanted. `restart` = `status/reboot`. Later: `reset`, `suspend`, `resume`. |
| `vm exec ID\|NAME [--via auto\|ssh\|agent\|serial] [-- CMD]` (alias `vm console`) | `agent`: non-interactive, exit status passed on, output at the end, stdin not forwarded except for scripts. No command + `agent` is an error ("the guest agent has no terminal: use `--via ssh` or `--via serial`"). `auto` with no command: ssh, else serial (if `serial0` is a socket), else an error. |
| `vm snapshot`, `vm rollback` | `POST qemu/<id>/snapshot` (`vmstate` 0 for now). Storage must support snapshots (qcow2, LVM-thin, ZFS, Ceph; not raw on dir). Check this in the plan when `--snapshots` isn't `off`, else every guarded step fails mid-apply. With `agent: 1` Proxmox freezes the guest filesystems around it. |
| `vm configure FILE --infra DIR` | the same as `ct configure` with `--via auto\|ssh\|agent` and the `@pve_qemu/<node>/<vmid>` connector (5). |
| `proxmox check` | adds: `qm` on the node, the token's guest-agent privileges (a hint, not a failure, when only exec is missing), `/dev/kvm` already exists. |

Every VM command that changes the VM runs the `snapshot.Snapshots` routine, like the CT commands.

---

## 4. Code: make the engine kind-aware, then add VM modules

### 4.0 Refactor first, without behaviour change (DONE)

Done (step 1 of section 8). What exists now, so later steps build on it:

- `ct_state.GuestKind` has `noun` (`"CT"`/`"VM"`), `description` (`"a container"`/`"a virtual machine"`)
  and `api` (the path segment). `ct_state.guest_path(node, kind, vmid, *more)` and `Guest.path(*more)`
  build every guest API path; `Guest.noun` / `Guest.label` follow the kind. No `nodes/<node>/lxc`
  string is built by hand any more (apart from the raw config file path in `ct_raw`).
- `PveReader.current(guest)` / `status(guest)` by kind (`ct_current` / `ct_status` were renamed, no alias).
- `guest_types.GuestType` (frozen dataclass) with `load`, `validate`, `canonicalize`, `config_from_api`,
  `complete_with_defaults`, `diff_config`, `create_steps`, `update_steps`, `step_problem`, `run_checks`,
  `render_hcl`, `read_current`; `GUEST_TYPES` holds only `CT_TYPE`; `guest_type(kind)` raises
  `UnmanagedKindError` for a VM. `plan.build_plan` / `plan_desired`, `apply` and `planfile` take or look
  up the type (`guest_type=` argument, `Plan.kind`, `loads(..., kind=)`). A VM step adds its
  `GuestType` to `GUEST_TYPES`.
- `Plan.kind` (`"lxc"` / `"qemu"`), **`PLAN_VERSION = 4`**. `planfile.loads` refuses a plan whose kind is
  not the reading command's (`PlanFileError`), and `check_plan` validates with the plan's own type.
  `plan_model.GUEST_KINDS` must equal `GuestKind` (a test checks it).
- `tasks.require_ct` became `tasks.require_kind(guest, kind)` ("ID 100 is a container (alma), not a VM").
  `power_ct`, `start_ct`, `stop_ct`, `destroy_ct` and `Snapshots` take `kind` (default CT); paths and
  messages follow it. The message does not name `proxmox vm ...` yet: add it with the `vm` commands.
- Shared code moved out of the CT modules: `firewall.py` (validation, canonical form, `firewall_from_api`,
  `complete_firewall`, `diff_firewall`, `firewall_steps`, `FIREWALL_STEP_SHAPES`), `validation_common.py`
  (block helpers, names, tags, description, size, storage/volume IDs, MAC, bridge, IP config, MTU/VLAN/rate,
  `MIN_VMID`/`MAX_VMID`) and `model_common.py` (sizes, API values, property strings, `read_options`,
  default/reset tables, diff primitives, `api_value`). `schema.py` keeps `Option`/`Kind`/`SAME`/`NEVER` and
  the CT tables (decided: no `ct_schema.py`; `vm_schema.py` imports the primitives).

Not done, moved to later steps:

- `configure`'s generic part (per-kind `poll` and connector name, `Via.AGENT`) is step 4 / 7: it needs the
  VM `_poll` to be testable.
- `apply._validate_steps` still treats `Method.SSH` (raw `lxc.*` / `devN` lines) and `Method.DESTROY`
  (unused CT disk) as CT-only, outside `step_problem`. Step 2 must restrict them per kind so a VM diff
  file cannot carry them (or give the VM its own validated variants).
- Apply meeting a guest of another kind than the plan's is still an `ApplyError` from the drift check, not
  a `PlanFileError` (the node changed, not the file).

### 4.1 New modules

| Module | Owns |
| --- | --- |
| `vm_schema.py` | the VM `Option` tables (2), like `schema.py` for CTs |
| `vm.py` | HCL loading, `_BLOCKS` for VM blocks (`disk`, `network`, `serial`, `cloud_init.ip` labelled; `cpu`, `memory`, `agent`, `efi_disk`, `tpm`, `clone`, `cloud_init` single) |
| `vm_validation.py` | value rules (bus/slot limits: `scsi0-30`, `virtio0-15`, `sata0-5`, `ide0-3`, `net0-31`, `serial0-3`; one source of the disk; `cloud_init.ip` labels must name existing `network`s; snippet storage) |
| `vm_model.py` | canonical form; `config_from_api` (property strings: `scsi0: local-lvm:vm-100-disk-0,size=32G,discard=on`, `net0: virtio=…,bridge=vmbr0`, `ipconfig0`, `boot: order=…`, URL-decoded `sshkeys`); diff; reboot notes |
| `vm_params.py` | create/update/clone/resize steps; `_STEP_SHAPES` for `qemu`, `qemu/<id>/clone`, `config`, `resize`, `cloudinit`, `firewall/*`; snippet steps |
| `vm_checks.py` | storage exists and has `images` (disks) / `import` (`import_from`) / `snippets` content; bridge; ISO; clone source exists and is a VM/template; KVM available on the node when `kvm = true` (`GET nodes/<n>/capabilities/qemu/cpu` or the node's `cpuinfo` flags); snapshot-capable storage |
| `vm_hcl.py` | canonical form → HCL (`vm show`/`vm import`), round trip tested against `tests/vm/snippet.hcl` |
| `guest_agent.py` | `qm guest exec` argv + JSON result parsing, the in-guest `timeout` wrapper, the 1 MiB check; API helpers for `agent/info` / `network-get-interfaces` (read through `PveReader`); agent error classification ("not running" → keep waiting, 403 → fatal with the privilege name) |
| `cloud_init.py` | `ipconfigN` strings ↔ dicts, `sshkeys` encoding, snippet names, the `install_agent` vendor data |
| `vm_bootstrap.py` (or a kind branch in `bootstrap.py`) | `boot` scripts and the internet check through `guest_agent` |
| `pyinfra_qemu_connector.py` | the `@pve_qemu/<node>/<vmid>` connector (5); entry point `pve_qemu` in `pyproject.toml` |

### 4.2 Planning and apply: VM specifics

- **Pending changes and convergence:** `GET qemu/<id>/config` returns the config **with pending changes
  applied** (`current=1` would give the running one). So planning against it converges after an apply
  even when the VM didn't reboot, and nothing special is needed for `apply_plan`'s re-plan check.
  `GET qemu/<id>/pending` lists what's pending. Use it for the reboot notes after apply ("pending until
  reboot: memory, cores"). Before apply, predict them from `vm_schema`'s `reboot` flags and the VM's
  `hotplug` list (memory/cpu hotplug off by default; disk/network/usb hot-pluggable by default).
- `POST qemu/<id>/config` is the async variant (returns a task, needed for disk allocation and import);
  `PUT` is synchronous. Use `POST` for anything that allocates/imports disks, and wait with
  `tasks.wait_for_task`. `step_problem` allows both shapes.
- Optimistic lock: `digest` works the same as for CTs (`api_digest`).
- Create: `POST nodes/<n>/qemu` (or clone + `PUT config`). Then cloud-init drive, firewall, snippets.
  `vmid` placeholder as today (`cluster/nextid`).
- Destroy: `DELETE qemu/<id>` with `purge`, `destroy-unreferenced-disks` (from `--prune`). The VM must be
  stopped (reuse `stop_ct` → `stop_guest` + `prompts.ask_how_to_stop`).
- Snippet files on the node are part of the VM's state, so the plan reads them back over SSH (digest
  compare) only when the config sets them, like `lxc` rules today.

---

## 5. pyinfra: the `@pve_qemu` connector

Same rules as `pyinfra_connector.py`: loaded by pyinfra only, no proxmoxer/requests/other `proxmox`
modules, logs in to the node with pyinfra's SSH connector as root.
- `connect`: `qm status <vmid>` must say `running`, and `qm guest cmd <vmid> ping` must succeed. Else
  `ConnectError` naming the missing agent.
- `run_shell_command`: `qm guest exec <vmid> --timeout <t> -- sh -c '<command>'`, JSON parsed into
  `CommandOutput`. Output comes only at the end (no live output in pyinfra for these hosts). sudo/su
  arguments: the agent runs as root, so ignore them as `pct` does.
- `put_file`: upload into a private node directory (as today), then pipe it in chunks of ≤ 768 KiB
  (under the 1 MiB stdin limit) through `qm guest exec --pass-stdin 1 -- sh -c 'cat >> <tmp>'` and `mv`
  at the end (atomic, binary-safe: PVE base64-encodes `input-data`). Then verify with `sha256sum`.
- `get_file`: `base64 <file>` in the guest (out-data is text, so binary needs base64), decoded on the
  node, then downloaded; refuse when `out-truncated`. Large files are slow; document that.
- `configure` `--via auto` for VMs: SSH (internal addresses first, as today), else `@pve_qemu`.

---

## 6. Answers to open questions (decided unless marked "ask")

1. **`pct exec` equivalent?** The guest agent: `qm guest exec --pass-stdin` over the node SSH login for
   running things, the API `agent/*` GETs for reading (1.1). Serial is a console for people only (1.3).
2. **Running + non-local addresses?** `status/current` (`status` + `qmpstatus`), then `GET agent/info`,
   then `agent/network-get-interfaces` filtered by the config's MACs, with the existing address ranking
   (1.2). Without an agent: `--address`, static `cloud_init` IPs + SSH probe, later SDN IPAM, a
   neighbour-table hint, else a clear error.
3. **sshd/key not guaranteed?** Don't assume: cloud-init keys, `install_agent` vendor snippet,
   agent-based bootstrap, `--via auto` falling back to the agent (1.4).
4. **Linux only for the first implementation.** The scripts are `sh`, the timeout wrapper needs
   `timeout`, and the connector uses `sh`/`base64`/`sha256sum`. Windows is implemented only after Linux
   CTs and VMs reach 100% feature completeness (section 8, item 9); until then Windows guests are not
   supported.
5. **`cipassword` drift:** unreadable, so create-only like `password` for CTs. A change can only be
   forced with a `--set-password` apply flag. Decided: wanted, but one of the last features to be
   implemented, as its priority is low.
6. **Is the API's `scsihw` default (`lsi`) the reset value, though the GUI uses `virtio-scsi-single`?**
   Yes, "the whole truth" means the API's default, and `vm init` writes `virtio-scsi-single`
   explicitly. Same for `cpu` (`kvm64`; `x86-64-v2-AES` is only the GUI's choice) and `ostype`.
7. **Cluster:** as for CTs, `node` in the file, `PROXMOX_HOST` must be that node for `qm` over SSH (the
   connector errors otherwise, like `pct status` today).
8. **Linked clones:** allowed (`full = false`) only from a template on the same storage. Destroying the
   template is then blocked by Proxmox; nothing to do for us besides surfacing the error.
9. **Ask:** `name` vs `hostname` in the VM HCL. Recommended: `name` (the API's word; the guest hostname
   comes from it through cloud-init), and `-h/--hostname` on the CLI still selects by it.
10. **Decided:** remove `--type` from `ct` and `vm`. There are only `ct init` and `vm init`; `ct` and `vm`
    are separate trees.

---

## 7. Tests and the lab

- Unit tests as for CTs: `FakeApi` learns `qemu` paths (`status/current` with `qmpstatus`, `agent/info`,
  `agent/network-get-interfaces`, `pending`, `clone`). A `FakeShell` subclass answers `qm guest exec`
  with canned JSON, including `{"pid": N}` (timeout), `out-truncated`, bad JSON and agent-not-running.
  `tests/vm/` holds the samples, and `tests/vm/snippet.hcl` is `FULL_VM`, exhaustive by
  `assert_uses_every_schema_option`. `test_vm_reference.py` checks `configs/vm.hcl`. Coverage stays at 100%.
- Contract tests: property-string round trips (`config_from_api` ↔ `vm_params`) for every option, the
  `sshkeys` encoding, `ipconfigN` with `auto`/`dhcp`/static.
- **End-to-end (developer-only):** a VM inside the lab PVE needs nested virtualisation. With KVM on the host:
  nested KVM (`kvm_intel nested=1` / `kvm_amd nested=1`; the lab already passes `-cpu host`). With
  `--software`: the inner VM must run with `kvm = false` (TCG inside TCG, very slow), so use a tiny image
  (Alpine `nocloud` cloud image with cloud-init + `qemu-guest-agent`, ~100 MiB), 1 vCPU, 256 MiB, and the
  fewest boots. New settings: `PROXMOX_E2E_VM_IMAGE` (an `import` volume in the lab, e.g.
  `local:import/alpine.qcow2`). A test skips itself without it. VM IDs from 91001 on (CTs use 90001,
  9110). The lab image may need more RAM/disk; `lab.py` defaults may change.

---

## 8. Order of work (each step = one MR with tests, docs, AGENTS.md, `./genman.sh`)

1. **Refactor (4.0): DONE.** Kind-aware paths, `GuestType`, `Plan.kind` + `PLAN_VERSION = 4`, shared firewall
   and validators. No user-visible change apart from the plan version.
2. **`vm validate` / `plan` / `apply` / `destroy` / `diff`: DONE.** `vm_schema` (identity, hardware, disks
   with `import_from`, network, firewall), `configs/vm.hcl`, README "Virtual machines" section.
3. **Power, snapshots, `vm list/show/import/init`: DONE** (`vm_hcl.py`; `vm init` writes only `NAME.hcl` since there is
   no `cloud_init` and no `vm configure` yet; `--type` is removed from `ct init`; a guest on a storage that cannot snapshot continues without snapshots and warns).
4. **Reaching the guest:** `guest_agent.py`, VM `_poll`, `vm exec`/`vm console` (`ssh`, `agent`, `serial`),
   `proxmox check` privileges.
5. **`cloud_init` block** incl. snippets and `install_agent`; `clone`.
6. **VM `bootstrap`** (`boot` scripts, internet check) through the agent.
7. **`@pve_qemu` connector and `vm configure`.**
8. **e2e lab support** (nested KVM / TCG, Alpine image), then the remaining options (`hostpci`, `usb`,
   `args`, offline customisation) on demand.
9. **Windows management:** as soon as Linux-based CT and VM management reaches 100% feature completeness,
   implement Windows management (guest agent exec, scripts, connector and checks for Windows guests).

README: drop "VMs are planned" only at step 2, and describe only what exists at each step.
