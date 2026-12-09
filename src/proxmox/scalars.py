"""YAML's multiline scalar styles (https://yaml-multiline.info) for ``{{ NAME <operator> }}`` in bootstrap scripts.

A variable's value is a piece of text (often an HCL heredoc). The operator after the name says how that text
is read, with the rules YAML has for scalars:

Block scalars: the value is the content of the block (the heredoc already lost its indentation).
    ``|``      literal: line breaks stay.
    ``>``      folded: a line break between two lines becomes a space, a blank line becomes a line break,
               and lines that start with whitespace ("more indented") are not folded.
    chomping   after the style: nothing (clip: one line break at the end, if the value ends with one),
               ``-`` (strip: none) or ``+`` (keep: all of them). Counted in the value as it is: an HCL
               heredoc drops its last line break, a quoted string keeps what it has.
    indent     a digit 1-9 after the style (before or after the chomping sign): that many leading spaces
               are removed from every line, as YAML's indentation indicator does.
Flow scalars: the value is the text between the quotes.
    ``plain``  line folding (a line break becomes a space, a blank line a line break), whitespace around
               the line breaks goes, and so does leading and trailing whitespace.
    ``'``      the same as plain, but whitespace at both ends stays, and ``''`` is a single quote.
    ``"``      like ``'``, plus YAML's escapes (``\\n``, ``\\t``, ``\\\\``, ``\\"``, ``\\xNN``, ``\\uNNNN``, ...);
               a backslash at the end of a line joins it to the next one without a space.

A result may not contain a NUL character.
"""

import re

from proxmox.config import ConfigError

OPERATOR = r"[|>][+\-0-9]*|['\"]"  # the symbols; the word ``plain`` is matched apart from them (it needs a space)
PLAIN = "plain"

_ESCAPES = {
    "0": "\0",
    "a": "\a",
    "b": "\b",
    "t": "\t",
    "\t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\x85",
    "_": "\xa0",
    "L": chr(0x2028),
    "P": chr(0x2029),
}
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}
_HEX = re.compile(r"[0-9A-Fa-f]+")


def apply_operator(value: str, operator: str, context: str) -> str:
    """``value`` read in the scalar style ``operator`` names; ConfigError (with ``context`` first) if it cannot be."""
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    if operator[0] in "|>":
        result = _block(text, operator, context)
    elif operator == PLAIN:
        result = _flow(text, escapes=False, context=context).strip(" \t\n")
    elif operator == "'":
        result = _flow(text, escapes=False, context=context).replace("''", "'")
    else:
        result = _flow(text, escapes=True, context=context)
    if "\0" in result:
        raise ConfigError(f"{context}: the result contains a NUL character")
    return result


# --- block scalars ---------------------------------------------------------------------------


def _block(text: str, operator: str, context: str) -> str:
    chomp, indent = _header(operator, context)
    terminated = text.endswith("\n")
    lines = text.split("\n")
    if terminated:
        lines.pop()
    lines = [_dedent(line, indent, number, context) for number, line in enumerate(lines, start=1)]

    empty = 0  # empty lines at the end
    while lines and lines[-1] == "":
        lines.pop()
        empty += 1
    breaks = empty + (1 if terminated else 0)  # line breaks after the last line with content
    if chomp == "-":
        breaks = 0
    elif chomp == "":
        breaks = min(breaks, 1)
    if not lines:  # nothing but empty lines, each with its line break
        return "\n" * empty if chomp == "+" else ""
    body = "\n".join(lines) if operator[0] == "|" else _folded(lines)
    return body + "\n" * breaks


def _header(operator: str, context: str) -> tuple[str, int]:
    """The chomping sign (``""``, ``-``, ``+``) and the indentation of a block scalar header like ``|2-``."""
    signs = [c for c in operator[1:] if c in "+-"]
    digits = [c for c in operator[1:] if c.isdigit()]
    if len(signs) > 1 or len(digits) > 1 or "0" in digits:
        raise ConfigError(
            f"{context}: {operator!r} is not a block scalar header "
            "(| or >, then at most one of + - and at most one digit 1-9)"
        )
    return (signs[0] if signs else ""), (int(digits[0]) if digits else 0)


def _dedent(line: str, indent: int, number: int, context: str) -> str:
    if not indent or line.startswith(" " * indent):
        return line[indent:]
    if not line.strip(" "):
        return ""  # an empty line may be shorter than the indentation
    raise ConfigError(f"{context}: line {number} is indented less than the indentation indicator ({indent})")


def _folded(lines: list[str]) -> str:
    """Fold the lines of a ``>`` block (no empty line at its end)."""
    out = ""
    seen = False  # a line with content came before
    empty = 0
    previous = ""
    for line in lines:
        if line == "":
            empty += 1
            continue
        if not seen:
            out = "\n" * empty + line
        elif line[0] in " \t" or previous[0] in " \t":  # a more indented line: its breaks stay
            out += "\n" * (empty + 1) + line
        else:
            out += (" " if empty == 0 else "\n" * empty) + line
        seen, empty, previous = True, 0, line
    return out


# --- flow scalars ----------------------------------------------------------------------------


def _flow(text: str, *, escapes: bool, context: str) -> str:
    """Line folding of a quoted or plain scalar (and, if ``escapes``, the escapes of a double-quoted one)."""
    out: list[str] = []
    white = ""  # whitespace that is content unless a line break follows
    i, size = 0, len(text)

    def skip_white(at: int) -> int:
        while at < size and text[at] in " \t":
            at += 1
        return at

    while i < size:
        char = text[i]
        if char in " \t":
            white += char
            i += 1
        elif char == "\n":
            white = ""  # whitespace before a line break goes
            i = skip_white(i + 1)
            blanks = 0
            while i < size and text[i] == "\n":
                blanks += 1
                i = skip_white(i + 1)
            out.append("\n" * blanks if blanks else " ")
        elif escapes and char == "\\":
            out.append(white)
            white = ""
            i = _escape(text, i, out, context, skip_white)
        else:
            out.append(white + char)
            white = ""
            i += 1
    out.append(white)
    return "".join(out)


def _escape(text: str, start: int, out: list[str], context: str, skip_white) -> int:
    """Handle the escape at ``text[start]`` (a backslash); the index after it."""
    if start + 1 >= len(text):
        raise ConfigError(f"{context}: the text ends with a backslash")
    char = text[start + 1]
    if char == "\n":  # an escaped line break joins the lines, and leading whitespace of the next goes
        i = skip_white(start + 2)
        while i < len(text) and text[i] == "\n":
            out.append("\n")
            i = skip_white(i + 1)
        return i
    if char in _ESCAPES:
        out.append(_ESCAPES[char])
        return start + 2
    if char in _HEX_ESCAPES:
        width = _HEX_ESCAPES[char]
        digits = text[start + 2 : start + 2 + width]
        if len(digits) != width or not _HEX.fullmatch(digits):
            raise ConfigError(f"{context}: \\{char} needs {width} hexadecimal digits")
        code = int(digits, 16)
        if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
            raise ConfigError(f"{context}: \\{char}{digits} is not a character")
        out.append(chr(code))
        return start + 2 + width
    raise ConfigError(f"{context}: unknown escape \\{char}")
