"""Names and tables accepted by the Proxmox VE firewall.

Generated from the ``protocols.json`` and ``services.json`` data files that ship with the Proxmox
VE firewall (``proxmox-firewall-data``) and from the macro and ICMP type tables of ``pve-firewall``
(``PVE/Firewall.pm``). The protocol and service lookups are case-sensitive; macro names are
matched case-insensitively by Proxmox.
"""

# Protocol names, e.g. tcp, udp, icmp.
PROTOCOL_NAMES = frozenset(
    {
        "ah", "ax.25", "dccp", "ddp", "egp", "eigrp", "encap", "esp", "etherip", "ethernet",
        "fc", "ggp", "gre", "hip", "hmp", "hopopt", "icmp", "icmpv6", "idpr-cmtp", "idrp",
        "igmp", "igp", "ip", "ipcomp", "ipencap", "ipip", "ipv6", "ipv6-frag", "ipv6-icmp",
        "ipv6-nonxt", "ipv6-opts", "ipv6-route", "isis", "iso-tp4", "l2tp", "manet",
        "mobility-header", "mpls-in-ip", "ospf", "pim", "pup", "rdp", "rohc", "rspf",
        "rsvp", "sctp", "shim6", "skip", "st", "tcp", "udp", "udplite", "vmtp", "vrrp",
        "wesp", "xns-idp", "xtp",
    }
)

# Protocol numbers (as strings), e.g. 6 for tcp.
PROTOCOL_NUMBERS = frozenset(
    {
        "0", "1", "2", "3", "4", "5", "6", "8", "9", "12", "17", "20", "22", "27", "29",
        "33", "36", "37", "38", "41", "43", "44", "45", "46", "47", "50", "51", "57", "58",
        "59", "60", "73", "81", "88", "89", "93", "94", "97", "98", "103", "108", "112",
        "115", "124", "132", "133", "135", "136", "137", "138", "139", "140", "141", "142",
        "143",
    }
)

# Service names, e.g. http, ssh, domain.
SERVICE_NAMES = frozenset(
    {
        "acr-nema", "afpovertcp", "afs3-bos", "afs3-callback", "afs3-fileserver",
        "afs3-kaserver", "afs3-prserver", "afs3-rmtsys", "afs3-update", "afs3-vlserver",
        "afs3-volser", "amanda", "amandaidx", "amidxtape", "amqp", "amqps", "asf-rmcp",
        "asp", "auth", "authentication", "babel", "bacula-dir", "bacula-fd", "bacula-sd",
        "bbs", "bgp", "bgpd", "biff", "binkp", "bootpc", "bootps", "canna", "cfengine",
        "chargen", "cisco-sccp", "clc-build-daemon", "Clearcase", "clearcase", "cmd",
        "cmip-agent", "cmip-man", "coap", "coaps", "codaauth2", "codasrv", "codasrv-se",
        "comsat", "csync2", "cvspserver", "daap", "datametrics", "daytime", "db-lsp",
        "dcap", "dhcpv6-client", "dhcpv6-server", "dicom", "dict", "dircproxy", "discard",
        "distcc", "domain", "domain-s", "echo", "epmap", "epmd", "exec", "f5-globalsite",
        "f5-iquery", "fax", "fido", "finger", "font-service", "freeciv", "fsp", "fspd",
        "ftp", "ftp-data", "ftps", "ftps-data", "gdomap", "gds-db", "gds_db", "git",
        "gnunet", "gnutella-rtr", "gnutella-svc", "gopher", "gpsd", "gris", "groupwise",
        "gsidcap", "gsiftp", "gsigatekeeper", "hkp", "hprop", "http", "http-alt", "https",
        "hylafax", "iax", "icp", "icpv2", "ident", "imap", "imap2", "imaps", "ingreslock",
        "ipp", "iprop", "ipsec-nat-t", "ipx", "ircd", "ircs-u", "isakmp", "iscsi-target",
        "isisd", "isns", "iso-tsap", "jabber-client", "jabber-server", "kamanda", "kdc",
        "kerberos", "kerberos-adm", "kerberos-iv", "kerberos-master", "kerberos-sec",
        "kerberos4", "kerberos5", "kerberos_master", "kermit", "klogin", "kpasswd",
        "krb-prop", "krb5", "krb5_prop", "krb_prop", "krcmd", "kshell", "l2f", "l2tp",
        "ldap", "ldaps", "ldp", "loc-srv", "login", "lotusnote", "lotusnotes", "lrrd",
        "mail", "mailq", "mdns", "microsoft-ds", "moira-db", "moira-update", "moira-ureg",
        "moira_db", "moira_update", "moira_ureg", "mon", "ms-sql-m", "ms-sql-s",
        "ms-wbt-server", "mtn", "munin", "mysql", "mysql-proxy", "nbd", "netbios-dgm",
        "netbios-ns", "netbios-ssn", "netstat", "nfs", "nicname", "nntp", "nntps", "nqs",
        "nrpe", "nsca", "ntalk", "ntp", "ntske", "null", "nut", "old-radacct", "old-radius",
        "omniorb", "openvpn", "ospf6d", "ospfapi", "ospfd", "passwd-server",
        "passwd_server", "pawserv", "pop-3", "pop3", "pop3s", "poppassd", "portmapper",
        "postgres", "postgresql", "predict", "printer", "proofd", "ptp-event",
        "ptp-general", "puppet", "qmqp", "qmtp", "qotd", "quote", "radacct", "radius",
        "radius-acct", "radmin-port", "readnews", "redis", "remctl", "ripd", "ripngd",
        "rmiregistry", "rmtcfg", "rootd", "route", "routed", "router", "rpc2portmap",
        "rplay", "rptp", "rsync", "rtcm-sc104", "rtsp", "sa-msg-port", "saft", "sane",
        "sane-port", "saned", "sge-execd", "sge-qmaster", "sge_execd", "sge_qmaster",
        "sgi-cad", "sgi-cmsd", "sgi-crsd", "sgi-gcd", "shell", "sieve", "silc", "sink",
        "sip", "sip-tls", "skkserv", "smtp", "smtps", "smux", "snmp", "snmp-trap",
        "snmptrap", "snntp", "snpp", "socks", "source", "spamd", "spooler", "ssh", "ssmtp",
        "submission", "submissions", "subversion", "sunrpc", "supfiledbg", "supfilesrv",
        "suucp", "svn", "svrloc", "syslog", "syslog-tls", "sysrqd", "systat", "tacacs",
        "talk", "tap", "tcpmux", "telnet", "telnets", "tfido", "tftp", "time", "timserver",
        "tinc", "tproxy", "tsap", "ttytst", "untp", "urd", "users", "uucp", "uucpd",
        "venus", "venus-se", "wais", "webcache", "webmin", "who", "whod", "whois", "wnn6",
        "www", "x11", "x11-0", "x11-1", "x11-2", "x11-3", "x11-4", "x11-5", "x11-6",
        "x11-7", "xdmcp", "xfs", "xinetd", "xmms2", "xmpp-client", "xmpp-server", "xtel",
        "xtelw", "z3950", "zabbix-agent", "zabbix-trapper", "zebra", "zebrasrv",
        "zephyr-clt", "zephyr-hm", "zephyr-srv", "zope", "zope-ftp", "zserv",
    }
)

# Firewall macros, e.g. DNS, SSH, DHCPv6.
MACRO_NAMES = frozenset(
    {
        "Amanda", "Auth", "BGP", "BitTorrent", "BitTorrent32", "CVS", "Ceph", "Citrix",
        "DAAP", "DCC", "DHCPfwd", "DHCPv6", "DNS", "Distcc", "FTP", "Finger", "GNUnet",
        "GRE", "Git", "HKP", "HTTP", "HTTPS", "ICPV2", "ICQ", "IMAP", "IMAPS", "IPIP",
        "IPsec", "IPsecah", "IPsecnat", "IRC", "Jetdirect", "L2TP", "LDAP", "LDAPS", "MDNS",
        "MSNP", "MSSQL", "Mail", "Munin", "MySQL", "NNTP", "NNTPS", "NTP",
        "NeighborDiscovery", "OSPF", "OpenVPN", "PCA", "PMG", "POP3", "POP3S", "PPtP",
        "Ping", "PostgreSQL", "Printer", "RDP", "RIP", "RNDC", "Razor", "Rdate", "Rsync",
        "SANE", "SMB", "SMBswat", "SMTP", "SMTPS", "SNMP", "SPAMD", "SPICEproxy", "SSH",
        "SVN", "SixXS", "Squid", "Submission", "Syslog", "TFTP", "Telnet", "Telnets",
        "Time", "Trcrt", "VNC", "VNCL", "Web", "Webcache", "Webmin", "Whois",
    }
)

# ICMP type names for rules with proto icmp.
ICMP_TYPE_NAMES = frozenset(
    {
        "TOS-host-redirect", "TOS-host-unreachable", "TOS-network-redirect",
        "TOS-network-unreachable", "address-mask-reply", "address-mask-request", "any",
        "communication-prohibited", "destination-unreachable", "echo-reply", "echo-request",
        "fragmentation-needed", "host-precedence-violation", "host-prohibited",
        "host-redirect", "host-unknown", "host-unreachable", "ip-header-bad",
        "network-prohibited", "network-redirect", "network-unknown", "network-unreachable",
        "parameter-problem", "port-unreachable", "precedence-cutoff",
        "protocol-unreachable", "redirect", "required-option-missing",
        "router-advertisement", "router-solicitation", "source-quench",
        "source-route-failed", "time-exceeded", "timestamp-reply", "timestamp-request",
        "ttl-zero-during-reassembly", "ttl-zero-during-transit",
    }
)

# ICMPv6 type names for rules with proto icmpv6 or ipv6-icmp.
ICMPV6_TYPE_NAMES = frozenset(
    {
        "address-unreachable", "bad-header", "beyond-scope", "communication-prohibited",
        "destination-unreachable", "echo-reply", "echo-request", "failed-policy",
        "neighbor-advertisement", "neighbor-solicitation", "neighbour-advertisement",
        "neighbour-solicitation", "no-route", "packet-too-big", "parameter-problem",
        "port-unreachable", "redirect", "reject-route", "router-advertisement",
        "router-solicitation", "time-exceeded", "ttl-zero-during-reassembly",
        "ttl-zero-during-transit", "unknown-header-type", "unknown-option",
    }
)
