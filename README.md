# proxmox-pyinfra

> Manage Proxmox VE containers and VMs from a text file: plan, apply, bootstrap, configure.

Think of [Terraform](https://developer.hashicorp.com/terraform), but specific to Proxmox. You describe a
container (CT) in an HCL2 file, `proxmox` compares it with the live CT through the PVE API, shows what
would change, and applies it. Written in Python with [proxmoxer](https://github.com/proxmoxer/proxmoxer)
and [pyinfra](https://github.com/pyinfra-dev/pyinfra).

Today `proxmox` manages containers (CTs). Virtual machines (VMs) are planned and will follow the same
workflow; until then a VM is never touched, and `proxmox` refuses to act on one.

```
$ proxmox ct alma.hcl            # plan: what would change? (never writes)
$ proxmox ct alma.hcl --apply    # create or update the CT
```

## Features

- **Declarative CTs**: one HCL2 file per CT, with `includes` for shared templates. Every option is
  documented in [configs/ct.hcl](configs/ct.hcl).
- **Plan before apply**: a dry run shows every change and every failed check. Plans can be stored as signed
  files and applied later, like `git push`: nothing happens if the node changed in the meantime.
- **The file is the whole truth**: what a file leaves out is reset to the Proxmox default.
- **Bootstrap**: shell scripts that run once for a new CT, on the node and inside the booted CT.
- **Configure the inside** of a CT with your own [pyinfra](https://github.com/pyinfra-dev/pyinfra) deploy,
  over SSH or `pct exec`.
- **Power commands and destroy**: start, shutdown, stop, restart and destroy a CT by ID or file.
- **Safe by default**: API token login, verified TLS, strict SSH host keys, secrets never printed.

## Install

Needs [uv](https://docs.astral.sh/uv/) and Python 3.15 (uv fetches it).

```
git clone https://gitlab.com/thetre.dev/cli/proxmox && cd proxmox
uv tool install .
proxmox --help
```

## Quick start

Prerequisites:
- An API token for a non-root user is created
- A `.env` file is setup for the `proxmox` CLI to use
- The CT template to use is present on the storage, we will use `local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz` as example

**1. Prepare the Proxmox host**
```
# create a new role ProxmoxCliGuestAdmin
pveum role add ProxmoxCliGuestAdmin -privs "Datastore.AllocateSpace Datastore.Audit VM.Allocate VM.Audit VM.Backup VM.Config.CDROM VM.Config.CPU VM.Config.Cloudinit VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options VM.PowerMgmt"

# create a new user and API token pair
pveum user add pyinfra@pve --comment "proxmox CLI automation"
pveum user token add pyinfra@pve proxmox-cli --privsep 1 --comment "proxmox CLI"

# note the API token value or regenerate it to save it to .env

# give permissions to the user and API token pair
pveum aclmod /vms --users 'pyinfra@pve' --tokens 'pyinfra@pve!proxmox-cli' -role ProxmoxCliGuestAdmin
pveum aclmod /storage/<storage name> --users 'pyinfra@pve' --tokens 'pyinfra@pve!proxmox-cli' -role ProxmoxCliGuestAdmin
pveum acl modify /storage/<storage name> --users 'pyinfra@pve' --tokens 'pyinfra@pve!proxmox-cli' --roles PVEAuditor
pveum acl modify /sdn/zones/localnetwork --users 'pyinfra@pve' --tokens 'pyinfra@pve!proxmox-cli' --roles PVESDNUser
```

**2. Fetch the node's CA certificate**, so the API's certificate can be verified:
```
scp root@my-proxmox-host:/etc/pve/pve-root-ca.pem ~/.config/proxmox/pve-root-ca.pem
```

**3. Create a `.env` file** for the PVE API and SSH login (readable by you only):
```
cat > .env <<EOF
PROXMOX_HOST=my-proxmox-host:8006
PROXMOX_CA_BUNDLE=~/.config/proxmox/pve-root-ca.pem
PROXMOX_USER=pyinfra@pve
PROXMOX_TOKEN_NAME=proxmox-cli
PROXMOX_TOKEN_VALUE=<API token value>
PROXMOX_SSH_PUBKEY=~/.ssh/my-ssh-key.pub
EOF
chmod 600 .env
```

**4. Describe a CT in an HCL2 file, look at the plan, apply it:**
```
cat > /tmp/my-ct.hcl <<EOF

hostname      = "alma"
ostype        = "centos"
ostemplate    = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"
architecture  = "amd64"
unprivileged  = true
start_on_boot = true

description = <<-EOT
## Some AlmaLinux CT
EOT

features {
  nesting = true
}

cpu {
  cores = 1
}

memory {
  dedicated = 512
  swap      = 128
}

rootfs {
  storage       = "ct"
  size          = "8G"
  mount_options = ["discard", "lazytime", "noatime", "nosuid"]
}

mount_point "/srv" {
  storage       = "ct"
  size          = "1G"
  backup        = true
  mount_options = ["discard", "lazytime", "noatime", "nosuid"]
}

devices = ["/dev/net/tun"]

dns {
  domain = "infra.example.com"
}

network "net0" {
  name     = "eth0"
  bridge   = "vmbr0"
  firewall = true
  ip6      = "2001:db8::10/64"
  gateway6 = "2001:db8::2"
}

network "net1" {
  name     = "eth1"
  bridge   = "vmbr1"
  firewall = true
  ip       = "dhcp"
  ip6      = "dhcp"
}

firewall {
  enable = true
  radv   = false

  rule {
    type      = "in"
    action    = "ACCEPT"
    iface     = "net1"
    ipversion = 6
    proto     = "ipv6-icmp"
  }

  rule {
    type   = "in"
    action = "ACCEPT"
    iface  = "net1"
    macro  = "DNS"
  }

  rule {
    type      = "in"
    action    = "ACCEPT"
    iface     = "net0"
    ipversion = 6
    proto     = "udp"
    dest      = "2001:db8::10/128"
    dport     = 51820
  }

  rule {
    type   = "group"
    action = "http"
    iface  = "net1"
  }

  rule {
    type   = "in"
    action = "ACCEPT"
    iface  = "net1"
    macro  = "DNS"
  }

  rule {
    type   = "in"
    action = "ACCEPT"
    iface  = "net1"
    macro  = "DHCPv6"
  }
}

lxc {
  cgroup2 {
    # c 10:200 is /dev/net/tun; also deny mknod of block devices
    devices_allow = ["c 10:200 rwm"]
    devices_deny  = ["b *:* m"]
  }
}
EOF

# Plan: compare with the node, change nothing
proxmox ct /tmp/my-ct.hcl

# Apply
proxmox ct /tmp/my-ct.hcl --apply
```

## CT and VM definitions via HCL2

Only CT definitions are supported so far; VM definitions are planned.

See [tests/ct/minimal.hcl](tests/ct/minimal.hcl) for a minimal example.

A file can start from other files with `includes = ["template.hcl"]` (paths relative to the
including file), like C's `#include`: the included files are read first and what the including
file sets wins. Attributes are replaced, blocks such as `cpu`, `memory` or `firewall` are merged
option by option, `network "net0"` / `mount_point "/srv"` blocks are merged by label, and firewall
rules are appended. Included files may be partial and may include others. A plan made from files
with includes also notices when an included file changes. Details in [configs/ct.hcl](configs/ct.hcl).

See [configs/ct.hcl](configs/ct.hcl) for documentation of all available options. Read this one carefully.

See https://gitlab.com/thetre.dev/cli/proxmox/examples for more examples.

## CLI commands

Standard output carries only a command's result: the plan, the JSON of `--json`, the version, or a
binary plan with `--store -`. Everything else (progress, questions, warnings, script output) goes to
standard error, so `proxmox ct x.hcl --apply > log.txt` no longer captures the progress; use `2>&1`.

Every command takes `-v`/`--verbose` (also show every API call and SSH command, secrets hidden),
`-q`/`--quiet` (only warnings and errors, and the result), `--debug` (like `-v`, and where an error
was raised; an unexpected error shows its traceback) and `--log-file PATH` (also write everything,
with timestamps, to that file: a record of what was done to the node).

Exit status: 0 success, 1 an error (`error: ...`), 2 an internal error (a bug: `internal error: ...`;
`--debug` shows the details), 130 interrupted (Ctrl-C; an interrupted apply says which steps ran).

```
# Print the currently running PVE version.
proxmox version

# Parse and validate `<config file>` and print it as JSON. Does not talk to PVE. The root password
# is shown as (sensitive), unless you add --show-sensitive.
proxmox ct <config file> --json

# Answer yes when asked whether an existing CT with the same hostname is the one meant (needed when there is no terminal). Set `vmid` in the config file to name the CT explicitly.
proxmox ct <config file> --yes

# Read `<config file>` (HCL2 format) and check against the PVE API for changes. Print the diff. Always a dry run: it only reads. Exit status 1 if a check failed.
proxmox ct <config file>

# Same as above but store a plan file to disk instead of printing it. A plan that cannot be applied (a failed check) is printed instead and not stored.
proxmox ct <config file> --store <output plan file>

# Apply a stored plan. Like `git push`, it does nothing if the node changed since the plan was made. Waits for Proxmox tasks, stops at the first failing step and then checks that the CT matches the configuration. The plan must be signed with this machine's plan key (see "Plan files" below).
proxmox ct --apply <plan file>

# Apply a stored plan that is not signed with this machine's plan key (one stored on another machine). Only for plan files you trust.
proxmox ct --apply <plan file> --trust-plan

# Apply even though the node changed: the stored configuration is planned again against the node as it is now and that plan is applied (like `git push -f`). Never creates a CT over an ID that is already in use.
proxmox ct --apply <plan file> --force

# Destroy the CT that `<config file>` describes (found by `vmid`, else `hostname`; only those are
# read). Needs no plan file. A running CT is stopped first: after the ID is confirmed you are asked
# whether to shut it down (`y` or Enter; `--yes` does this too) or stop it forcefully (type `stop`).
# Its disks that its config references are always
# destroyed, so the data is gone. Like the web UI's dialog you must type the CT's ID to confirm
# (`--yes` skips that and the "is this the CT you mean?" question). `--prune` also purges the CT from
# job configurations (backup, replication, HA) and destroys the unreferenced disks it owns.
proxmox ct destroy <config file> [--prune] [--yes]

# Power commands for the CT with the given ID. Each waits until the CT is in the state asked for, and
# succeeds without doing anything if it already is. `shutdown` is clean (the CT's init shuts down),
# `stop` is immediate (like pulling the plug), `restart` is a clean reboot of a running CT.
proxmox ct start <id>
proxmox ct shutdown <id>
proxmox ct stop <id>
proxmox ct restart <id>

# Store the plan to standard output and apply it from standard input (`-`). The plan is binary; all messages go to standard error.
proxmox ct <config file> --store - | proxmox ct --apply -

# Plan and apply in one go, nothing written to disk, like the `--store - | --apply -` combo above. Shows the plan, then applies it; a plan with a failed check is not applied.
proxmox ct <config file> --apply

# After the apply, boot the CT whatever `boot` in the config file says. Works with a stored plan too.
proxmox ct <config file> --apply --boot

# Run the `bootstrap` block of the config file after the apply even though the CT already exists
# (by default it only runs for a CT that this apply created). See "Bootstrapping a new CT".
proxmox ct <config file> --apply --bootstrap

# Make the CT reach the internet (ping, default google.com or `--ping <fqdn>`) before the `booted`
# bootstrap scripts run, or not (`--no-bootstrap-internet`), whatever `bootstrap { internet { check } }`
# says. If it cannot, you are asked whether to run them anyway (`--yes`: yes).
proxmox ct <config file> --apply --bootstrap-internet

# Configure the inside of a CT with pyinfra (see "Configuring the inside of a CT with pyinfra"
# below). Waits until the CT is running and online (a stopped CT is started only if you agree, or with `--yes`), then runs pyinfra on
# `<infra dir>/deploy.py`, over SSH to the CT, or with `pct exec` on its node if no SSH server
# answers in the CT (`--via auto`, the default). Everything after `--` goes to pyinfra unchanged.
# Exit status is pyinfra's.
proxmox ct --configure [--id <id> | --hostname <name>] [--via auto|ssh|pct] [--address <host>] [--ssh-user <user>] [--ssh-port <port>] [--wait-timeout <seconds>] <infra dir> [-- <pyinfra args>]
```

## Plan files

A stored plan (`--store`) is executable data: applying it changes the node and can run the bootstrap
scripts as root on it. So:

- A plan file is signed (HMAC-SHA256) with this machine's plan key, `~/.config/proxmox/plan.key`
  (`$XDG_CONFIG_HOME/proxmox/plan.key`). The key is made on the first `--store`: 32 random bytes,
  readable by you only; nothing to type. `--apply <plan file>` refuses a plan that was changed
  after it was stored or that was signed with another key. To apply a plan on another machine (or
  in CI), copy the key there with mode 600, or pass `--trust-plan` for a file you trust.
- Signed or not, a loaded plan is checked: its stored configuration must be valid and must be what
  its desired state was made from (that is what `--force` plans again from, and where the bootstrap
  scripts come from), and every step must be an API call this tool makes, on this CT, with
  parameters it sets. At apply time the plan's node must be a node of the cluster.
- A plan file is at most 64 MiB, and it is written readable by you only. It contains the root
  password if the configuration sets `password`; `password_env` and `password_file` (see
  `configs/ct.hcl`) keep the password out of the plan: it is read when the plan is applied.
- The plan shows the bootstrap scripts it would run (first line, size and SHA-256 of each).

## Bootstrapping a new CT

A `bootstrap` block holds shell scripts that run once, when `proxmox ct <config> --apply` has
created a CT (cloud-init-like, without any state):

```hcl
bootstrap {
  initial = [<<-EOT
    dnf -y install epel-release
    EOT
  ]
  booted = [<<-EOT
    systemctl enable --now chronyd
    EOT
  ]
}
```

It is the last step of `--apply`, after the CT is applied (and planned and applied again if
something was left):

1. `initial`: the CT is stopped (shut down first if it runs), its volumes are mounted with
   `pct mount`, and each script runs on the PVE host in that root file system with
   `systemd-nspawn` (not booted), as `sh -e`. The volumes are unmounted afterwards, also after a
   failed script.
2. The CT is started, whatever `boot` says.
3. `booted`: `pct exec` is tried until it gets in (up to 2 minutes; the CT's address is not
   checked), then `Bootstrapping CT ... ` is printed and each script runs inside the CT as `sh -e`.
   Internet access is not checked either, unless you ask for it (see below).

A failing script stops the apply with an error, and so does a script that runs longer than
`timeout` seconds (`bootstrap { timeout = 1800 }`, the default; the script may go on running on
the node). The scripts run on the node over the SSH login of `PROXMOX_SSH_PUBKEY` (as root), and
`systemd-container` has to be installed there. The block runs only for a CT that the apply
created, never for an existing one, unless you pass `--bootstrap`.

- Each script is sent to `sh` on its standard input, never as a command-line argument (which every
  user of the node could read with `ps`). A command in a script that reads standard input gets
  end-of-file.
- Script output is shown line by line while the script runs.
- For an unprivileged CT, `systemd-nspawn` gets the CT's ID range, without changing any owner:
  `--private-users=100000:65536`, or the range of the CT's own `lxc.idmap` lines if it has them
  (they must map users and groups from 0 to one contiguous range; anything else is refused).
- The plan lists every script (its first line, its number of lines and its SHA-256), and the same
  list is printed again right before the scripts run.

The block is not part of the CT's configuration and is never compared with the node.

### Waiting for internet access before `booted`

Scripts that install packages need a working network. Ask for a check with a nested block:

```hcl
bootstrap {
  internet {
    check   = true          # default: false
    host    = "google.com"  # default: google.com
    timeout = 300           # seconds, default 300; 0 looks once
  }
  booted = [...]
}
```

Before the first `booted` script the CT has to ping `host` three times (run inside the CT with
`pct exec`, so the CT needs `ping`), retried every 2 seconds until `timeout`. If it still cannot,
you are asked whether to run the `booted` scripts anyway (default: no). `--yes` answers yes; without
a terminal and without `--yes` the apply stops with an error and no `booted` script runs
(`--apply --bootstrap` runs them again later). On the command line, `--bootstrap-internet` or
`--no-bootstrap-internet` overrides `check`, and `--ping <fqdn>` overrides `host`. `initial` scripts
are never checked: they run on the node, not in the CT's network.

## What the configuration removes

For a CT that already exists, the HCL2 file is the whole truth: whatever it does not set is reset to
the Proxmox default (or removed) if the CT has it set to something else. That includes options,
options left out of a block (`ip6` of a `network`), and whole networks, mount points, devices,
firewall rules, aliases, IP sets and raw `lxc` rules. A removed mount point is detached, not
destroyed: its disk stays as an unused disk of the CT. Add `--destroy-removed-disks` when planning
to destroy that disk too (only that exact disk, and only after Proxmox has detached it; the data is
gone for good). The plan lists each as a change, so read it before applying. See `configs/ct.hcl` for
what is never reset.

## Configuration

The PVE API login is read from the environment or from a `.env` file in the working directory
(the file wins): `PROXMOX_HOST`, `PROXMOX_USER`, `PROXMOX_TOKEN_NAME`, `PROXMOX_TOKEN_VALUE`, and
optionally `PROXMOX_VERIFY_SSL` and `PROXMOX_CA_BUNDLE`.

- `PROXMOX_HOST` and `PROXMOX_TOKEN_VALUE` must come from the same place: both from `.env`, or both
  from the environment. Otherwise the command stops with an error, so that a `.env` file in a
  directory you happen to be in cannot send the token of your environment to a host of its own.
- A `.env` file that other users can read (or write) is warned about: `chmod 600 .env`.
- The node's certificate is verified. PVE signs it with its own CA: copy the node's
  `/etc/pve/pve-root-ca.pem` and set `PROXMOX_CA_BUNDLE` to that file. `PROXMOX_VERIFY_SSL=false`
  turns verification off (a warning says so every time); use it only as a last resort.

Two things cannot be done with an API token, so they are read and written over SSH, with
proxmoxer's `ssh_paramiko` session:

- the raw `lxc { }` block of a CT definition (`lxc.*` lines such as `lxc.cgroup2.devices.allow`),
  which the API cannot set at all;
- device passthrough (`devices` and `device "<path>" { }`), which Proxmox only allows for the user
  `root@pam` itself ("configuring device passthrough is only allowed for root@pam"), never for an
  API token, even one of `root@pam`. The `devN` lines of the CT's config file are written instead.

| Variable | Description |
| --- | --- |
| `PROXMOX_SSH_PUBKEY` | Path to your public SSH key file. The matching private key must be in your SSH agent. Optional: without it the `lxc` block of an existing CT is left out of the comparison (the plan shows `[unchecked] lxc`). Needed to create a CT with raw rules or devices, and to change them. |
| `PROXMOX_SSH_USER` | SSH user, default `root`. |
| `PROXMOX_SSH_PORT` | SSH port, default `22`. |

The node's host key must be in `~/.ssh/known_hosts`; unknown hosts are refused. Both kinds of
change only take effect after a reboot of a running CT; the output of `proxmox ct <config file>` notes
every change that needs one.

## Configuring the inside of a CT with pyinfra

`proxmox ct <file>` manages the CT itself through the PVE API. `proxmox ct --configure` manages what
runs *inside* it (packages, files, services, users, ...) with [pyinfra](https://pyinfra.com). It
only works out which CT is meant and how to reach it, then runs the pyinfra CLI on your infra
directory. It only reads the PVE API, except that it can start a stopped CT: it asks first
(`--yes` answers yes; without a terminal and without `--yes` it stops with an error instead of waiting).

```
proxmox ct --configure --id 100 ~/myinfras/infra
proxmox ct --configure --hostname testing ~/myinfras/infra
proxmox ct --configure ~/myinfras/infra                     # identity from <infra>/ct.hcl
proxmox ct --configure --id 100 ~/myinfras/infra -- --dry   # a pyinfra flag, passed through
```

### The infra directory

```
<infra dir>/            # pyinfra runs with this as its working directory
  deploy.py             # REQUIRED: the pyinfra deploy file
  ct.hcl                # optional: only its vmid (else hostname) and node are read
  inventories/host.py   # optional: a normal pyinfra inventory file
  group_data/ files/ templates/ config.py ...   # optional: whatever pyinfra uses
```

**Security:** `deploy.py` and `inventories/host.py` are arbitrary Python scripts that run on your machine (that is what pyinfra does; the inventory is also read once by an isolated `python -I` process to count its hosts). Only point `configure` at directories you trust. The PVE API credentials
(`PROXMOX_USER`, `PROXMOX_TOKEN_NAME`, `PROXMOX_TOKEN_VALUE`, `PROXMOX_CA_BUNDLE`, and any variable
named `PROXMOX_TOKEN*` or `*_TOKEN_VALUE`) are removed from pyinfra's environment; other variables
stay, so a deploy can read its own.

### Which CT, and waiting for it

The CT is `--id`, else `--hostname` (exact match among CTs; several matches are an error), else
`vmid`, else `hostname` of `<infra dir>/ct.hcl`. If `ct.hcl` sets `node`, the CT must be on it.

Before anything else, `configure` waits until the CT is `running` and at least one of its network
interfaces has a usable address (IPv4 or IPv6; not link-local, not loopback). Only the CT's live
addresses count, as PVE reports them (`GET nodes/<node>/lxc/<vmid>/interfaces`, in any of the
formats PVE versions use); the CT's configuration is not read. A CT without any network interface
(besides `lo`) is ready as soon as it runs.

An address does not mean internet access. Once an address is there, the CT has to pass
`ping -c 3 google.com` (another host with `--ping <fqdn>`, example: `--ping google.de`), run inside the CT with `pct exec` on the node (so the CT needs `ping`, and
the SSH login to the node of `PROXMOX_SSH_PUBKEY` must be configured, as for raw LXC options). A
ping that fails or hangs (killed after 30 seconds) is not an error by itself: `configure` goes on
waiting, within `--wait-timeout`, and the last reason is part of the timeout error. Without that
SSH login the check is skipped, with a message. It polls every 2 seconds for up to `--wait-timeout`
seconds (default 300; `0` looks once). Reading the CT's interfaces needs the `VM.Audit` privilege.

### Inventory and SSH

- If `inventories/host.py` defines at least one host, it is used as is (`--via`, `--address`,
  `--ssh-user` and `--ssh-port` are ignored). It may itself use `@pve_lxc/<node>/<vmid>` hosts (below).
- Otherwise an inventory with a single host is generated. How it reaches the CT depends on `--via`:
  - `ssh`: the host `<CT hostname>` (`ct-<id>` if the hostname contains `@` or `,`), connecting with
    pyinfra's SSH connector to `--address`, else the first usable live address (interfaces in
    natural order, `eth0` first; IPv4 before IPv6), as `--ssh-user` (default `root`) on `--ssh-port`
    (default `22`). Authentication is pyinfra's default SSH behaviour (SSH agent, default keys,
    `~/.ssh/config`); the CT must run an SSH server that accepts your key.
  - `pct`: the host `@pve_lxc/<node>/<vmid>`. pyinfra logs in to the **PVE node** over SSH and
    runs every command with `pct exec <vmid> -- sh -c '...'`; files go through a private temporary
    directory on the node (`mktemp -d`, removed afterwards) and `pct push` / `pct pull`. No SSH
    server and no network are needed in the CT.
  - `auto` (default): `ssh` to the first address of the CT on which an SSH server answers the SSH
    port (it must send its `SSH-` banner within 5 seconds; nothing is sent and no login is tried).
    Every address of every interface with one is tried in turn (`eth0` first, IPv4 before IPv6),
    and only if none answers, `pct` is the last resort. A CT without an address uses `pct` as well.
    What is tried is printed.

`pct` needs an SSH login to the node as root, the same one `proxmox ct` uses for raw LXC options:
`PROXMOX_SSH_PUBKEY` must be set (it says the login is configured; pyinfra itself authenticates with
the SSH agent / default keys), plus `PROXMOX_SSH_USER` (default `root`) and `PROXMOX_SSH_PORT`
(default `22`). The host is `PROXMOX_HOST`. Like `proxmox ct`, the node's host key must already be
in `~/.ssh/known_hosts` (`ssh_strict_host_key_checking=yes`). In a cluster the CT must be on the
node that `PROXMOX_HOST` points to; otherwise the connection fails with an error from `pct status`.

### Data passed to the deploy

The command is `python -m pyinfra <inventory> deploy.py --data pve_vmid=<id> --data pve_node=<node>
--data pve_hostname=<name> --data pve_address=<address> [--data ssh_*=...] <pyinfra args>`, so a
deploy can use:

| Key | Value |
| --- | --- |
| `host.data.pve_vmid` | the CT's ID |
| `host.data.pve_node` | the PVE node it runs on |
| `host.data.pve_hostname` | the CT's hostname on the cluster |
| `host.data.pve_address` | the address connected to; empty with your own inventory or `pct exec` |

pyinfra parses `--data` values itself: numbers become `int` (so `pve_vmid` is an `int`), `true` /
`false` become `bool`, valid JSON becomes its value, and everything else stays a string. Use
`str(...)` if you need a string.

### Passing flags to pyinfra

`configure` has no pyinfra flags of its own. Everything after the first `--` is appended unchanged
to the pyinfra command line, e.g. `-- --dry`, `-- -vv --limit web`, `-- --yes`.

pyinfra runs as a subprocess (from the same virtualenv) and is never imported into `proxmox`:
`pyinfra_cli` monkey-patches sockets and threads with gevent on import, which would affect the PVE
API and SSH clients. The `@pve_lxc` connector (`proxmox.pyinfra_connector`, registered as a
`pyinfra.connectors` entry point) is loaded by pyinfra only.

## Wiki and Code Architecture

See DeepWiki: https://deepwiki.com/thetredev/proxmox-pyinfra

## About

This code is *fully* written by Claude (Haiku 5.5, Sonnet 5.5, Opus 5.5). If you don't like it, don't use it.
