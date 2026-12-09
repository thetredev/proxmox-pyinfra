import pytest

from hcl_helpers import parse
from proxmox.config import ConfigError
from proxmox.ct_validation import render_script, validate_ct_config
from proxmox.scalars import apply_operator

# The text of https://yaml-multiline.info
SITE = (
    "Several lines of text,\n"
    "with some \"quotes\" of various 'types',\n"
    "and also a blank line:\n"
    "\n"
    "and some text with\n"
    "  extra indentation\n"
    "on the next line,\n"
    "plus another line at the end.\n"
    "\n"
    "\n"
)
LITERAL = SITE.rstrip("\n")
FOLDED = (
    "Several lines of text, with some \"quotes\" of various 'types', and also a blank line:\n"
    "and some text with\n"
    "  extra indentation\n"
    "on the next line, plus another line at the end."
)


@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        ("|", LITERAL + "\n"),
        ("|-", LITERAL),
        ("|+", LITERAL + "\n\n\n"),
        (">", FOLDED + "\n"),
        (">-", FOLDED),
        (">+", FOLDED + "\n\n\n"),
        ("+|"[::-1], LITERAL + "\n\n\n"),  # "|+": same thing, spelled out
    ],
)
def test_the_block_scalars_of_the_site(operator, expected):
    assert apply_operator(SITE, operator, "ctx") == expected


def test_a_value_without_a_final_line_break_gets_none_from_clip():
    assert apply_operator("a\nb", "|", "ctx") == "a\nb"  # an HCL heredoc has none
    assert apply_operator("a\nb", ">", "ctx") == "a b"
    assert apply_operator("a\nb\n", ">", "ctx") == "a b\n"
    assert apply_operator("a\nb\n\n", ">", "ctx") == "a b\n"
    assert apply_operator("a\nb\n\n", ">+", "ctx") == "a b\n\n"


def test_folding_rules():
    fold = lambda text: apply_operator(text, ">-", "ctx")  # noqa: E731
    assert fold("a\nb") == "a b"
    assert fold("a\n\nb") == "a\nb"  # a blank line is a line break
    assert fold("a\n\n\nb") == "a\n\nb"
    assert fold("a\n  b\nc") == "a\n  b\nc"  # more indented lines are not folded
    assert fold("a\n\n  b\n\nc") == "a\n\n  b\n\nc"
    assert fold("\n\na\nb") == "\n\na b"  # leading empty lines stay
    assert fold("a\n\t b\nc") == "a\n\t b\nc"
    assert fold("a\r\nb") == "a b"


def test_literal_keeps_everything_inside():
    assert apply_operator("a\n\n  b\n", "|", "ctx") == "a\n\n  b\n"


def test_only_empty_lines():
    assert apply_operator("", "|", "ctx") == ""
    assert apply_operator("\n\n", "|", "ctx") == ""
    assert apply_operator("\n\n", "|-", "ctx") == ""
    assert apply_operator("\n\n", "|+", "ctx") == "\n\n"


@pytest.mark.parametrize(
    ("operator", "expected"),
    [("|2", "  deeper\nbase\n\n\nend"), ("|2-", "  deeper\nbase\n\n\nend"), ("|-2", "  deeper\nbase\n\n\nend")],
)
def test_the_indentation_indicator_removes_that_many_spaces(operator, expected):
    assert apply_operator("    deeper\n  base\n\n  \n  end", operator, "ctx") == expected


def test_the_indicator_works_with_folding():
    assert apply_operator("   a\n   b\n  c", ">2-", "ctx") == " a\n b\nc"


def test_a_line_less_indented_than_the_indicator_is_an_error():
    with pytest.raises(ConfigError, match=r"ctx: line 2 is indented less than the indentation indicator \(2\)"):
        apply_operator("  a\n b", "|2", "ctx")


@pytest.mark.parametrize("operator", ["|+-", "|12", "|0", ">-+", ">00"])
def test_a_bad_block_header_is_an_error(operator):
    with pytest.raises(ConfigError, match="is not a block scalar header"):
        apply_operator("x", operator, "ctx")


FLOW = (
    "\n  Several lines of text,\n  containing 'single quotes' and \"double quotes\".\n\n"
    "  A blank line is a newline.\n    Leading whitespace is ignored.\n"
)


def test_plain_folds_and_trims():
    assert apply_operator(FLOW, "plain", "ctx") == (
        "Several lines of text, containing 'single quotes' and \"double quotes\".\n"
        "A blank line is a newline. Leading whitespace is ignored."
    )
    assert apply_operator("  a  \n  b  ", "plain", "ctx") == "a b"
    assert apply_operator("one \\n two", "plain", "ctx") == "one \\n two"  # no escapes


def test_single_quoted_keeps_the_outer_whitespace_and_unescapes_quotes():
    assert apply_operator("\n a ''b''\n  c\n", "'", "ctx") == " a 'b' c "
    assert apply_operator("it''s \\n", "'", "ctx") == "it's \\n"


def test_double_quoted_has_escapes():
    text = r"a\tb\n\\ \"q\" \x41\u00e9\U0001F600 \_\N\L\P\e\a\b\v\f\r\/\ z"
    expected = 'a\tb\n\\ "q" A\u00e9\U0001f600 \xa0\x85' + chr(0x2028) + chr(0x2029) + "\x1b\a\b\v\f\r/ z"
    assert apply_operator(text, '"', "ctx") == expected


def test_double_quoted_escaped_line_breaks_join_lines():
    assert apply_operator("esc \\\n   aped, and  \\\n\n  more", '"', "ctx") == "esc aped, and  \nmore"
    assert apply_operator("a\n \n b", '"', "ctx") == "a\nb"
    assert apply_operator("a  \n  b", '"', "ctx") == "a b"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("a\\", "ends with a backslash"),
        ("\\q", r"unknown escape \\q"),
        ("\\x4", "needs 2 hexadecimal digits"),
        ("\\u12G4", "needs 4 hexadecimal digits"),
        ("\\U00110000", "is not a character"),
        ("\\ud800", "is not a character"),
    ],
)
def test_bad_escapes(text, message):
    with pytest.raises(ConfigError, match=message):
        apply_operator(text, '"', "ctx")


def test_a_nul_in_the_result_is_an_error():
    with pytest.raises(ConfigError, match="contains a NUL"):
        apply_operator("a\\0b", '"', "ctx")
    with pytest.raises(ConfigError, match="contains a NUL"):
        apply_operator("a\\x00b", '"', "ctx")


# --- in a script -------------------------------------------------------------------------------

PACKAGES = "bash-completion\nnet-tools\n\n  vim"


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("dnf -y install {{ P >- }}", "dnf -y install bash-completion net-tools\n\n  vim"),
        ("x {{P>}} y", "x bash-completion net-tools\n\n  vim y"),
        ("x {{ P|- }}", "x " + PACKAGES),
        ("x {{ P | }}", "x " + PACKAGES),
        ("x {{ P plain }}", "x bash-completion net-tools\nvim"),
        ("x {{ P plain}}", "x bash-completion net-tools\nvim"),
        ("x {{ P ' }}", "x bash-completion net-tools\nvim"),
        ('x {{ P " }}', "x bash-completion net-tools\nvim"),
        ("x {{ P }}", "x " + PACKAGES),  # no operator: as it is
        ("x \\{{ P > }}", "x {{ P > }}"),  # escaped: literal, with the operator
        ("x {{ Pplain }}", None),  # that is a variable named Pplain
    ],
)
def test_operators_in_a_script(script, expected):
    variables = {"P": PACKAGES}
    if expected is None:
        with pytest.raises(ConfigError, match="Pplain"):
            render_script(script, variables, "boot #1")
    else:
        assert render_script(script, variables, "boot #1") == expected


def test_the_user_example():
    block = parse(
        'hostname = "x"\n'
        "bootstrap {\n  variables = {\n    PACKAGES = <<-EOT\n    bash-completion\n    net-tools\n    vim\n"
        "    EOT\n  }\n"
        '  chroot = ["dnf -y install {{ PACKAGES > }}"]\n}\n'
    )
    validate_ct_config(block)
    variables = block["bootstrap"][0]["variables"]
    assert render_script(block["bootstrap"][0]["chroot"][0], variables, "chroot #1") == (
        "dnf -y install bash-completion net-tools vim"
    )


def test_a_bad_operator_is_reported_by_validate_with_where():
    text = 'hostname = "x"\nbootstrap {\n  variables = { P = "a" }\n  boot = ["echo {{ P |12 }}"]\n}\n'
    with pytest.raises(ConfigError, match=r"bootstrap: boot #1, \{\{ P \|12 \}\}: '\|12' is not a block scalar header"):
        validate_ct_config(parse(text))
