# Developers

Setting up a working copy of proxmox-cli, running its checks, and building its documentation.

## Requirements

- [uv](https://docs.astral.sh/uv/), which manages Python and the dependencies. Nothing else is installed by hand.
- `rsvg-convert` and ImageMagick (`magick`), only to regenerate the logo and favicon (`gen/genlogo.sh`, `gen/genfavicon.sh`).
- For the end-to-end tests only: QEMU, a Proxmox lab image, and an SSH agent (see below).

## Environment

Create the virtual environment with uv's own CPython (the project requires Python 3.15 or newer), then install the project and its development dependencies:

```bash
uv venv --python cpython-3.15.2-linux-x86_64-gnu .venv
uv sync
```

The repository uses one environment, `.venv`. Do not create other virtual environments in it.

The version comes from git: the last tag (`0.0.6`), or `0.0.6rc1` for commits after it. Tag a release, then run `uv sync` so the installed metadata (`proxmox version`) follows.

To add a dependency, use `uv add <package>` for a runtime dependency and `uv add --dev <package>` for a development tool. Commit `pyproject.toml` and `uv.lock` together.

## Tests and checks

```bash
uv run pytest                              # the unit tests, with coverage (the reports are written to coverage/)
uv run pytest tests/test_bootstrap.py -q   # one file
uv run pytest -q --no-cov -x               # a quick run while iterating
uv run ruff check                          # lint
uv run ruff format --check                 # formatting (ruff format writes it)
uv run ty check                            # types
```

Coverage must stay at 100 % of lines and branches; the gate in `pyproject.toml` is 98 %. CI runs `ruff check`, `ruff format --check` and `ty check` in a lint job, and `pytest` in a test job.

The unit tests need no Proxmox node and no network. They skip the end-to-end tests in `tests/e2e/`, which run only with the options below.

## End-to-end tests

The end-to-end tests need a Proxmox VE lab VM. They boot a QEMU VM from a Proxmox lab image and talk to its API and SSH. They are for developers with a lab, and are not part of the normal run.

TODO: instructions for setting up the lab VM from the command line only (no GUI).

```bash
uv run pytest --end-to-end            # the unit tests and the end-to-end tests
uv run pytest --end-to-end-only       # only the end-to-end tests (the coverage gate is 80 %)
uv run pytest --end-to-end --software # the same, without KVM (an emulated VM, much slower)
```

They read their settings from the environment or the repository's `.env` file: `PROXMOX_E2E_IMAGE` (the lab image), `PROXMOX_E2E_TOKEN_VALUE` (an API token of the lab), `PROXMOX_E2E_SSH_PUBKEY` (a public key the lab accepts; its private half is in the SSH agent), `PROXMOX_E2E_CA_BUNDLE` and `PROXMOX_E2E_SSL_FINGERPRINT` (both required: the lab's CA certificate, `/etc/pve/pve-root-ca.pem`, and the SHA-256 of its API certificate, `/etc/pve/local/pveproxy-ssl.pem`), and, for the container and VM tests, `PROXMOX_E2E_TEMPLATE` and `PROXMOX_E2E_STORAGE`. Without the API token the tests skip; without the CA bundle or the fingerprint they fail.

`docker/e2e-alpine.sh` runs the same tests in a container (Alpine, QEMU, KVM where the host has it), with the lab image mounted from `/var/lib/pve-lab`.

`proxmox check --prepare-e2e` boots the same lab VM and checks that the setup works before the tests run.

## Documentation

Generate the manual pages and the documentation website from the code:

```bash
gen/genall.sh     # every generated file; the last step of any change
gen/gendocs.sh    # only the website: a clean build into docs/generated/
```

Each script changes to the repository root itself. The generated files are committed, and the tests fail when they are stale.

To preview the website locally:

```bash
uv run --group docs zensical build --clean   # build into docs/generated/
uv run --group docs zensical serve           # serve it with live reload
```

`gen/gendocs.sh` also copies the coverage report and the definition files into the site. Run `uv run pytest` before it, so the coverage report is current.

## Logo and favicon

```bash
gen/genlogo.sh     # the logo, in gen/logo/
gen/genfavicon.sh  # the favicon and browser icons, in gen/logo/favicon/, copied into docs/src/
```

These are not run by `gen/genall.sh`, since the logo does not depend on the code. Run them by hand after a design change.
