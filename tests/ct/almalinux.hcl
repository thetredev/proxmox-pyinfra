hostname      = "alma"
ostype        = "centos"
ostemplate    = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"
architecture  = "amd64"
unprivileged  = true
start_on_boot = true
boot          = true

description = <<-EOT
## Some AlmaLinux CT
EOT

features {
  nesting = true
}

cpu {
  cores = 1
}

memory {
  dedicated = 512
  swap      = 128
}

rootfs {
  storage       = "ct"
  size          = "8G"
  mount_options = ["discard", "lazytime", "noatime", "nosuid"]
}

mount_point "/srv" {
  storage       = "ct"
  size          = "1G"
  backup        = true
  mount_options = ["discard", "lazytime", "noatime", "nosuid"]
}

devices = ["/dev/net/tun"]

dns {
  domain = "infra.example.com"
}

network "net0" {
  name     = "eth0"
  bridge   = "vmbr0"
  firewall = true
  ip6      = "2001:db8::10/64"
  gateway6 = "2001:db8::2"
}

network "net1" {
  name     = "eth1"
  bridge   = "vmbr1"
  firewall = true
  ip       = "dhcp"
  ip6      = "dhcp"
}

firewall {
  enable = true
  radv   = false

  rule {
    type      = "in"
    action    = "ACCEPT"
    iface     = "net1"
    ipversion = 6
    proto     = "ipv6-icmp"
  }

  rule {
    type   = "in"
    action = "ACCEPT"
    iface  = "net1"
    macro  = "DNS"
  }

  rule {
    type      = "in"
    action    = "ACCEPT"
    iface     = "net0"
    ipversion = 6
    proto     = "udp"
    dest      = "2001:db8::10/128"
    dport     = 51820
  }

  rule {
    type   = "group"
    action = "http"
    iface  = "net1"
  }

  rule {
    type   = "in"
    action = "ACCEPT"
    iface  = "net1"
    macro  = "DNS"
  }

  rule {
    type   = "in"
    action = "ACCEPT"
    iface  = "net1"
    macro  = "DHCPv6"
  }
}

lxc {
  cgroup2 {
    # c 10:200 is /dev/net/tun; also deny mknod of block devices
    devices_allow = ["c 10:200 rwm"]
    devices_deny  = ["b *:* m"]
  }
}
