# The environment of the `.test` job in .gitlab-ci.yml, to run the end-to-end tests locally with Podman or Docker.
# Developer-only (see AGENTS.md). Nothing secret is in the image: the token and the lab's private key are passed
# to `run`; the repository and the lab image are mounted, not copied.
#
#   podman build -t proxmox-cli-e2e .
#   podman run --rm -it \
#       --device /dev/kvm --group-add keep-groups \
#       -e PROXMOX_E2E_TOKEN_VALUE -e PROXMOX_E2E_SSH_PRIVKEY_BASE64 \
#       -v "$PWD":/src -v /var/lib/pve-lab:/var/lib/pve-lab:ro \
#       proxmox-cli-e2e
#
# Without /dev/kvm the job falls back to `--software` (emulation), like in CI. The default command is the job's
# `script`; give another one to replace it (the SSH key and the agent are set up first either way), e.g.
#   ... proxmox-cli-e2e uv run proxmox -v check --prepare-e2e
FROM astral/uv:python3.15-alpine3.23

RUN <<EOF
set -exu

apk add --no-cache \
    qemu-system-x86_64 \
    qemu-img \
    openssh

adduser root kvm
adduser root qemu
EOF

COPY --chmod=0755 ci/e2e-entrypoint.sh /usr/local/bin/e2e-entrypoint

WORKDIR /src
ENTRYPOINT ["/usr/local/bin/e2e-entrypoint"]
CMD ["sh", "-c", "uv run proxmox -v check --prepare-e2e ${pytest_arguments} && uv run pytest ${pytest_arguments} --end-to-end-only"]
