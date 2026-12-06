hostname = "app"
ostype = "centos"
ostemplate = "local:vztmpl/almalinux-9-default_20240911_amd64.tar.xz"

cpu {
  cores = 1
}

features {
  nesting = true
}

memory {
  dedicated = 512
}

rootfs {
  storage = "local-lvm"
  size    = "8G"
}

network "net0" {
  name   = "eth0"
  bridge = "vmbr0"
}
