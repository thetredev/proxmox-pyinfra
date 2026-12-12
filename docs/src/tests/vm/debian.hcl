name            = "debian"
vmid            = 200
description     = "Debian lab VM"
tags            = ["lab", "debian"]
start_on_boot   = true
ostype          = "l26"
machine         = "q35"
bios            = "ovmf"
scsi_controller = "virtio-scsi-single"
boot_order      = ["scsi0", "net0"]

cpu {
  cores = 2
  type  = "host"
}

memory {
  dedicated = 2048
}

agent {
  enabled = true
}

efi_disk {
  storage           = "vmdata"
  type              = "4m"
  pre_enrolled_keys = true
}

disk "scsi0" {
  storage  = "vmdata"
  size     = "32G"
  discard  = true
  iothread = true
}

network "net0" {
  bridge      = "vmbr0"
  mac_address = "BC:24:11:AA:BB:01"
  firewall    = true
}

firewall {
  enable = true

  rule {
    type   = "in"
    action = "ACCEPT"
    iface  = "net0"
    proto  = "tcp"
    dport  = "22"
  }
}
