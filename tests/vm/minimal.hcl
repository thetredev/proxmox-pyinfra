name = "app"

disk "scsi0" {
  storage = "vmdata"
  size    = "8G"
}

network "net0" {
  bridge = "vmbr0"
}
