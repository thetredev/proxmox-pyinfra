# proxmox - CLI tool to configure my PVE node

... using [pyinfra](https://github.com/pyinfra-dev/pyinfra) and [proxmoxer](https://github.com/proxmoxer/proxmoxer).

Written in Python, of course.

## CLI commands

| Command | Description |
| --- | --- |
| `proxmox version` | Print the currently running PVE version. |
| `proxmox ct <config file> --json` | Only parse and validate `<config file>` and print it as JSON. Does not talk to PVE. |
| `proxmox ct <config file> --yes` | Answer yes when asked whether an existing CT with the same hostname is the one meant (needed when there is no terminal). Set `vmid` in the config file to name the CT explicitly. |
| `proxmox ct <config file>` | Read `<config file>` (HCL2 format) and check against the PVE API for changes. Print the diff. Always a dry run: it only reads. Exit status 1 if a check failed. |
| `proxmox ct <config file> --store <output plan file>` | Same as above but store a plan file to disk instead of printing it. A plan that cannot be applied (a failed check) is printed instead and not stored. |
| `proxmox ct --apply <plan file>` | Apply a stored plan. Like `git push`, it does nothing if the node changed since the plan was made. Waits for Proxmox tasks, stops at the first failing step and then checks that the CT matches the configuration. |
| `proxmox ct --apply <plan file> --force` | Apply even though the node changed: the stored configuration is planned again against the node as it is now and that plan is applied (like `git push -f`). Never creates a CT over an ID that is already in use. |
| `proxmox ct <config file> --store - \| proxmox ct --apply -` | Plan and apply in one go, nothing written to disk (like `--store -` piped into `--apply -`). Shows the plan, then applies it; a plan with a failed check is not applied. `-` is standard output (the binary plan; all messages go to standard error) / standard input. E.g. `proxmox ct app.hcl --store - \| proxmox ct --apply -`. |
| `proxmox ct <config file> --apply` | Same as the `--store - \| --apply -` combo above. |


## Configuration

The PVE API login is read from the environment or from a `.env` file in the working directory
(the file wins): `PROXMOX_HOST`, `PROXMOX_USER`, `PROXMOX_TOKEN_NAME`, `PROXMOX_TOKEN_VALUE`, and
optionally `PROXMOX_VERIFY_SSL`.

The raw `lxc { }` block of a CT definition (`lxc.*` lines such as `lxc.cgroup2.devices.allow`)
cannot be set through the API, so it is read and written over SSH, with proxmoxer's
`ssh_paramiko` session:

| Variable | Description |
| --- | --- |
| `PROXMOX_SSH_PUBKEY` | Path to your public SSH key file. The matching private key must be in your SSH agent. Optional: without it the `lxc` block of an existing CT is left out of the comparison (the plan shows `[unchecked] lxc`). Needed to create a CT with raw rules and to change them. |
| `PROXMOX_SSH_USER` | SSH user, default `root`. |
| `PROXMOX_SSH_PORT` | SSH port, default `22`. |

The node's host key must be in `~/.ssh/known_hosts`; unknown hosts are refused.
