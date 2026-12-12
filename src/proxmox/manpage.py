"""The manual pages, generated from the command line definition and ``configs/*.hcl``.

Three pages are committed (and part of the wheel) in ``src/proxmox/data/``:

- ``proxmox.1``: the command line (``proxmox man cli``), from the argparse tree (``cli.parser.build_parser``);
- ``proxmox.ct.1`` and ``proxmox.vm.1``: the HCL2 definitions of a container and of a virtual machine
  (``proxmox man ct`` / ``proxmox man vm``), from the comments of ``configs/ct.hcl`` and ``configs/vm.hcl``.

``proxmox man`` (no argument) shows all three in one page, built at run time from the committed files
(``combined_page``). The configs are not installed with the package, so the definition pages cannot be
built at run time. A test fails when a committed page is out of date. Regenerate them with::

    uv run python -m proxmox.manpage
"""

import argparse
import sys
from importlib.metadata import version as installed_version
from pathlib import Path

from proxmox import config
from proxmox.cli.parser import build_parser

DATA = Path(__file__).parent / "data"
PAGE = DATA / "proxmox.1"
CONFIGS = Path(__file__).parents[2] / "configs"
# the definition pages: the reference file, what the description calls the definition, the heading of the combined page
SPECIFICATIONS = {
    "ct": ("ct.hcl", "a container (CT)", "CONTAINER DEFINITION"),
    "vm": ("vm.hcl", "a virtual machine (VM)", "VIRTUAL MACHINE DEFINITION"),
}
_GLOBAL_OPTIONS = frozenset({"-h", "-v", "-q", "--debug", "--log-file", "-f", "-y"})
_BANNER = "## ===="
_COMMENT = '.\\" '

ENVIRONMENT = (
    (config.ENV_HOST, "the node: a host name, `host:port` or an https:// URL"),
    (config.ENV_USER, "the API user, e.g. root@pam"),
    (config.ENV_TOKEN_NAME, "the name of the API token"),
    (config.ENV_TOKEN_VALUE, "the secret of the API token (must come from the same place as PROXMOX_HOST)"),
    (config.ENV_VERIFY_SSL, "true (default) or false: verify the node's TLS certificate"),
    (config.ENV_CA_BUNDLE, "a PEM file to verify the node's certificate with"),
    (
        config.ENV_SSL_FINGERPRINT,
        "the SHA-256 of the node's certificate (colons optional): checked on every connection",
    ),
    (config.ENV_SSH_PUBKEY, "the PUBLIC key file of the SSH login to the node; the private key must be in the agent"),
    (config.ENV_SSH_USER, "the SSH user (default root)"),
    (config.ENV_SSH_PORT, "the SSH port (default 22)"),
)


def escape(text: str) -> str:
    """``text`` for roff: backslashes and hyphens are escaped, a leading ``.`` or ``'`` is protected."""
    escaped = text.replace("\\", "\\e").replace("-", "\\-")
    return f"\\&{escaped}" if escaped.startswith((".", "'")) else escaped


def page_files() -> dict[str, Path]:
    """The committed page of every kind: ``cli``, ``ct``, ``vm``."""
    return {"cli": PAGE, **{kind: DATA / f"proxmox.{kind}.1" for kind in SPECIFICATIONS}}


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


def _header(name: str, title: str) -> list[str]:
    version = escape(installed_version("proxmox-cli"))
    return [
        f"{_COMMENT}Generated by `python -m proxmox.manpage` from the CLI definition and configs/*.hcl; do not edit.",
        f'.TH {name} 1 "" "proxmox\\-cli {version}" "{title}"',
    ]


def build_manpage() -> str:
    """The command line page as roff text (``proxmox man cli``)."""
    parser = build_parser()
    out = [
        *_header("PROXMOX", "proxmox\\-cli manual"),
        ".SH NAME",
        "proxmox \\- manage Proxmox VE containers and virtual machines from HCL2 definitions",
        ".SH SYNOPSIS",
        ".B proxmox",
        "[\\fIoptions\\fR] \\fICOMMAND\\fR [\\fISUBCOMMAND\\fR] [\\fIarguments\\fR]",
        ".SH DESCRIPTION",
        _text(parser.description),
        ".PP",
        "Options and arguments of a command may come in any order; the options of every command work anywhere.",
        ".PP",
        "The definition files are described by \\fBproxmox man ct\\fR and \\fBproxmox man vm\\fR.",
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
        ".SH SEE ALSO",
        "\\fBpyinfra\\fR(1), \\fBpct\\fR(1), \\fBssh\\-agent\\fR(1)",
    ]
    return "\n".join(out) + "\n"


def build_specification(kind: str, configs: Path | None = None) -> str:
    """The page of one definition kind (``ct`` or ``vm``) as roff text, from its reference file in ``configs``."""
    file_name, noun, _heading = SPECIFICATIONS[kind]
    reference = (CONFIGS if configs is None else configs) / file_name
    name = f"proxmox.{kind}"
    out = [
        *_header(name.upper(), "proxmox\\-cli manual"),
        ".SH NAME",
        f"{escape(name)} \\- the HCL2 definition of {escape(noun)}",
        ".SH DESCRIPTION",
        f"The options of a {escape(kind.upper())} definition file ({escape(file_name)}), with what each one does. "
        f"The commands `proxmox {escape(kind)} validate`, `plan`, `apply` and `init` read such a file.",
        ".SH OPTIONS",
        *hcl_reference(reference),
        ".SH SEE ALSO",
        "\\fBproxmox\\fR(1)",
    ]
    return "\n".join(out) + "\n"


def build_specifications(configs: Path | None = None) -> dict[str, str]:
    """The definition pages by kind (``ct``, ``vm``)."""
    return {kind: build_specification(kind, configs) for kind in SPECIFICATIONS}


def combined_page(texts: dict[str, str]) -> str:
    """One page for ``proxmox man``: the command line page, with the definition pages after its options.

    ``texts`` holds the committed pages by kind (``cli``, ``ct``, ``vm``). Each definition page is added
    under its own heading, its sections one level down, without its ``SEE ALSO``; the command line page's
    ``SEE ALSO`` stays last.
    """
    lines = texts["cli"].splitlines()
    position = lines.index(".SH SEE ALSO")
    out = lines[:position]
    for kind, (_file, _noun, heading) in SPECIFICATIONS.items():
        page = texts[kind].splitlines()
        body = page[next(i for i, line in enumerate(page) if line.startswith(".TH ")) + 1 :]
        body = body[: body.index(".SH SEE ALSO")] if ".SH SEE ALSO" in body else body  # the page's own, not this one's
        out.append(f'.SH "{heading}"')
        out += [
            ".SS " + line.removeprefix(".SH ") if line.startswith(".SH ") else line
            for line in body
            if not line.startswith(_COMMENT)
        ]
    return "\n".join([*out, *lines[position:]]) + "\n"


def main(pages: dict[str, Path] | None = None) -> int:
    """Write the three committed pages (``pages``: the paths by kind; the default is the committed files)."""
    targets = page_files() if pages is None else pages
    texts = {"cli": build_manpage(), **build_specifications()}
    for kind, path in targets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(texts[kind], encoding="utf-8")
        print(f"wrote {path}", file=sys.stderr)  # noqa: T201 - a generator script, not library output
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover
