#!/bin/sh
# The `before_script` of the `.test` job in .gitlab-ci.yml, for the Dockerfile: the lab's SSH key, an SSH agent
# holding it, and the choice between KVM and software emulation. Then it runs the command it was given.
#
# Needs PROXMOX_E2E_SSH_PRIVKEY_BASE64 (the private key of the lab's root, base64) and, for the tests,
# PROXMOX_E2E_TOKEN_VALUE. Both come from the environment of `podman run`; neither is in the image.
set -eu

: "${PROXMOX_E2E_SSH_PRIVKEY_BASE64:?set PROXMOX_E2E_SSH_PRIVKEY_BASE64 (the private SSH key of the lab, base64)}"

set -x # from here on; before it, `set -x` would print the private key (the check above, the decode below)
mkdir -p ~/.ssh
set +x
# busybox `base64 -d` rejects input without its `=` padding ("truncated input"; GNU accepts it), so pad it.
privkey_base64=$(printf '%s' "${PROXMOX_E2E_SSH_PRIVKEY_BASE64}" | tr -d ' \n')
while [ $((${#privkey_base64} % 4)) -ne 0 ]; do privkey_base64="${privkey_base64}="; done
printf '%s' "${privkey_base64}" | base64 -d >~/.ssh/id_ecdsa
unset privkey_base64
set -x
chmod 0700 ~/.ssh
chmod 0600 ~/.ssh/*
# The public key is never passed in: it is always derived from the private key, replacing any file of that name,
# and PROXMOX_E2E_SSH_PUBKEY is set to it, whatever the environment said.
ssh-keygen -f ~/.ssh/id_ecdsa -y >~/.ssh/id_ecdsa.pub
export PROXMOX_E2E_SSH_PUBKEY="${HOME}/.ssh/id_ecdsa.pub"

eval "$(ssh-agent -s)" >/dev/null
ssh-add ~/.ssh/id_ecdsa

pytest_arguments=""
if [ -r /dev/kvm ] && [ -w /dev/kvm ]; then # a character device: -f (regular file) would never be true
    echo "Running end-to-end tests with KVM acceleration!"
else
    pytest_arguments="--software"
    echo "Running end-to-end tests in software mode!"
fi
export pytest_arguments

exec "$@"
