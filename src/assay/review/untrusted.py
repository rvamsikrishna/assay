"""Text the PR author controls, made safe to place in a prompt and visible to the reviewer.

Prompts mark their parts with tags such as <pull_request> and <team_knowledge>, and some parts
are to be trusted (the reviewer's instructions, team knowledge). A PR description that closes
the pull_request tag and opens a team_knowledge one would add a part that reads as trusted. So
every piece of PR text has those tags turned into look-alikes before it is placed
(`neutralise_tags`).

Text can also hide from the reviewer while the model reads it: Unicode tag characters (an
invisible copy of ASCII), zero-width characters, and bidirectional controls, which can make code
read differently from how it runs ("Trojan Source"). `strip_invisible` removes them from what
goes to the model (llm.gateway calls it beside the secret masking), and `hidden_text` describes
what was found, for a finding the reviewer sees.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

# The section tags prompts use, except plain HTML words (code, label, focus, stem) that marked
# no trusted part and would garble JSX or HTML in a diff. A PR's text has these neutralised, so
# it cannot close a section or open another.
SECTION_TAGS: Final = frozenset(
    {
        "already_raised",
        "call_sites",
        "changed_files",
        "changes_since",
        "ci_results",
        "database_schema",
        "diff",
        "file_now",
        "language_checklists",
        "linked_changes",
        "linked_issues",
        "pull_request",
        "re_review",
        "related_changes",
        "repository_conventions",
        "review_focus",
        "review_group",
        "review_plan",
        "reviewer_instructions",
        "surrounding_code",
        "team_knowledge",
        "usually_changed_together",
    }
)
_TAG_RE: Final = re.compile(
    r"<(\s*/?\s*)(" + "|".join(sorted(SECTION_TAGS)) + r")(\s*[^<>]{0,80})>", re.IGNORECASE
)

# Unicode tag characters: an invisible copy of ASCII, used to smuggle instructions.
_TAG_CHARS: Final = (0xE0000, 0xE007F)
_ZERO_WIDTH: Final = frozenset({0x200B, 0x200C, 0x200D, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064})
# U+FEFF is a byte-order mark at the very start of a file, which is harmless and common.
_BOM: Final = 0xFEFF
_BIDI: Final = frozenset(
    {0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069}
)
_OPEN: Final = chr(0x2039)
_CLOSE: Final = chr(0x203A)
_HTML_COMMENT_RE: Final = re.compile(r"<!--(.*?)-->", re.DOTALL)
_COMMENT_SHOWN: Final = 300


def neutralise_tags(text: str) -> str:
    """Turn prompt section tags in untrusted text into look-alikes the model will not take as
    structure: the angle brackets become single angle quotation marks (U+2039, U+203A)."""
    return _TAG_RE.sub(lambda m: f"{_OPEN}{m[1]}{m[2]}{m[3]}{_CLOSE}", text)


def without_comments(text: str) -> str:
    """Markdown without its HTML comments, which GitHub does not show: the model reads what the
    reviewer sees. PR templates leave many harmless ones; a hostile one would hide instructions."""
    return _HTML_COMMENT_RE.sub("", text)


def visible_text(text: str) -> str:
    """PR text as the reviewer sees it on GitHub: no HTML comments, no invisible characters.

    For prompts that carry PR text inside JSON: json.dumps escapes non-ASCII characters, so the
    gateway's stripping cannot see them there.
    """
    return strip_invisible(without_comments(text))


def _invisible(code: int) -> bool:
    return (
        _TAG_CHARS[0] <= code <= _TAG_CHARS[1]
        or code in _ZERO_WIDTH
        or code in _BIDI
        or code == _BOM
    )


def strip_invisible(text: str) -> str:
    """The text without invisible and bidirectional control characters."""
    if text.isascii():
        return text
    return "".join(ch for ch in text if not _invisible(ord(ch)))


@dataclass(frozen=True)
class HiddenText:
    """What a piece of text hides, for the reviewer."""

    tag_chars: int = 0
    zero_width: int = 0
    bidi: int = 0
    # What the Unicode tag characters spell, decoded to ASCII.
    smuggled: str = ""
    # HTML comments: rendered nowhere on GitHub, read by a model.
    comments: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.tag_chars or self.zero_width or self.bidi or self.comments)

    def describe(self) -> list[str]:
        parts: list[str] = []
        if self.tag_chars:
            spelled = f': "{self.smuggled[:_COMMENT_SHOWN]}"' if self.smuggled.strip() else ""
            parts.append(f"{self.tag_chars} invisible Unicode tag character(s){spelled}")
        if self.bidi:
            parts.append(
                f"{self.bidi} bidirectional control character(s), which can make text read "
                "differently from how it runs"
            )
        if self.zero_width:
            parts.append(f"{self.zero_width} zero-width character(s)")
        parts += [
            f'an HTML comment GitHub does not show: "{c[:_COMMENT_SHOWN]}"' for c in self.comments
        ]
        return parts


def hidden_text(text: str, *, comments: bool = False) -> HiddenText:
    """What `text` hides. HTML comments count only when asked (PR descriptions, not code)."""
    tag_chars = zero_width = bidi = 0
    smuggled: list[str] = []
    if not text.isascii():
        for index, ch in enumerate(text):
            code = ord(ch)
            if _TAG_CHARS[0] <= code <= _TAG_CHARS[1]:
                tag_chars += 1
                if 0xE0020 <= code <= 0xE007E:
                    smuggled.append(chr(code - 0xE0000))
            elif code in _BIDI:
                bidi += 1
            elif code in _ZERO_WIDTH or (code == _BOM and index > 0):
                zero_width += 1
    found = (
        tuple(" ".join(m.split()) for m in _HTML_COMMENT_RE.findall(text) if m.strip())
        if comments
        else ()
    )
    return HiddenText(tag_chars, zero_width, bidi, "".join(smuggled), found)


_FENCE_RE: Final = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INLINE_CODE_RE: Final = re.compile(r"(`+)(.+?)\1", re.DOTALL)
_IMAGE_RE: Final = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]*)>?(?:\s+\"[^\"]*\")?\s*\)")


def safe_markdown(text: str, image_prefix: str) -> str:
    """Markdown that GitHub renders as it reads: no raw HTML, and no image it would fetch except
    from `image_prefix`.

    A model that read hostile PR text could write a comment with an image whose address carries
    data out (GitHub fetches it the moment the review is posted), or HTML the preview does not
    show. Outside code, "<" becomes "&lt;", which GitHub and the preview both show as "<", and an
    image from anywhere else becomes a plain link, shown with its address. Code is left as is.
    """
    out: list[str] = []
    fence: str | None = None
    for line in text.split("\n"):
        opener = _FENCE_RE.match(line)
        if fence is not None:
            out.append(line)
            if opener and opener[1][0] == fence[0] and len(opener[1]) >= len(fence):
                fence = None
            continue
        if opener:
            fence = opener[1]
            out.append(line)
            continue
        out.append(_safe_line(line, image_prefix))
    return "\n".join(out)


def _safe_line(line: str, image_prefix: str) -> str:
    parts: list[str] = []
    last = 0
    for code in _INLINE_CODE_RE.finditer(line):
        parts.append(_safe_prose(line[last : code.start()], image_prefix))
        parts.append(code[0])
        last = code.end()
    parts.append(_safe_prose(line[last:], image_prefix))
    return "".join(parts)


def _safe_prose(text: str, image_prefix: str) -> str:
    def image(match: re.Match[str]) -> str:
        alt, url = match[1], match[2]
        if url.startswith(image_prefix):
            return match[0]
        return f"[{alt or 'image'}: {url}]({url})"

    return _IMAGE_RE.sub(image, text).replace("<", "&lt;")
