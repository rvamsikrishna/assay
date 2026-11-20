"""Your tags on pull requests ("frontend", "back merge"): free-form, global across repos.

Stored on each PR as a list. A tag exists while some PR carries it, so the suggestions are
simply the tags in use, and one no PR has any more is gone.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from typing import Final

MAX_TAGS: Final = 10
MAX_TAG_LENGTH: Final = 40
_SPACES = re.compile(r"\s+")


class TagError(ValueError):
    """A tag list that cannot be stored."""


def normalise(tags: Iterable[str]) -> list[str]:
    """Trimmed, lower case, single spaces, without repeats, in the order given."""
    seen: dict[str, None] = {}
    for raw in tags:
        tag = _SPACES.sub(" ", raw).strip().lower()
        if not tag:
            continue
        if len(tag) > MAX_TAG_LENGTH:
            raise TagError(f"a tag is at most {MAX_TAG_LENGTH} characters: {tag[:50]!r}")
        seen.setdefault(tag, None)
    if len(seen) > MAX_TAGS:
        raise TagError(f"a pull request takes at most {MAX_TAGS} tags")
    return list(seen)


def in_use(tag_lists: Iterable[list[str]]) -> list[dict[str, object]]:
    """Every tag on some PR, with how many PRs carry it: most used first, then by name."""
    counts = Counter(tag for tags in tag_lists for tag in tags)
    return [
        {"tag": tag, "count": count}
        for tag, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
