# proxmox - CLI tool to configure my PVE node

... using [pyinfra](https://github.com/pyinfra-dev/pyinfra) and [proxmoxer](https://github.com/proxmoxer/proxmoxer).

Written in Python, of course.

## CLI commands

| Command | Description |
| --- | --- |
| `proxmox version` | Print the currently running PVE version. |
| `proxmox ct <config file>` | Read `<config file>` (HCL2 format) and check against the PVE API for changes. Print the diff. Always a dry run: it only reads. Exit status 1 if a check failed. |
| `proxmox ct <config file> --store <output plan file>` | Same as above but store a plan file to disk instead of printing it. A plan that cannot be applied (a failed check) is printed instead and not stored. |
| `proxmox ct <config file> --yes` | Answer yes when asked whether an existing CT with the same hostname is the one meant (needed when there is no terminal). Set `vmid` in the config file to name the CT explicitly. |
| `proxmox ct <config file> --json` | Only parse and validate `<config file>` and print it as JSON. Does not talk to PVE. |
