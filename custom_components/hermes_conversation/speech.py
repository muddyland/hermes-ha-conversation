"""Clean reply text for text-to-speech.

Independent of Home Assistant. The instructions ask the model for plain spoken sentences, but models slip,
and a speaker reads ``**`` or ``#`` aloud as symbols.
"""

from __future__ import annotations

import re

# A complete markdown link: keep the label, drop the address.
_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\n]*\)")
# The start of something that can still become a link once more text arrives.
_OPEN_LINK = re.compile(r"\[[^\]\n]*(?:\](?:\([^)\n]*)?)?\Z")
# Heading, quote and bullet markers at the start of a line. Numbered lists are left alone: they read fine.
_LINE_MARKER = re.compile(r"^[ \t]*(?:(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+))+", re.MULTILINE)
# A line that so far holds only marker characters: not yet known whether it starts with a marker.
_OPEN_LINE = re.compile(r"[ \t#>*+-]*\Z")
# Emphasis: asterisks touching a word ("**bold**"), not a lone " * " between spaces.
_EMPHASIS = re.compile(r"(?<![\s*])\*+|\*+(?![\s*])")
_OTHER_MARKS = re.compile(r"`+|~~+|(?<!\w)__+|__+(?!\w)")
# Characters whose meaning depends on what follows them.
_UNDECIDED_TAIL = "*_~"

# How much text is held back at most while waiting to see how a link ends.
MAX_HELD = 400


def _clean(text: str) -> str:
    """Clean text that starts at the start of a line."""
    text = _LINK.sub(r"\1", "\n" + text)
    text = _LINE_MARKER.sub("", text)
    text = _EMPHASIS.sub("", text)
    return _OTHER_MARKS.sub("", text)[1:]


def strip_markdown(text: str) -> str:
    """Remove markdown markup from a complete text."""
    cleaner = MarkdownStripper()
    return cleaner.feed(text) + cleaner.flush()


class MarkdownStripper:
    """Remove markdown markup from text that arrives in pieces.

    ``feed`` returns the cleaned text that is safe to speak now and holds back the little that cannot be
    judged yet: an unfinished link, trailing emphasis characters, or a line that so far is only marker
    characters. ``flush`` returns what was held, at a point where no more text will join it (a tool call,
    the end of the reply); text fed after it starts on a new line.
    """

    def __init__(self) -> None:
        self._line = ""  # raw text of the current line that was already given out (cleaned)
        self._held = ""  # raw text after it that is not judged yet

    @staticmethod
    def _safe_length(text: str) -> int:
        """How much of ``text`` (which starts at the start of a line) can be cleaned now."""
        cut = len(text)
        if (match := _OPEN_LINK.search(text)) and cut - match.start() <= MAX_HELD:
            cut = match.start()
        cut = len(text[:cut].rstrip(_UNDECIDED_TAIL))
        line_start = text.rfind("\n", 0, cut) + 1
        if _OPEN_LINE.fullmatch(text, line_start, cut):
            cut = line_start
        return cut

    def _advance(self, text: str, cut: int) -> str:
        """Give out ``text[:cut]`` cleaned, minus what was given out before; keep the rest."""
        ready = text[:cut]
        out = _clean(ready)[len(_clean(self._line)) :]
        self._line = ready[ready.rfind("\n") + 1 :]
        self._held = text[cut:]
        return out

    def feed(self, text: str) -> str:
        """Add text, return the cleaned part that can be spoken now."""
        text = self._line + self._held + text
        return self._advance(text, max(self._safe_length(text), len(self._line)))

    def flush(self) -> str:
        """Return the cleaned rest and start over."""
        text = self._line + self._held
        out = self._advance(text, len(text))
        self._line = ""
        return out
