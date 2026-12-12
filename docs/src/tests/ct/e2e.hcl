# The container the end-to-end tests create on the lab VM (tests/e2e/). The values that depend on the lab are
# replaced by the tests: the template (PROXMOX_E2E_TEMPLATE) and the storage (PROXMOX_E2E_STORAGE).
# nesting is always on: Proxmox warns about a container without it (systemd needs it to isolate services).
hostname   = "e2e-ct"
vmid       = 9100
ostemplate = "local:vztmpl/CHANGE-template.tar.xz"

features {
  nesting = true
}

rootfs {
  storage = "local-lvm"
  size    = "1G"
}
