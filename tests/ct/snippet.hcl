hostname    = "full"
vmid        = 205
node        = "pve"
pool        = "prod"
tags        = ["web", "prod"]
description = <<-EOT
  Uses every option the schema knows.
EOT

ostemplate      = "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
password        = "change-me"
ssh_public_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl a@b"]
start           = true
ha_managed      = false
boot            = true

ostype        = "debian"
architecture  = "amd64"
unprivileged  = true
start_on_boot = true
protection    = false
template      = false
debug         = false
console       = true
console_mode  = "tty"
tty           = 2
entrypoint    = "/sbin/init"
environment   = { LANG = "C.UTF-8", TZ = "UTC" }
hookscript    = "local:snippets/hook.pl"
timezone      = "Europe/Berlin"

devices = ["/dev/net/tun"]

features {
  force_rw_sys = false
  fuse         = true
  keyctl       = true
  mknod        = false
  mount        = ["nfs", "cifs"]
  nesting      = true
}

cpu {
  cores = 2
  limit = 1.5
  units = 1024
}

memory {
  dedicated = 1024
  swap      = 256
}

startup {
  order = 2
  up    = 30
  down  = 60
}

rootfs {
  storage       = "local-lvm"
  size          = "8G"
  acl           = true
  idmap         = "passthrough"
  mount_options = ["discard", "noatime"]
  quota         = false
  replicate     = true
  read_only     = false
  shared        = false
}

mount_point "/srv" {
  storage       = "local-lvm"
  size          = "1G"
  acl           = false
  backup        = true
  idmap         = "u:0:100000:1;g:0:100000:1"
  keepattrs     = false
  mount_options = ["nosuid"]
  quota         = false
  replicate     = true
}

mount_point "/mnt/media" {
  volume    = "/srv/media"
  read_only = true
  shared    = true
}

device "/dev/fuse" {
  deny_write = false
  gid        = 100
  mode       = "0660"
  uid        = 100
}

dns {
  domain  = ["example.local", "infra.example.local"]
  servers = ["192.0.2.53", "fe80::1%eth0"]
}

network "net0" {
  name         = "eth0"
  type         = "veth"
  bridge       = "vmbr0"
  firewall     = true
  mac_address  = "BC:24:11:BB:F1:46"
  mtu          = 1500
  ip           = "192.0.2.10/24"
  gateway      = "192.0.2.1"
  ip6          = "2001:db8::10/64"
  gateway6     = "2001:db8::1"
  vlan_tag     = 100
  trunks       = [10, 20]
  rate_limit   = 12.5
  link_down    = false
  host_managed = false
}

network "net1" {
  name   = "eth1"
  bridge = "vmbr1"
  ip     = "dhcp"
  ip6    = "auto"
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

lxc {
  cgroup2 {
    devices_allow = ["c 10:200 rwm", "c 226:128 rw"]
    devices_deny  = ["b *:* m"]
  }
}

bootstrap {
  timeout = 600

  variables = {
    GREETING = "not booted"
    PORT     = 22
    DEBUG    = false
  }

  internet {
    check   = true
    host    = "example.org"
    timeout = 60
  }

  # prepend, then the list, then append (the lists of every included file are added up)
  chroot_prepend = ["echo before the chroot list"]

  chroot = [
    <<-EOT
    echo "{{ GREETING }}"
    dnf -y install epel-release
    EOT
  ]

  chroot_append = ["echo after the chroot list"]

  boot_prepend = [
    <<-EOT
    echo "{{ PORT }}"
    EOT
  ]

  boot = [
    <<-EOT
    systemctl enable --now chronyd
    EOT
  ]

  boot_append = ["systemctl is-active chronyd"]
}
