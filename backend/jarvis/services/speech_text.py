"""Turn a chat reply (Markdown-ish text) into something that sounds right when read aloud.

Code blocks are not read out (they sound terrible); a short note replaces them. URLs, Markdown
markers and emoji are removed, and list items / headings become their own sentences so the voice
pauses between them.
"""

import re

CODE_NOTE = "I've left the code on screen."
_CODE_MARK = "\x00CODE\x00"

_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)  # also swallows an unterminated fence
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+|www\.\S+")
_INLINE_CODE = re.compile(r"`([^`]*)`")
_BOLD = re.compile(r"(\*\*|__)(.+?)\1", re.S)
_ITALIC_STAR = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_ITALIC_UNDER = re.compile(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*")
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_QUOTE = re.compile(r"^\s*>+\s?")
_RULE = re.compile(r"^\s*(?:[-*_=]\s*){3,}$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF️‍]+"
)
_ENDS_SENTENCE = re.compile(r"[.!?…:;,)\"'”]$")


def clean_for_speech(text: str) -> str:
    """Return speakable text ('' if nothing speakable is left)."""
    had_code = bool(_FENCE.search(text))
    text = _FENCE.sub(f"\n{_CODE_MARK}\n", text)
    text = _IMAGE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("link", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _BOLD.sub(r"\2", text)
    text = _ITALIC_STAR.sub(r"\1", text)
    text = _ITALIC_UNDER.sub(r"\1", text)
    text = _EMOJI.sub("", text)

    sentences: list[str] = []
    note_added = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or _RULE.match(line) or _TABLE_SEP.match(line):
            continue
        if _CODE_MARK in line:
            if had_code and not note_added:
                sentences.append(CODE_NOTE)
                note_added = True
            continue
        line = _HEADING.sub("", line)
        line = _QUOTE.sub("", line)
        line = _BULLET.sub("", line)
        if line.startswith("|"):  # table row -> comma-separated cells
            line = ", ".join(c.strip() for c in line.strip("|").split("|") if c.strip())
        line = re.sub(r"\s+", " ", line).strip()
        if not re.search(r"\w", line):
            continue
        if not _ENDS_SENTENCE.search(line):
            line += "."  # lets the voice pause at the end of headings / list items
        sentences.append(line)
    return " ".join(sentences).strip()
