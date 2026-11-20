"""The built-in TypeScript and JavaScript adapter (PLAN.md section 6).

Functions are found by scanning the source, with comments and strings blanked out so braces
can be matched: function declarations, functions assigned to a const, and the methods of
classes. Only exported ones can be called; the others are listed as not exported.

The environment is the official Node image with tsx (which runs TypeScript, ES modules and
CommonJS alike) and the repository's packages, installed from its lockfile with npm, pnpm or
yarn, always with install scripts turned off.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Final

from assay.probe.plugins import (
    HARNESS,
    SRC,
    ConformanceFixture,
    EnvSpec,
    FunctionInfo,
    HarnessFiles,
    RepoFiles,
)
from assay.probe.protocol import PROTOCOL_VERSION

TSX_VERSION: Final = "4.19.2"
DEFAULT_NODE: Final = "22"
SUPPORTED_NODE: Final = ("18", "20", "22", "24")
_MAX_SIGNATURE = 400
_KEYWORDS: Final = frozenset(
    {"if", "for", "while", "switch", "catch", "return", "function", "constructor", "super", "new"}
)

_FUNCTION_RE = re.compile(
    r"^\s*(?P<export>export\s+(?:default\s+)?)?(?:declare\s+)?(?:async\s+)?function\s*\*?\s*"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*[<(]"
)
_ARROW_RE = re.compile(
    r"^\s*(?P<export>export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*"
    r"(?::[^=]+)?=\s*(?:async\s+)?(?:function\b|\(|<|[A-Za-z_$][\w$]*\s*=>)"
)
_CLASS_RE = re.compile(
    r"^\s*(?P<export>export\s+(?:default\s+)?)?(?:declare\s+)?(?:abstract\s+)?class\s+"
    r"(?P<name>[A-Za-z_$][\w$]*)"
)
_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|static|async|readonly|override|abstract)\s+)*"
    r"(?:get\s+|set\s+)?\*?\s*(?P<name>[A-Za-z_$][\w$]*)\s*(?:<[^>()]*>)?\s*\("
)
_EXPORT_LIST_RE = re.compile(r"export\s*\{([^}]*)\}")
_EXPORT_DEFAULT_RE = re.compile(r"export\s+default\s+([A-Za-z_$][\w$]*)\s*;?\s*$", re.MULTILINE)


def _harness(name: str) -> bytes:
    return (files("assay.probe") / "resources" / name).read_bytes()


def mask(source: str) -> str:
    """The source with comments and the contents of strings replaced by spaces.

    Newlines are kept, so line numbers and positions stay the same. Template literal
    substitutions are blanked too, which is enough for matching braces.
    """
    out = list(source)
    i, n = 0, len(source)
    while i < n:
        two = source[i : i + 2]
        char = source[i]
        if two == "//":
            while i < n and source[i] != "\n":
                out[i] = " "
                i += 1
            continue
        if two == "/*":
            end = source.find("*/", i + 2)
            end = n if end < 0 else end + 2
            for j in range(i, end):
                if source[j] != "\n":
                    out[j] = " "
            i = end
            continue
        if char in "\"'`":
            quote = char
            i += 1
            while i < n and source[i] != quote:
                if source[i] == "\\":
                    out[i] = " "
                    i += 1
                if i < n and source[i] != "\n":
                    out[i] = " "
                i += 1
            i += 1
            continue
        i += 1
    return "".join(out)


def _offsets(text: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(text):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _line_of(starts: list[int], offset: int) -> int:
    low, high = 0, len(starts) - 1
    while low < high:
        middle = (low + high + 1) // 2
        if starts[middle] <= offset:
            low = middle
        else:
            high = middle - 1
    return low + 1


def _match_brace(masked: str, open_at: int) -> int:
    depth = 0
    for index in range(open_at, len(masked)):
        char = masked[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return len(masked) - 1


def _body_start(masked: str, start: int) -> int | None:
    """Where a function's body opens: the first { after its parameter list."""
    depth = 0
    for index in range(start, len(masked)):
        char = masked[index]
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif char == "{" and depth == 0:
            return index
        elif char == ";" and depth == 0:
            return None
    return None


def _arrow_end(masked: str, start: int) -> int:
    """The end of `const f = (...) => ...`: its body's closing brace, or the statement's end."""
    arrow = masked.find("=>", start)
    if arrow < 0:
        return start
    index = arrow + 2
    while index < len(masked) and masked[index] in " \t\r\n":
        index += 1
    if index < len(masked) and masked[index] == "{":
        return _match_brace(masked, index)
    depth = 0
    for position in range(index, len(masked)):
        char = masked[position]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return position
            depth -= 1
        elif (depth == 0 and char == ";") or (
            depth == 0 and char == "\n" and masked[position + 1 : position + 2] != "."
        ):
            return position
    return len(masked) - 1


def _exported_names(masked: str, source: str) -> set[str]:
    names: set[str] = set()
    for match in _EXPORT_LIST_RE.finditer(masked):
        # Names are identifiers, which masking leaves alone.
        for part in source[match.start(1) : match.end(1)].split(","):
            local = part.strip().split(" as ")[0].strip()
            if local:
                names.add(local)
    names.update(m.group(1) for m in _EXPORT_DEFAULT_RE.finditer(masked))
    return names


@dataclass(frozen=True)
class _Found:
    qualname: str
    start: int
    end: int
    exported: bool
    method: bool = False


def _signature(source: str, start: int, body: int | None, end: int) -> str:
    stop = body if body is not None else end + 1
    text = re.sub(r"\s+", " ", source[start:stop]).strip().rstrip("{").strip()
    return text if len(text) <= _MAX_SIGNATURE else text[:_MAX_SIGNATURE] + "…"


def find_functions(path: str, source: str) -> list[FunctionInfo]:
    masked = mask(source)
    starts = _offsets(masked)
    exported = _exported_names(masked, source)
    lines = masked.split("\n")
    found: list[tuple[_Found, int | None]] = []
    class_ends: list[int] = []
    for number, line in enumerate(lines, start=1):
        offset = starts[number - 1]
        if class_ends and offset > class_ends[-1]:
            class_ends.pop()
        if class_ends:
            continue
        for pattern in (_FUNCTION_RE, _ARROW_RE):
            match = pattern.match(line)
            if match:
                name = match.group("name")
                is_export = bool(match.group("export")) or name in exported
                if pattern is _FUNCTION_RE:
                    body = _body_start(masked, offset + match.end() - 1)
                    end = _match_brace(masked, body) if body is not None else offset + len(line)
                else:
                    body = None
                    end = _arrow_end(masked, offset + match.end() - 1)
                found.append((_Found(name, offset, end, is_export), body))
                break
        else:
            match = _CLASS_RE.match(line)
            if match:
                body = masked.find("{", offset + match.end())
                if body < 0:
                    continue
                end = _match_brace(masked, body)
                class_name = match.group("name")
                is_export = bool(match.group("export")) or class_name in exported
                found.extend(_methods(masked, body, end, class_name, is_export))
                class_ends.append(end)
    infos = []
    for item, body in found:
        infos.append(
            FunctionInfo(
                path=path,
                qualname=item.qualname,
                line=_line_of(starts, item.start),
                end_line=_line_of(starts, item.end),
                signature=_signature(source, item.start, body, item.end),
                language="typescript",
                blocked="" if item.exported else "not exported",
            )
        )
    return sorted(infos, key=lambda f: f.line)


def _methods(
    masked: str, body: int, end: int, class_name: str, exported: bool
) -> list[tuple[_Found, int | None]]:
    """Methods declared directly in a class body (depth one)."""
    methods: list[tuple[_Found, int | None]] = []
    depth = 0
    index = body
    line_start = body + 1
    while index < end:
        char = masked[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == "\n":
            line_start = index + 1
            if depth == 1:
                line_end = masked.find("\n", line_start)
                line = masked[line_start : line_end if line_end >= 0 else end]
                match = _METHOD_RE.match(line)
                if match and match.group("name") not in _KEYWORDS:
                    open_at = _body_start(masked, line_start + match.end() - 1)
                    if open_at is not None and open_at < end:
                        close = _match_brace(masked, open_at)
                        qualname = f"{class_name}.{match.group('name')}"
                        methods.append(
                            (_Found(qualname, line_start, close, exported, method=True), open_at)
                        )
        index += 1
    return methods


def node_version(repo: RepoFiles) -> str:
    for name in (".nvmrc", ".node-version"):
        content = repo.read(name)
        if content is not None:
            match = re.match(r"\s*v?(\d+)", content.decode("utf-8", errors="replace"))
            if match and match.group(1) in SUPPORTED_NODE:
                return match.group(1)
    manifest = _package_json(repo)
    engines = manifest.get("engines")
    wanted = str(engines.get("node", "")) if isinstance(engines, dict) else ""
    found = re.search(r"\d+", wanted)
    if found and found.group(0) in SUPPORTED_NODE and int(found.group(0)) > int(DEFAULT_NODE):
        return found.group(0)
    return DEFAULT_NODE


def _package_json(repo: RepoFiles) -> dict[str, object]:
    content = repo.read("package.json")
    if content is None:
        return {}
    try:
        data = json.loads(content.decode("utf-8", errors="replace"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _safe_rc(content: bytes | None) -> bytes | None:
    """A package manager's settings, unless they may hold credentials."""
    if content is None:
        return None
    lowered = content.lower()
    if b"token" in lowered or b"auth" in lowered or b"password" in lowered:
        return None
    return content


def install_plan(repo: RepoFiles) -> tuple[tuple[str, ...], dict[str, bytes], str]:
    """Install commands, the manifest files they need, and a few words for the panel."""
    manifest = repo.read("package.json")
    commands = [f"npm install -g tsx@{TSX_VERSION} --no-audit --no-fund"]
    if manifest is None:
        return tuple(commands), {}, "no package.json"
    build: dict[str, bytes] = {"package.json": manifest}
    data = _package_json(repo)
    count = sum(
        len(section)
        for key in ("dependencies", "devDependencies")
        if isinstance(section := data.get(key), dict)
    )
    packages = f"{count} package{'' if count == 1 else 's'}"
    for lock in ("package-lock.json", "npm-shrinkwrap.json"):
        content = repo.read(lock)
        if content is not None:
            build[lock] = content
            commands.append("npm ci --ignore-scripts --no-audit --no-fund")
            return tuple(commands), build, f"{packages} from {lock}"
    pnpm = repo.read("pnpm-lock.yaml")
    if pnpm is not None:
        build["pnpm-lock.yaml"] = pnpm
        workspace = repo.read("pnpm-workspace.yaml")
        if workspace is not None:
            build["pnpm-workspace.yaml"] = workspace
        commands.append("corepack enable && pnpm install --frozen-lockfile --ignore-scripts")
        return tuple(commands), build, f"{packages} from pnpm-lock.yaml"
    yarn = repo.read("yarn.lock")
    if yarn is not None:
        build["yarn.lock"] = yarn
        berry = _safe_rc(repo.read(".yarnrc.yml"))
        if repo.exists(".yarnrc.yml"):
            if berry is not None:
                build[".yarnrc.yml"] = berry
            commands.append(
                "corepack enable && YARN_NODE_LINKER=node-modules YARN_ENABLE_SCRIPTS=false "
                "yarn install --immutable"
            )
        else:
            commands.append("corepack enable && yarn install --frozen-lockfile --ignore-scripts")
        return tuple(commands), build, f"{packages} from yarn.lock"
    if count:
        commands.append("npm install --ignore-scripts --no-audit --no-fund")
        return tuple(commands), build, f"{packages} from package.json (no lockfile)"
    return tuple(commands), build, "no dependencies"


_FIXTURE = """import { execFileSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import { send } from "./notifier.ts";

export class Boom extends Error {
  name = "Boom";
}

export function add(a: number, b: number): number {
  return a + b;
}

export function fail(): never {
  throw new Boom("boom");
}

export function spin(): void {
  while (true) {}
}

export async function reach(): Promise<void> {
  await new Promise((resolve, reject) => {
    const socket = net.connect(443, "example.com");
    socket.on("connect", resolve);
    socket.on("error", reject);
  });
}

export function raw_reach(): void {
  const script =
    "const s = require('net').connect(443, '93.184.215.14');" +
    "s.setTimeout(5000, () => process.exit(1));" +
    "s.on('connect', () => process.exit(0)); s.on('error', () => process.exit(1));";
  execFileSync(process.execPath, ["-e", script], { stdio: "ignore" });
}

export function write_file(): void {
  fs.writeFileSync(new URL("./written.txt", import.meta.url), "x");
}

export function shout(text: string): number {
  console.log(text);
  return text.length;
}

export function notify_twice(): void {
  send("hello");
  send("hello");
}

export function loop(n: number): number {
  let total = 0;
  for (let i = 0; i < n; i++) {
    total += i;
  }
  return total;
}
"""

_NOTIFIER = """export function send(message: string): void {
  throw new Error(`the real notifier must not run in a probe: ${message}`);
}
"""


class TypeScriptAdapter:
    name = "typescript"
    label = "TypeScript and JavaScript"
    version = "1"
    protocol_version = PROTOCOL_VERSION
    can_trace = False
    extensions: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts", ".js", ".mjs", ".cjs", ".jsx")

    def detects(self, files: RepoFiles) -> bool:
        return files.exists("package.json")

    def environment(self, files: RepoFiles) -> EnvSpec:
        version = node_version(files)
        commands, build, words = install_plan(files)
        return EnvSpec(
            base_image=f"node:{version}-slim",
            install=commands,
            files=build,
            summary=f"Node {version}, {words}",
        )

    def functions(self, path: str, source: str) -> list[FunctionInfo]:
        return find_functions(path, source)

    def harness(self) -> HarnessFiles:
        return HarnessFiles(
            files={
                "assay_probe.mjs": _harness("ts_harness.mjs.txt"),
                "assay_hooks.mjs": _harness("ts_hooks.mjs.txt"),
            },
            command=("tsx", f"{HARNESS}/assay_probe.mjs", SRC),
        )

    def conformance_fixture(self) -> ConformanceFixture:
        return ConformanceFixture(
            files={
                "package.json": b'{"name": "fixture", "private": true, "type": "module"}\n',
                "fixture/cases.ts": _FIXTURE.encode(),
                "fixture/notifier.ts": _NOTIFIER.encode(),
            },
            path="fixture/cases.ts",
            stub_target="fixture/notifier.ts#send",
            error_type="Boom",
        )
