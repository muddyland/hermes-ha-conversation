"""Tests for the markdown filter that cleans reply text for text-to-speech (speech.py)."""

from __future__ import annotations

import pytest

from custom_components.hermes_conversation.speech import MAX_HELD, MarkdownStripper, strip_markdown

CASES = [
    ("**Bold** and *italic* and `code`.", "Bold and italic and code."),
    ("# Heading\n- one\n- two\n* three", "Heading\none\ntwo\nthree"),
    ("- **Item**: value\n  - nested *x*\n\nDone.", "Item: value\nnested x\n\nDone."),
    ("See [the docs](https://example.com/a) now.", "See the docs now."),
    ("x [a](b) [c](d) y\n[e](f)", "x a c y\ne"),
    ("> quoted\n> more", "quoted\nmore"),
    ("~~gone~~ and __bold__ text", "gone and bold text"),
    ("Line one.\n\n## Title\nText with a trailing star*", "Line one.\n\nTitle\nText with a trailing star"),
    # Things that look like markup but are not are left alone.
    ("3 * 4 is 12, and -5 degrees.", "3 * 4 is 12, and -5 degrees."),
    ("-5 degrees", "-5 degrees"),
    ("a - b", "a - b"),
    ("ends with dash -", "ends with dash -"),
    ("1. First\n2. Second", "1. First\n2. Second"),
    ("my_var_name stays", "my_var_name stays"),
    ("array[0] is fine [not a link", "array[0] is fine [not a link"),
    ("Let me look that up.\n\n", "Let me look that up.\n\n"),
    ("", ""),
]


@pytest.mark.parametrize(("text", "spoken"), CASES)
def test_strip_markdown(text: str, spoken: str) -> None:
    """Markup is removed, ordinary punctuation is kept."""
    assert strip_markdown(text) == spoken


@pytest.mark.parametrize(("text", "spoken"), CASES)
@pytest.mark.parametrize("size", [1, 2, 3, 5, 7])
def test_stripper_gives_the_same_result_however_the_text_is_split(text: str, spoken: str, size: int) -> None:
    """Deltas arrive split anywhere, also in the middle of a marker or a link."""
    stripper = MarkdownStripper()
    pieces = [stripper.feed(text[i : i + size]) for i in range(0, len(text), size)]
    assert "".join(pieces) + stripper.flush() == spoken


def test_stripper_passes_plain_text_on_at_once() -> None:
    """Nothing is held back from ordinary sentences, so streaming speech is not delayed."""
    stripper = MarkdownStripper()
    assert [stripper.feed(piece) for piece in ("Let me look ", "that up.", "\n", "\n", "It is sunny")] == [
        "Let me look ",
        "that up.",
        "\n",
        "\n",
        "It is sunny",
    ]
    assert stripper.flush() == ""


def test_stripper_holds_only_what_it_cannot_judge_yet() -> None:
    """An open link, a trailing asterisk and a line of only marker characters wait for more text."""
    stripper = MarkdownStripper()
    assert stripper.feed("See [the") == "See "
    assert stripper.feed(" docs](https://exa") == ""
    assert stripper.feed("mple.com) now **") == "the docs now "
    assert stripper.feed("really**.\n-") == "really.\n"
    assert stripper.feed(" last") == "last"
    assert stripper.flush() == ""


def test_stripper_gives_up_on_a_bracket_that_never_becomes_a_link() -> None:
    """A stray "[" delays text by at most MAX_HELD characters."""
    stripper = MarkdownStripper()
    assert stripper.feed("a [" + "x" * MAX_HELD) == "a [" + "x" * MAX_HELD


def test_stripper_starts_on_a_new_line_after_flush() -> None:
    """After a tool call the next text is a new message, so a marker at its start is a marker."""
    stripper = MarkdownStripper()
    assert stripper.feed("Checking") + stripper.flush() == "Checking"
    assert stripper.feed("- done") + stripper.flush() == "done"
