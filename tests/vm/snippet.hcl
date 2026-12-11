name            = "full"
vmid            = 205
node            = "pve"
pool            = "prod"
description     = "## Every option\n"
tags            = ["prod", "debian"]
boot            = true
start_on_boot   = true
protection      = true
ostype          = "l26"
machine         = "q35"
bios            = "ovmf"
scsi_controller = "virtio-scsi-single"
boot_order      = ["scsi0", "net0"]
vga             = "serial0"
kvm             = false
hotplug         = ["disk", "network", "usb", "memory", "cpu"]
tablet          = false
acpi            = true

cpu {
  cores    = 2
  sockets  = 2
  type     = "host"
  limit    = 1.5
  units    = 1024
  affinity = "0-3"
  numa     = true
}

memory {
  dedicated = 2048
  minimum   = 1024
  shares    = 1000
}

startup {
  order = 2
  up    = 30
  down  = 60
}

agent {
  enabled             = true
  fstrim_cloned_disks = true
  freeze_fs_on_backup = false
  type                = "virtio"
}

efi_disk {
  storage           = "vmdata"
  type              = "4m"
  pre_enrolled_keys = true
}

tpm {
  volume  = "vmdata:vm-205-disk-2"
  version = "v2.0"
}

disk "scsi0" {
  storage     = "vmdata"
  import_from = "local:import/debian-13-genericcloud-amd64.qcow2"
  size        = "32G"
  cache       = "none"
  discard     = true
  iothread    = true
  ssd         = true
  backup      = false
  replicate   = false
  read_only   = false
}

disk "scsi1" {
  volume = "vmdata:vm-205-disk-1"
}

network "net0" {
  model       = "virtio"
  bridge      = "vmbr0"
  mac_address = "BC:24:11:BB:F1:46"
  firewall    = true
  vlan_tag    = 20
  trunks      = [20, 30]
  rate_limit  = 12.5
  mtu         = 1500
  queues      = 4
  link_down   = false
}

network "net1" {
  bridge = "vmbr1"
}

firewall {
  enable        = true
  radv          = false
  dhcp          = true
  ipfilter      = true
  macfilter     = true
  ndp           = true
  log_level_in  = "info"
  log_level_out = "nolog"
  policy_in     = "DROP"
  policy_out    = "ACCEPT"

  alias "lan" {
    cidr    = "192.0.2.0/24"
    comment = "LAN"
  }

  ipset "trusted" {
    comment = "trusted hosts"

    entry {
      cidr = "192.0.2.1"
    }

    entry {
      cidr    = "lan"
      nomatch = true
      comment = "except the LAN"
    }
  }

  rule {
    type      = "in"
    action    = "ACCEPT"
    iface     = "net0"
    enable    = true
    comment   = "web"
    log       = "info"
    ipversion = 4
    proto     = "tcp"
    source    = "+trusted"
    sport     = "1024:65535"
    dest      = "192.0.2.10"
    dport     = "80,443"
  }

  rule {
    type      = "in"
    action    = "ACCEPT"
    proto     = "icmp"
    icmp_type = "echo-request"
  }

  rule {
    type  = "out"
    action = "ACCEPT"
    macro = "DNS"
  }

  rule {
    type    = "group"
    action  = "http"
    iface   = "net1"
    enable  = false
    comment = "web servers"
  }
}
