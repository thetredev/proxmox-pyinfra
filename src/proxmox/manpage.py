"""The manual page ``proxmox(1)``, generated from the command line definition and ``configs/*.hcl``.

``src/proxmox/data/proxmox.1`` is the generated file; it is committed (and part of the wheel), and
``proxmox doc`` shows it with ``man``. A test fails when it is out of date. Regenerate it with::

    uv run python -m proxmox.manpage

The command section comes from the argparse tree (``cli.parser.build_parser``), the configuration
section from the comments of the HCL2 reference files in ``configs/``, so neither is written twice.
"""

import argparse
import sys
from importlib.metadata import version as installed_version
from pathlib import Path

from proxmox import config
from proxmox.cli.parser import build_parser

PAGE = Path(__file__).parent / "data" / "proxmox.1"
CONFIGS = Path(__file__).parents[2] / "configs"
_GLOBAL_OPTIONS = frozenset({"-h", "-v", "-q", "--debug", "--log-file", "-f", "-y"})
_BANNER = "## ===="

ENVIRONMENT = (
    (config.ENV_HOST, "the node: a host name, `host:port` or an https:// URL"),
    (config.ENV_USER, "the API user, e.g. root@pam"),
    (config.ENV_TOKEN_NAME, "the name of the API token"),
    (config.ENV_TOKEN_VALUE, "the secret of the API token (must come from the same place as PROXMOX_HOST)"),
    (config.ENV_VERIFY_SSL, "true (default) or false: verify the node's TLS certificate"),
    (config.ENV_CA_BUNDLE, "a PEM file to verify the node's certificate with"),
    (config.ENV_SSH_PUBKEY, "the PUBLIC key file of the SSH login to the node; the private key must be in the agent"),
    (config.ENV_SSH_USER, "the SSH user (default root)"),
    (config.ENV_SSH_PORT, "the SSH port (default 22)"),
)


def escape(text: str) -> str:
    """``text`` for roff: backslashes and hyphens are escaped, a leading ``.`` or ``'`` is protected."""
    escaped = text.replace("\\", "\\e").replace("-", "\\-")
    return f"\\&{escaped}" if escaped.startswith((".", "'")) else escaped


def _option_label(action: argparse.Action) -> str:
    names = ", ".join(f"\\fB{escape(name)}\\fR" for name in action.option_strings)
    if action.nargs == 0:
        return names
    metavar = action.metavar or (action.dest.upper() if action.choices is None else "|".join(map(str, action.choices)))
    return f"{names} \\fI{escape(str(metavar))}\\fR"


def _is_global(action: argparse.Action) -> bool:
    return bool(action.option_strings) and action.option_strings[0] in _GLOBAL_OPTIONS


def _usage(parser: argparse.ArgumentParser) -> str:
    own = [action for action in parser._actions if action.option_strings and not _is_global(action)]
    parts = [str(parser.prog)]
    if own:
        parts.append("[OPTIONS]")
    for action in parser._actions:
        if not action.option_strings and not isinstance(action, argparse._SubParsersAction):
            name = str(action.metavar or action.dest)
            parts.append(f"[{name}]" if action.nargs == "?" else name)
    return " ".join(parts)


def _text(help_text: str | None) -> str:
    return escape((help_text or "").replace("%%", "%"))


def _leaf_section(parser: argparse.ArgumentParser) -> list[str]:
    lines = [f'.SS "{escape(parser.prog)}"', ".nf", escape(_usage(parser)), ".fi", ".PP", _text(parser.description)]
    for action in parser._actions:
        if _is_global(action) or isinstance(action, argparse._SubParsersAction):
            continue
        label = (
            _option_label(action) if action.option_strings else f"\\fI{escape(str(action.metavar or action.dest))}\\fR"
        )
        lines += [".TP", label, _text(action.help)]
    return lines


def _walk(parser: argparse.ArgumentParser) -> list[argparse.ArgumentParser]:
    """The commands below ``parser`` (those that do something), each once, in definition order."""
    found = [parser] if parser.get_default("run") is not None else []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            seen: set[int] = set()
            for child in action.choices.values():
                if id(child) not in seen:
                    seen.add(id(child))
                    found += _walk(child)
    return found


def _global_section(parser: argparse.ArgumentParser) -> list[str]:
    lines: list[str] = []
    for action in parser._actions:
        if _is_global(action):
            lines += [".TP", _option_label(action), _text(action.help)]
    return lines


def hcl_reference(path: Path) -> list[str]:
    """A reference file as roff: its ``## ====`` banners become sub-headings, the rest is shown as it is."""
    source = path.read_text(encoding="utf-8").splitlines()
    lines = [".nf"]
    position = 0
    while position < len(source):
        line = source[position]
        if line.startswith(_BANNER) and position + 2 < len(source) and source[position + 2].startswith(_BANNER):
            lines += [".fi", f'.SS "{escape(source[position + 1].removeprefix("##").strip())}"', ".nf"]
            position += 3
            continue
        lines.append(escape(line[3:] if line.startswith("## ") else line.removeprefix("##")))
        position += 1
    return [*lines, ".fi"]


def build_manpage(configs: Path | None = None) -> str:
    """The whole page as roff text (``configs``: the directory of the reference files)."""
    parser = build_parser()
    configs = CONFIGS if configs is None else configs
    out = [
        '.\\" Generated by `python -m proxmox.manpage` from the CLI definition and configs/*.hcl; do not edit.',
        f'.TH PROXMOX 1 "" "proxmox\\-cli {escape(installed_version("proxmox-cli"))}" "proxmox\\-cli manual"',
        ".SH NAME",
        "proxmox \\- manage Proxmox VE containers from HCL2 definitions",
        ".SH SYNOPSIS",
        ".B proxmox",
        "[\\fIoptions\\fR] \\fICOMMAND\\fR [\\fISUBCOMMAND\\fR] [\\fIarguments\\fR]",
        ".SH DESCRIPTION",
        _text(parser.description),
        ".PP",
        "Options and arguments of a command may come in any order; the options of every command work anywhere.",
        ".SH OPTIONS OF EVERY COMMAND",
        *_global_section(parser),
        ".SH COMMANDS",
    ]
    for leaf in _walk(parser):
        out += _leaf_section(leaf)
    out += [
        ".SH ENVIRONMENT",
        "Read from the environment and from a \\fI.env\\fR file in the working directory (the file wins).",
    ]
    for name, text in ENVIRONMENT:
        out += [".TP", f"\\fB{escape(name)}\\fR", _text(text)]
    out += [
        ".SH FILES",
        ".TP",
        "\\fI.env\\fR",
        "Settings of the working directory; keep it readable by you only.",
        ".TP",
        "\\fI$XDG_CONFIG_HOME/proxmox/plan.key\\fR",
        "The key that signs diff files (default \\fI~/.config/proxmox/plan.key\\fR), "
        "created by the first \\fB\\-\\-output\\fR.",
        ".SH EXIT STATUS",
        ".TP",
        "0",
        "Success.",
        ".TP",
        "1",
        "A failure the user can act on (\\fBerror: ...\\fR); also a plan that cannot be applied, a failed check.",
        ".TP",
        "2",
        "An internal error (\\fB\\-\\-debug\\fR shows where).",
        ".TP",
        "130",
        "Interrupted (Ctrl\\-C).",
    ]
    for reference in sorted(configs.glob("*.hcl")):
        out += [f'.SH "CONFIGURATION FILE {escape(reference.name)}"', *hcl_reference(reference)]
    out += [".SH SEE ALSO", "\\fBpyinfra\\fR(1), \\fBpct\\fR(1), \\fBssh\\-agent\\fR(1)"]
    return "\n".join(out) + "\n"


def main() -> int:
    PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAGE.write_text(build_manpage(), encoding="utf-8")
    print(f"wrote {PAGE}", file=sys.stderr)  # noqa: T201 - a generator script, not library output
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
