"""Phase 5 step 5: the TypeScript adapter and its harness, run on this machine with Node 22."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from assay.probe.conformance import run_conformance, summarise
from assay.probe.protocol import DEFAULT_LIMITS, ProbeRequest, Stub
from assay.probe.runner import Prepared, call
from assay.probe.ts_adapter import (
    TSX_VERSION,
    TypeScriptAdapter,
    find_functions,
    install_plan,
    mask,
    node_version,
)
from assay.probe.workspace import harness_dir
from tests.probe_local import LocalBackend, node_executable
from tests.test_probe_python import Files

needs_node = pytest.mark.skipif(node_executable() is None, reason="needs Node 22 or later")


SOURCE = """import { z } from "zod";

// function commented(a) {
const text = "function inString() {";

export function plain(a: number, b = 2): number {
  return a + b; // }
}

export default async function main(): Promise<void> {
  await plain(1);
}

function hidden(x: string) {
  return `${x} {`;
}

export const arrow = (rows: number[][]): number =>
  rows.reduce((s, r) => s + r[1], 0) / rows.length;

export const braced = async <T,>(value: T): Promise<T> => {
  return value;
};

const later = function (x) {
  return x;
};

export class Orders {
  private rows: number[] = [];

  constructor(private scale = 1) {}

  static zero(): number {
    return 0;
  }

  async total(rows: number[]): Promise<number> {
    if (rows.length === 0) {
      return 0;
    }
    return rows.reduce((s, r) => s + r, 0) * this.scale;
  }
}

class Inner {
  run() {
    return 1;
  }
}

export { later, hidden as shown };
"""


def test_masking_blanks_comments_and_strings_but_keeps_positions() -> None:
    masked = mask('a = "x{"; // {\nb = `y${z}{`; /* {\n} */ c')
    assert "{" not in masked.replace("${", "")[:-1] or masked.count("{") == 0
    assert masked.count("\n") == 2
    assert len(masked) == len('a = "x{"; // {\nb = `y${z}{`; /* {\n} */ c')
    assert masked.endswith(" c")


def test_functions_are_found_in_typescript() -> None:
    found = {f.qualname: f for f in find_functions("src/m.ts", SOURCE)}
    assert list(found) == [
        "plain",
        "main",
        "hidden",
        "arrow",
        "braced",
        "later",
        "Orders.zero",
        "Orders.total",
        "Inner.run",
    ]
    assert (found["plain"].line, found["plain"].end_line) == (6, 8)
    assert found["plain"].signature == "export function plain(a: number, b = 2): number"
    assert found["main"].blocked == ""
    assert found["hidden"].blocked == ""  # exported under another name
    assert (found["arrow"].line, found["arrow"].end_line) == (18, 19)
    assert (found["braced"].line, found["braced"].end_line) == (21, 23)
    assert found["later"].blocked == ""
    assert (found["Orders.total"].line, found["Orders.total"].end_line) == (38, 43)
    assert found["Inner.run"].blocked == "not exported"
    assert all(f.language == "typescript" for f in found.values())


def test_node_version_and_install_plans() -> None:
    assert node_version(Files({})) == "22"
    assert node_version(Files({".nvmrc": "v20.11.0\n"})) == "20"
    assert node_version(Files({".nvmrc": "lts/*"})) == "22"
    assert node_version(Files({"package.json": '{"engines": {"node": ">=24"}}'})) == "24"
    assert node_version(Files({"package.json": '{"engines": {"node": ">=18"}}'})) == "22"
    assert node_version(Files({"package.json": "not json"})) == "22"

    tsx = f"npm install -g tsx@{TSX_VERSION} --no-audit --no-fund"
    assert install_plan(Files({})) == ((tsx,), {}, "no package.json")
    manifest = '{"dependencies": {"a": "1"}, "devDependencies": {"b": "1", "c": "1"}}'
    npm = install_plan(Files({"package.json": manifest, "package-lock.json": "{}"}))
    assert npm[0] == (tsx, "npm ci --ignore-scripts --no-audit --no-fund")
    assert set(npm[1]) == {"package.json", "package-lock.json"}
    assert npm[2] == "3 packages from package-lock.json"
    pnpm = install_plan(
        Files({"package.json": manifest, "pnpm-lock.yaml": "", "pnpm-workspace.yaml": ""})
    )
    assert "pnpm install --frozen-lockfile --ignore-scripts" in pnpm[0][1]
    assert set(pnpm[1]) == {"package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml"}
    classic = install_plan(Files({"package.json": manifest, "yarn.lock": ""}))
    assert "yarn install --frozen-lockfile --ignore-scripts" in classic[0][1]
    berry = install_plan(
        Files({"package.json": manifest, "yarn.lock": "", ".yarnrc.yml": "nodeLinker: pnp\n"})
    )
    assert "YARN_ENABLE_SCRIPTS=false" in berry[0][1]
    assert ".yarnrc.yml" in berry[1]
    secret_rc = install_plan(
        Files({"package.json": manifest, "yarn.lock": "", ".yarnrc.yml": "npmAuthToken: x\n"})
    )
    assert ".yarnrc.yml" not in secret_rc[1]
    loose = install_plan(Files({"package.json": manifest}))
    assert loose[0][1] == "npm install --ignore-scripts --no-audit --no-fund"
    assert loose[2] == "3 packages from package.json (no lockfile)"
    single = install_plan(Files({"package.json": '{"dependencies": {"a": "1"}}'}))
    assert single[2] == "1 package from package.json (no lockfile)"
    assert install_plan(Files({"package.json": "{}"}))[2] == "no dependencies"


def test_the_environment_and_harness() -> None:
    adapter = TypeScriptAdapter()
    env = adapter.environment(Files({"package.json": "{}", ".nvmrc": "20"}))
    assert env.base_image == "node:20-slim"
    assert env.summary == "Node 20, no dependencies"
    harness = adapter.harness()
    assert set(harness.files) == {"assay_probe.mjs", "assay_hooks.mjs"}
    assert harness.command[0] == "tsx"
    assert adapter.detects(Files({"package.json": "{}"}))
    assert not adapter.detects(Files({"requirements.txt": ""}))


# The harness, run on this machine.


def _prepared(tmp_path: Path, files: dict[str, str]) -> Prepared:
    source = tmp_path / "src"
    for rel, text in files.items():
        target = source / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    adapter = TypeScriptAdapter()
    return Prepared(
        adapter=adapter,
        backend=LocalBackend(),
        image="local",
        source_dir=source,
        harness_dir=harness_dir(adapter, tmp_path / "data"),
        summary="",
    )


def _probe(prepared: Prepared, path: str, function: str, **fields: Any) -> dict[str, Any]:
    request = ProbeRequest(language="typescript", path=path, function=function, **fields)
    return dict(call(prepared, request))


@needs_node
def test_the_conformance_kit_passes_for_typescript(tmp_path: Path) -> None:
    checks = run_conformance(TypeScriptAdapter(), LocalBackend(), tmp_path)
    ok, words = summarise(checks)
    assert ok, "\n".join(str(c) for c in checks)
    assert words == "9 passed, 0 failed, 2 skipped"


NOTIFY_ESM = """import admin, { messaging } from "firebase-admin";
import * as storage from "@acme/storage/buckets";
import { send } from "./notifier.ts";

export function alert(userId: number, amount: number): string | null {
  if (amount <= 0) return null;
  const id = messaging().send({ token: String(userId), amount });
  storage.upload("receipts", userId);
  send(`Paid ${amount}`);
  admin.initializeApp();
  return id;
}

export class Clock {
  offset: number;
  // Not a parameter property: the tests run Node's type stripping, which lacks them (tsx,
  // in the sandbox, has them).
  constructor(offset = 0) {
    this.offset = offset;
  }
  now(): number {
    return 1000 + this.offset;
  }
  static epoch(): number {
    return 0;
  }
}

export default function shout(text: string): string {
  return text.toUpperCase();
}

export function forever(): Promise<never> {
  return new Promise(() => {});
}

export function when(day: Date): string {
  return day.toISOString().slice(0, 10);
}
"""


@needs_node
def test_packages_that_are_not_installed_are_faked_in_es_modules(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path,
        {
            "package.json": '{"type": "module"}',
            "src/notify.ts": NOTIFY_ESM,
            "src/notifier.ts": "export function send(m: string) { throw new Error('real'); }\n",
        },
    )
    result = _probe(
        prepared,
        "src/notify.ts",
        "alert",
        args=[42, 10],
        stubs=(
            Stub("firebase-admin#messaging", "fake"),
            Stub("@acme/storage"),
            Stub("src/notifier.ts#send", "return", None),
        ),
    )
    assert result["status"] == "returned", result
    calls = [c["call"] for c in result["calls"]]
    assert any(c.startswith("firebase-admin.messaging()") for c in calls)
    assert any(c.startswith("firebase-admin.messaging().send({") for c in calls)
    assert "@acme/storage.buckets.upload('receipts', 42)" in calls
    assert "src/notifier.ts.send('Paid 10')" in calls
    assert "firebase-admin.initializeApp()" in calls


@needs_node
def test_a_stub_can_return_or_raise_inside_a_faked_package(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path,
        {
            "package.json": '{"type": "module"}',
            "src/notify.ts": NOTIFY_ESM,
            "src/notifier.ts": "export function send(m: string) {}\n",
        },
    )
    failing = _probe(
        prepared,
        "src/notify.ts",
        "alert",
        args=[42, 10],
        stubs=(
            Stub("firebase-admin#messaging", "raise", {"type": "TypeError", "message": "down"}),
            Stub("@acme/storage"),
        ),
    )
    assert failing["status"] == "raised"
    assert failing["exception"]["type"] == "TypeError"
    assert failing["exception"]["message"] == "down"
    assert failing["exception"]["where"]["path"] == "src/notify.ts"


@needs_node
def test_classes_default_exports_expressions_and_timeouts(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path,
        {
            "package.json": '{"type": "module"}',
            "src/notify.ts": NOTIFY_ESM,
            "src/notifier.ts": "export function send(m: string) {}\n",
        },
    )
    stubs = (Stub("firebase-admin"), Stub("@acme/storage"))
    method = _probe(
        prepared, "src/notify.ts", "Clock.now", receiver={"$expr": "new Clock(5)"}, stubs=stubs
    )
    assert method["value"]["json"] == 1005
    plain = _probe(prepared, "src/notify.ts", "Clock.now", stubs=stubs)
    assert plain["value"]["json"] == 1000
    static = _probe(prepared, "src/notify.ts", "Clock.epoch", stubs=stubs)
    assert static["value"]["json"] == 0
    default = _probe(prepared, "src/notify.ts", "shout", args=["hi"], stubs=stubs)
    assert default["value"]["json"] == "HI"
    date = _probe(
        prepared,
        "src/notify.ts",
        "when",
        args=[{"$expr": "new Date(Date.UTC(2024, 0, 2))"}],
        stubs=stubs,
    )
    assert date["value"]["json"] == "2024-01-02"
    late = _probe(
        prepared,
        "src/notify.ts",
        "forever",
        stubs=stubs,
        limits=DEFAULT_LIMITS.__class__(seconds=1.0),
    )
    assert late["status"] == "timeout"
    missing = _probe(prepared, "src/notify.ts", "nope", stubs=stubs)
    assert missing["status"] == "crashed"
    assert "not an exported function" in missing["exception"]["message"]


@needs_node
def test_common_js_requires_are_stubbed_too(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path,
        {
            "package.json": "{}",
            "lib/pay.cjs": "const sdk = require('stripe-lite');\n"
            "const helper = require('./helper.cjs');\n"
            "exports.charge = (n) => {\n"
            "  sdk.charges.create({ amount: n });\n"
            "  return helper.fee(n);\n"
            "};\n",
            "lib/helper.cjs": "exports.fee = (n) => n * 2;\n",
        },
    )
    result = _probe(
        prepared,
        "lib/pay.cjs",
        "charge",
        args=[5],
        stubs=(Stub("stripe-lite"), Stub("lib/helper.cjs#fee", "return", 1)),
    )
    assert result["status"] == "returned", result
    assert result["value"]["json"] == 1
    calls = [c["call"] for c in result["calls"]]
    assert "stripe-lite.charges.create({ amount: 5 })" in calls
    assert "lib/helper.cjs.fee(5)" in calls


@needs_node
def test_reach_outs_through_fetch_are_reported(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path,
        {
            "package.json": '{"type": "module"}',
            "api.mjs": "export async function get() {\n"
            "  const r = await fetch('https://api.example.com/v1/orders');\n"
            "  return r.status;\n}\n",
        },
    )
    result = _probe(prepared, "api.mjs", "get")
    assert result["status"] == "raised"
    assert result["blocked"] == [
        {
            "host": "api.example.com",
            "port": 443,
            "via": "fetch",
            "where": {"path": "api.mjs", "line": 2},
            "function": "get",
        }
    ]


@needs_node
def test_a_run_is_recorded_step_by_step(tmp_path: Path) -> None:
    prepared = _prepared(
        tmp_path,
        {
            "package.json": '{"type": "module"}',
            "m.ts": "export function scale(n: number): number {\n  return n * 2;\n}\n\n"
            "export function total(rows: number[]): number {\n  let sum = 0;\n"
            "  for (const row of rows) {\n    sum += scale(row);\n  }\n  return sum;\n}\n",
        },
    )
    result = _probe(prepared, "m.ts", "total", args=[[1, 2]], trace=True)
    assert result["value"]["json"] == 6
    steps = result["trace"]["steps"]
    assert steps[0] == {
        "kind": "call",
        "path": "m.ts",
        "line": 6,
        "function": "total",
        "depth": 0,
        "values": {"rows": "[ 1, 2 ]"},
    }
    calls = [s for s in steps if s["kind"] == "call" and s["function"] == "scale"]
    assert [c["values"] for c in calls] == [{"n": "1"}, {"n": "2"}]
    assert all(c["depth"] == 1 for c in calls)
    returns = [s.get("value") for s in steps if s["kind"] == "return"]
    assert returns == ["2", "4", "6"]
    assert any(s["kind"] == "line" and s["values"].get("sum") == "2" for s in steps)
    untraced = _probe(prepared, "m.ts", "total", args=[[1]])
    assert untraced["trace"] is None
