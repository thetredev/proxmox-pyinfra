hostname      = "app"
start_on_boot = true
devices       = ["/dev/net/tun"]

description = <<-EOT
  line one

  line three
EOT

rootfs {
  storage = "ct"
  size    = "8G"
}

cpu {
  cores = 2
}

network "net0" {
  name     = "eth0"
  bridge   = "vmbr0"
  firewall = true
}
