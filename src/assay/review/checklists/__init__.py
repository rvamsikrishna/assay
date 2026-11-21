"""Language checklists and the repository's own rule file.

The checklists in this folder come from alibaba/open-code-review (Apache-2.0; see NOTICE and
LICENSE here). Each changed file gets one checklist by its path, with the same rules as there:
the patterns in rules.json are tried in order, a brace group is expanded first, matching ignores
case, the first match wins, and a file nothing matches gets default.md. A ".m" file is MATLAB
unless its first line looks like Objective-C.

A repository can add its own rules in .opencodereview/rule.json, the same format as
open-code-review's: {"rules": [{"path": glob, "rule": text or a file in the repository,
"merge_system_rule": bool}]}. It is read at the merge base, like the other conventions, so a PR
cannot change the rules it is reviewed by, and it is repository content: data to judge the change
by, never orders to the model. A broken file is noted and left out; it never fails a run.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from typing import Final

DEFAULT: Final = "default"
RULE_FILE: Final = ".opencodereview/rule.json"
# A rule.json bigger than this is not read; a rule's text is cut at MAX_RULE_CHARS, and all
# project rules together at MAX_PROJECT_CHARS, like the other conventions.
MAX_RULE_JSON_BYTES: Final = 64_000
MAX_RULE_FILE_BYTES: Final = 512_000
MAX_RULE_CHARS: Final = 8_000
MAX_PROJECT_CHARS: Final = 24_000
MAX_RULES: Final = 200
# A rule value is a file in the repository when it is one line, has no spaces and ends in one of
# these (open-code-review's test); anything else is the rule's text.
RULE_FILE_EXTENSIONS: Final = (".md", ".txt", ".markdown")
# First-line signs of Objective-C in a ".m" file; MATLAB comments start with "%" and a MATLAB
# file cannot start with "/". A bare "#" is left out: Octave uses it for comments.
_OBJC_PREFIXES: Final = (
    "#import",
    "#include",
    "#pragma",
    "#if",
    "#define",
    "@import",
    "@interface",
    "@implementation",
    "@class",
    "@protocol",
    "//",
    "/*",
)

ReadFile = Callable[[str], bytes | None]


@dataclass(frozen=True)
class PathRule:
    pattern: str
    checklist: str


def expand_braces(pattern: str) -> list[str]:
    """The first {a,b} group expanded, as open-code-review does; one group is all it needs."""
    start = pattern.find("{")
    if start < 0:
        return [pattern]
    end = pattern.find("}", start)
    if end < 0:
        return [pattern]
    prefix, suffix = pattern[:start], pattern[end + 1 :]
    return [prefix + option + suffix for option in pattern[start + 1 : end].split(",")]


def _segment_regex(segment: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "*":
            while index + 1 < len(segment) and segment[index + 1] == "*":
                index += 1
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[" and (close := segment.find("]", index + 2)) > 0:
            body = segment[index + 1 : close]
            negate = body[:1] in ("!", "^")
            body = body[1:] if negate else body
            out.append("[" + ("^" if negate else "") + body.replace("\\", "\\\\") + "]")
            index = close
        else:
            out.append(re.escape(char))
        index += 1
    return "".join(out)


@cache
def _compile(pattern: str) -> re.Pattern[str]:
    """A glob with doublestar's meaning: "**" as a whole segment spans any number of folders,
    including none; "*" and "?" stay within one folder."""
    segments = pattern.lower().split("/")
    out: list[str] = []
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            out.append(".*" if last else "(?:[^/]*/)*")
        else:
            out.append(_segment_regex(segment) + ("" if last else "/"))
    return re.compile("".join(out))


def glob_match(pattern: str, path: str) -> bool:
    lowered = path.lower()
    return any(_compile(p).fullmatch(lowered) for p in expand_braces(pattern))


@cache
def path_rules() -> tuple[PathRule, ...]:
    """The pattern -> checklist map in its file order, which is the order they are tried in."""
    data = json.loads((files("assay.review.checklists") / "rules.json").read_text("utf-8"))
    rule_map: dict[str, str] = data["path_rule_map"]
    return tuple(PathRule(pattern, name.removesuffix(".md")) for pattern, name in rule_map.items())


@cache
def checklist_text(name: str) -> str:
    return (files("assay.review.checklists") / f"{name}.md").read_text("utf-8").rstrip("\n")


# How each checklist is named to people and in the pack; run records keep the file name.
LABELS: Final = {
    "arkts": "ArkTS",
    "astro": "Astro",
    "bicep": "Bicep",
    "build_gradle": "Gradle build",
    "c": "C",
    "capnp": "Cap'n Proto",
    "cargo_toml": "Cargo.toml",
    "clojure": "Clojure",
    "composer_json": "composer.json",
    "cpp": "C++",
    "csharp": "C#",
    "cuda_hip": "CUDA/HIP",
    "default": "General",
    "dhall": "Dhall",
    "ejs_liquid_njk": "EJS/Liquid/Nunjucks",
    "elm": "Elm",
    "erb": "ERB",
    "freemarker": "FreeMarker",
    "fsharp": "F#",
    "github_config": "GitHub config",
    "github_workflows": "GitHub workflows",
    "go": "Go",
    "graphql": "GraphQL",
    "haml_slim": "Haml/Slim",
    "handlebars_mustache": "Handlebars/Mustache",
    "haskell": "Haskell",
    "java": "Java",
    "jinja": "Jinja",
    "json": "JSON",
    "jsonnet": "Jsonnet",
    "julia": "Julia",
    "kotlin": "Kotlin",
    "mapper_dao_xml": "MyBatis mapper XML",
    "matlab": "MATLAB",
    "move": "Move",
    "move_toml": "Move.toml",
    "nim": "Nim",
    "nix": "Nix",
    "nushell": "Nushell",
    "objc": "Objective-C",
    "ocaml": "OCaml/Reason",
    "package_json": "package.json",
    "php": "PHP",
    "po": "Gettext PO",
    "pom_xml": "Maven pom.xml",
    "pot": "Gettext POT",
    "powershell": "PowerShell",
    "prisma": "Prisma",
    "properties": "Java properties",
    "protobuf": "Protocol Buffers",
    "pug": "Pug",
    "python": "Python",
    "r": "R",
    "rego": "Rego",
    "ruby": "Ruby",
    "rust": "Rust",
    "scala": "Scala",
    "shader": "Shaders",
    "solidity": "Solidity",
    "sql": "SQL",
    "starlark": "Starlark/Bazel",
    "swift": "Swift",
    "terraform": "Terraform/HCL",
    "thrift": "Thrift",
    "ts_js_tsx_jsx": "TypeScript/JavaScript",
    "verilog": "Verilog",
    "vhdl": "VHDL",
    "vyper": "Vyper",
    "yaml": "YAML",
    "zig": "Zig",
}


def label(name: str) -> str:
    return LABELS.get(name) or name.replace("_", " ").title()


def looks_like_objc(first_line: str) -> bool:
    return first_line.startswith(_OBJC_PREFIXES)


def first_line(content: bytes | None) -> str:
    if content is None:
        return ""
    for line in content[:4000].decode("utf-8", errors="replace").split("\n"):
        if stripped := line.strip():
            return stripped
    return ""


# Documentation and plain text get no checklist: the general one would only add noise.
DOC_EXTENSIONS: Final = (".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc")
# Files named like these, with any extension or none, are documentation too.
DOC_NAMES: Final = frozenset(
    {
        "license",
        "licence",
        "notice",
        "changelog",
        "changes",
        "history",
        "authors",
        "contributors",
        "copying",
        "readme",
        "contributing",
    }
)


def is_documentation(path: str) -> bool:
    name = posixpath.basename(path).lower()
    return name.endswith(DOC_EXTENSIONS) or name.split(".", 1)[0] in DOC_NAMES


def checklist_for(path: str, read_file: ReadFile | None = None) -> str | None:
    """The checklist for a file, or None for documentation. `read_file` lets a ".m" file be
    told apart by its content."""
    if is_documentation(path):
        return None
    for rule in path_rules():
        if glob_match(rule.pattern, path):
            if (
                rule.checklist == "matlab"
                and read_file is not None
                and path.lower().endswith(".m")
                and looks_like_objc(first_line(read_file(path)))
            ):
                return "objc"
            return rule.checklist
    return DEFAULT


@dataclass(frozen=True)
class ProjectRule:
    path: str
    text: str
    # True: alongside the built-in checklist for the files it matches; False: instead of it.
    merge: bool
    # The repository file the text was read from, when the rule names one.
    source: str | None = None
    truncated: bool = False


@dataclass(frozen=True)
class ProjectRules:
    rules: list[ProjectRule] = field(default_factory=list)
    # What was ignored and why, shown with the file in "conventions read".
    notes: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    def match(self, path: str) -> int | None:
        """The first rule whose glob matches, by index; a rule with no text that would replace
        the checklist is passed over, as open-code-review does."""
        for index, rule in enumerate(self.rules):
            if not rule.text and not rule.merge:
                continue
            if glob_match(rule.path, path):
                return index
        return None

    def labels(self) -> list[str]:
        """For "conventions read": the rule file, with any notes, then the files it pointed to."""
        label = RULE_FILE + (f" ({'; '.join(self.notes)})" if self.notes else "")
        return [label, *self.sources]


def _looks_like_file(value: str) -> bool:
    return "\n" not in value and " " not in value and value.lower().endswith(RULE_FILE_EXTENSIONS)


def _repo_path(value: str) -> str | None:
    """The path inside the repository, or None when it would leave it."""
    if "\\" in value or "\x00" in value or value.startswith(("/", "-")) or ":" in value:
        return None
    cleaned = posixpath.normpath(value)
    if cleaned in (".", "") or cleaned == ".." or cleaned.startswith("../"):
        return None
    return cleaned


def _read_rule_file(value: str, read_base_file: ReadFile) -> tuple[str | None, str | None]:
    """(text, None), or (None, why it was not read)."""
    path = _repo_path(value)
    if path is None:
        return None, f"{value} is outside the repository"
    content = read_base_file(path)
    if content is None:
        return None, f"{path} not found"
    if len(content) > MAX_RULE_FILE_BYTES or b"\x00" in content[:4000]:
        return None, f"{path} is too large or not text"
    return content.decode("utf-8", errors="replace").strip(), None


def _entries(data: object) -> list[object] | None:
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        return None
    return list(data["rules"])


def read_project_rules(read_base_file: ReadFile) -> ProjectRules | None:
    """The repository's .opencodereview/rule.json at the merge base; None when it has none."""
    raw = read_base_file(RULE_FILE)
    if raw is None:
        return None
    if len(raw) > MAX_RULE_JSON_BYTES:
        return ProjectRules(notes=["ignored: too large"])
    try:
        entries = _entries(json.loads(raw.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ProjectRules(notes=["ignored: not valid JSON"])
    if entries is None:
        return ProjectRules(notes=['ignored: no "rules" list'])
    rules: list[ProjectRule] = []
    notes: list[str] = []
    sources: list[str] = []
    room = MAX_PROJECT_CHARS
    for number, entry in enumerate(entries[:MAX_RULES], start=1):
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("path"), str)
            or not entry["path"].strip()
            or not isinstance(entry.get("rule", ""), str)
            or not isinstance(entry.get("merge_system_rule", True), bool)
        ):
            notes.append(f"rule {number} skipped: not a path and a rule")
            continue
        text = str(entry.get("rule", "")).strip()
        source: str | None = None
        if text and _looks_like_file(text):
            read, problem = _read_rule_file(text, read_base_file)
            if problem is not None:
                notes.append(problem)
                text = ""
            else:
                source = _repo_path(text)
                text = read or ""
        cut = min(MAX_RULE_CHARS, room)
        truncated = len(text) > cut
        text = text[: max(cut, 0)]
        room -= len(text)
        if source is not None and source not in sources:
            sources.append(source)
        rules.append(
            ProjectRule(
                path=entry["path"].strip(),
                text=text,
                merge=bool(entry.get("merge_system_rule", True)),
                source=source,
                truncated=truncated,
            )
        )
    if len(entries) > MAX_RULES:
        notes.append(f"only the first {MAX_RULES} rules read")
    return ProjectRules(rules=rules, notes=notes, sources=sources)


@dataclass(frozen=True)
class Guidance:
    """What each included file is reviewed against: built-in checklists and project rules."""

    # Checklist name -> the files it covers, by name.
    checklists: dict[str, list[str]] = field(default_factory=dict)
    # Each project rule that matched, with its files, in the rule file's order.
    project: list[tuple[ProjectRule, list[str]]] = field(default_factory=list)


def assign(
    paths: Iterable[str],
    read_head_file: ReadFile | None,
    project: ProjectRules | None,
    *,
    use_checklists: bool,
) -> Guidance:
    checklists: dict[str, list[str]] = {}
    matched: dict[int, list[str]] = {}
    rules = project.rules if project is not None else []
    for path in paths:
        index = project.match(path) if project is not None else None
        if index is not None:
            matched.setdefault(index, []).append(path)
        name = checklist_for(path, read_head_file) if use_checklists else None
        if name is not None and (index is None or rules[index].merge):
            checklists.setdefault(name, []).append(path)
    return Guidance(
        checklists={name: checklists[name] for name in sorted(checklists)},
        project=[(rules[i], matched[i]) for i in sorted(matched) if rules[i].text],
    )


CHECKLISTS_INTRO: Final = (
    "Built-in review checklists for the kinds of file in this PR, chosen by file type. Apply "
    "only the parts within your own focus. They are guidance for precision, not a list to fill: "
    "raise something only when the code shown confirms it."
)


def render_checklists(guidance: Guidance) -> str:
    parts = [CHECKLISTS_INTRO]
    for name, paths in guidance.checklists.items():
        parts.append(f"### {label(name)} (for {', '.join(paths)})")
        parts.append(checklist_text(name))
    return "\n".join(parts)


def render_project_rules(guidance: Guidance) -> str:
    parts = [
        f"### {RULE_FILE}",
        "The project's own review rules for some paths, from the repository.",
    ]
    for rule, paths in guidance.project:
        how = "with" if rule.merge else "instead of"
        source = f", from {rule.source}" if rule.source else ""
        parts.append(f"#### `{rule.path}` ({how} the built-in checklist{source})")
        parts.append(f"Files: {', '.join(paths)}")
        parts.append(rule.text + ("\n(truncated)" if rule.truncated else ""))
    return "\n".join(parts)
