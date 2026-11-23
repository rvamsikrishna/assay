"""Deterministic repair of a reviewer's JSON answer that does not parse.

A model's answer occasionally breaks in a few predictable ways: a trailing comma, a code fence
around the JSON, an answer cut off part-way through its findings list, or the findings list
sent as a JSON string instead of an array (which then needs one more level of escaping than
the model applied). Each is repaired without a model call, and a repair is accepted only when
nothing recovered looks cut short: a cut-off answer keeps only its complete items, and a value
that a misjudged string end may have shortened rejects the whole repair. A rejected repair
leaves the original error in place, as before.

Adapted from alibaba/open-code-review internal/tool/comment_args_repair.go (Apache-2.0).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Final

_CLOSERS: Final = {"{": "}", "[": "]"}
_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*?)\n?```\s*$", re.DOTALL)


@dataclass(frozen=True)
class Repaired:
    value: Any
    # What was repaired, in words, for the agent's notes.
    note: str


def repair_object(text: str) -> Repaired | None:
    """A JSON object from text that does not parse as it is, or None when it cannot be
    repaired safely."""
    repaired = _repair(text, "{")
    if repaired is None or not isinstance(repaired.value, dict):
        return None
    return repaired


def repair_findings_field(data: dict[str, Any], fields: frozenset[str]) -> Repaired | None:
    """The answer with its findings as a list, when the model sent them as a JSON string.

    `fields` are the field names a finding may have; an item with any other field means the
    repair re-read prose as structure, so it is refused.
    """
    raw = data.get("findings")
    if not isinstance(raw, str):
        return None
    items: Any = None
    note = "findings sent as a JSON string"
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        repaired = _repair(raw, "[")
        if repaired is None:
            escaped, count = escape_stray_characters(raw)
            if count:
                try:
                    items = json.loads(escaped)
                except json.JSONDecodeError:
                    items = None
                note += f"; escaped {count} character(s)"
                if not _escaped_items_acceptable(items, raw, fields):
                    return None
        else:
            items, note = repaired.value, f"{note}; {repaired.note}"
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return None
    return Repaired({**data, "findings": items}, note)


# --- the steps ------------------------------------------------------------------------------


def _repair(text: str, root: str) -> Repaired | None:
    notes: list[str] = []
    body = text.strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
        notes.append("code fence removed")
    start = body.find(root)
    if start < 0:
        return None
    if start > 0:
        notes.append("text before the JSON removed")
    body = body[start:]
    end = _value_end(body)
    if end is not None and body[end:].strip():
        body = body[:end]
        notes.append("text after the JSON removed")
    without_commas = drop_trailing_commas(body)
    if without_commas != body:
        body = without_commas
        notes.append("trailing comma removed")
    try:
        value = json.loads(body)
    except json.JSONDecodeError:
        closed = close_truncated(body)
        if closed is None:
            return None
        body, kept = closed
        try:
            value = json.loads(body)
        except json.JSONDecodeError:
            return None
        notes.append(f"cut-off answer closed after {kept} complete item(s)")
    if not notes:
        return None
    return Repaired(value, "; ".join(notes))


def _value_end(text: str) -> int | None:
    """Where the first complete JSON value in `text` ends, or None if it never closes."""
    depth = 0
    in_string = escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def drop_trailing_commas(text: str) -> str:
    """The text without commas that come right before a closing bracket, outside strings."""
    out: list[str] = []
    in_string = escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            out.append(char)
            continue
        if char == '"':
            in_string = True
        elif char == "," and text[index + 1 :].lstrip()[:1] in ("]", "}"):
            continue
        out.append(char)
    return "".join(out)


def close_truncated(text: str) -> tuple[str, int] | None:
    """A cut-off answer closed after its last complete item, and how many items it keeps.

    The cut is made only right after an object that is an item of an array, at the shallowest
    such array, so every value kept is whole: a half-written item, and any string cut short in
    it, is left out rather than closed. None when the text is not cut off or has no complete
    item to keep.
    """
    stack: list[str] = []
    in_string = escaped = False
    # Where each complete array item ends, and the brackets still open after it.
    cuts: list[tuple[int, list[str]]] = []
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in _CLOSERS:
            stack.append(char)
        elif char in "}]":
            if not stack or _CLOSERS[stack[-1]] != char:
                return None
            closed = stack.pop()
            if closed == "{" and stack and stack[-1] == "[":
                cuts.append((index + 1, list(stack)))
    if not stack and not in_string:
        return None
    if not cuts:
        return None
    shallowest = min(len(open_brackets) for _end, open_brackets in cuts)
    at_depth = [cut for cut in cuts if len(cut[1]) == shallowest]
    end, open_brackets = at_depth[-1]
    closing = "".join(_CLOSERS[bracket] for bracket in reversed(open_brackets))
    return text[:end] + closing, len(at_depth)


# --- a findings list sent as a string -------------------------------------------------------

_TITLE_FIELD = re.compile(r'"title"\s*:')
# The text fields of a finding that a misjudged string end could cut short.
_TEXT_FIELDS: Final = ("title", "why_it_matters", "detail", "quote", "path")
_LEGAL_ESCAPES: Final = frozenset('"\\/bfnrt')
_SHORT_ESCAPES: Final = {"\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}


def escape_stray_characters(text: str) -> tuple[str, int]:
    """Escape what makes a model-serialised list invalid JSON: quotes inside prose, bare
    control characters and backslashes that open no escape. Returns the text and how many
    characters it escaped.

    A real string end is always followed by ',', '}', ']', ':' or the end of the text, so a
    quote followed by anything else is content. The scan never misses a real end; its only
    possible mistake is ending a string early, which _escaped_items_acceptable catches.
    """
    out: list[str] = []
    escaped = 0
    in_string = False
    index = 0
    while index < len(text):
        char = text[index]
        if not in_string:
            in_string = char == '"'
            out.append(char)
            index += 1
            continue
        if char == "\\":
            if _legal_escape(text, index + 1):
                out.append(text[index : index + 2])
                index += 2
                continue
            out.append("\\\\")
            escaped += 1
        elif char == '"':
            rest = text[index + 1 :].lstrip()
            if not rest or rest[0] in ",}]:":
                in_string = False
                out.append(char)
            else:
                out.append('\\"')
                escaped += 1
        elif ord(char) < 0x20:
            out.append(_SHORT_ESCAPES.get(char, f"\\u{ord(char):04x}"))
            escaped += 1
        else:
            out.append(char)
        index += 1
    return "".join(out), escaped


def _legal_escape(text: str, index: int) -> bool:
    if index >= len(text):
        return False
    if text[index] in _LEGAL_ESCAPES:
        return True
    digits = text[index + 1 : index + 5]
    return (
        text[index] == "u"
        and len(digits) == 4
        and all(c in "0123456789abcdefABCDEF" for c in digits)
    )


def _escaped_items_acceptable(items: object, original: str, fields: frozenset[str]) -> bool:
    """Whether a list recovered by escaping still holds every finding the text described.

    Each item keeps a title and only known fields, there are at least as many items as
    `"title":` fields in the original (so no two findings were fused by a string ended early),
    and no text field has an odd number of quotes, the mark of a value cut at a misjudged end.
    """
    if not isinstance(items, list) or not items:
        return False
    for item in items:
        if not isinstance(item, dict) or not str(item.get("title", "")).strip():
            return False
        if any(key not in fields for key in item):
            return False
        for name in _TEXT_FIELDS:
            value = item.get(name)
            if isinstance(value, str) and value.count('"') % 2 == 1:
                return False
    return len(items) >= len(_TITLE_FIELD.findall(original))
