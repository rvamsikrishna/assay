import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, probeApi } from "../api";
import {
  makeProbe,
  makeProbeFunction,
  makeProbePanel,
  makeProbeResult,
  makeProbeRun,
  makeProbeTarget,
} from "../test-fixtures";
import type { ProbePanel } from "../types";
import { ProbeTab } from "./ProbeTab";

function renderTab(panel: ProbePanel, props: Partial<Parameters<typeof ProbeTab>[0]> = {}) {
  vi.spyOn(probeApi, "panel").mockResolvedValue(panel);
  const onReplay = vi.fn();
  const onDiagram = vi.fn();
  render(
    <ProbeTab
      prId={1}
      repoName="acme/shop"
      version={0}
      focus={null}
      replay={null}
      onReplay={onReplay}
      onDiagram={onDiagram}
      {...props}
    />,
  );
  return { onReplay, onDiagram };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ProbeTab", () => {
  it("lists changed functions and asks before running a repository's code", async () => {
    const user = userEvent.setup();
    const allow = vi.spyOn(probeApi, "setRepo").mockResolvedValue({ id: 4, enabled: true });
    renderTab(
      makeProbePanel({
        enabled: false,
        functions: [
          makeProbeFunction(),
          makeProbeFunction({ qualname: "helper", name: "helper", line: 9, changed: false }),
          makeProbeFunction({ qualname: "Orders.inner", name: "inner", line: 12, blocked: "a nested function" }),
        ],
      }),
    );
    expect(await screen.findByText("Running code is off for acme/shop.")).toBeInTheDocument();
    const list = screen.getByRole("navigation", { name: "Functions" });
    expect(within(list).getByRole("button", { name: /metric_0_1/ })).toHaveAttribute("aria-current", "true");
    expect(within(list).queryByRole("button", { name: /helper/ })).not.toBeInTheDocument();
    expect(within(list).getByRole("button", { name: /Orders.inner/ })).toBeDisabled();
    await user.click(within(list).getByRole("checkbox", { name: /Include 1 unchanged function in/ }));
    expect(within(list).getByRole("button", { name: /helper/ })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Allow running code from acme/shop" }));
    expect(allow).toHaveBeenCalledWith(4, true);
    expect(screen.getByRole("heading", { name: "metric_0_1" })).toBeInTheDocument();
    expect(screen.getByText("Called from 1 place")).toBeInTheDocument();
  });

  it("says when the sandbox is not ready and when nothing can be probed", async () => {
    renderTab(makeProbePanel({ backend: { name: "docker", label: "Docker", ok: false, detail: "Start Docker Desktop." }, functions: [] }));
    expect(await screen.findByText(/The sandbox \(Docker\) is not ready:/)).toBeInTheDocument();
    expect(screen.getByText(/No functions in this PR/)).toBeInTheDocument();
  });

  it("opens at the file the diff asked for", async () => {
    renderTab(
      makeProbePanel({
        functions: [makeProbeFunction(), makeProbeFunction({ path: "app/other.py", qualname: "other", name: "other", line: 2 })],
      }),
      { focus: { path: "app/other.py", nonce: 5 } },
    );
    expect(await screen.findByRole("heading", { name: "other" })).toBeInTheDocument();
  });

  it("turns your words into a probe, and asks for suggestions", async () => {
    const user = userEvent.setup();
    const target = makeProbeTarget();
    const add = vi.spyOn(probeApi, "addTarget").mockResolvedValue(target);
    const interpret = vi.spyOn(probeApi, "interpret").mockResolvedValue({ queued: true });
    const suggest = vi.spyOn(probeApi, "suggest").mockResolvedValue({ queued: true });
    renderTab(makeProbePanel());
    await user.type(await screen.findByRole("textbox", { name: "Describe a call" }), "pass an empty list");
    await user.click(screen.getByRole("button", { name: "Make a probe" }));
    await waitFor(() => {
      expect(interpret).toHaveBeenCalledWith(11, "pass an empty list");
    });
    expect(add).toHaveBeenCalledWith(1, "app/metrics.py", "metric_0_1");
    await user.click(screen.getByRole("button", { name: "Suggest cases and stubs" }));
    await waitFor(() => {
      expect(suggest).toHaveBeenCalledWith(11);
    });
  });

  it("shows what the target is doing and why words or suggestions failed", async () => {
    renderTab(
      makeProbePanel({
        targets: [
          makeProbeTarget({
            suggest_state: "failed",
            suggest_error: "The model declined.",
            typed_error: "“is it slow?”: not a call",
            typing: true,
            notes: "Reads the database.",
            callers: [{ repo: "acme/ledger", path: "l.py", line: 3, text: "metric_0_1(r)" }],
          }),
        ],
      }),
    );
    expect(await screen.findByText("Suggestions failed: The model declined.")).toBeInTheDocument();
    expect(screen.getByText("“is it slow?”: not a call")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reading…" })).toBeDisabled();
    expect(screen.getByText("Reads the database.")).toBeInTheDocument();
    expect(screen.getByText("Called from 2 places")).toBeInTheDocument();
  });

  it("makes a probe from the editor, checking what you typed", async () => {
    const user = userEvent.setup();
    vi.spyOn(probeApi, "addTarget").mockResolvedValue(makeProbeTarget());
    const add = vi.spyOn(probeApi, "addProbe").mockResolvedValue(makeProbe());
    renderTab(makeProbePanel());
    await user.click(await screen.findByRole("button", { name: "New probe" }));
    const form = screen.getByRole("form", { name: "New probe" });
    const args = within(form).getByRole("textbox", { name: "Arguments" });
    await user.clear(args);
    await user.type(args, "[[");
    await user.click(within(form).getByRole("button", { name: "Add probe" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Not valid JSON");
    await user.clear(args);
    await user.click(args);
    await user.paste("[[[0, 2], [0, 4]]]");
    await user.type(within(form).getByRole("textbox", { name: "Probe name" }), "two rows");
    await user.click(within(form).getByRole("button", { name: "Add a stub" }));
    await user.type(within(form).getByRole("textbox", { name: "Stub 1 target" }), "firebase_admin");
    await user.selectOptions(within(form).getByRole("combobox", { name: "Expected outcome" }), "returns");
    await user.type(within(form).getByRole("textbox", { name: "Expected value" }), "3");
    await user.click(within(form).getByRole("button", { name: "Expect a call" }));
    await user.click(within(form).getByRole("button", { name: "Add probe" }));
    await waitFor(() => {
      expect(add).toHaveBeenCalledWith(11, {
        label: "two rows",
        args: [[[0, 2], [0, 4]]],
        kwargs: {},
        stubs: [{ target: "firebase_admin", behaviour: "fake", value: null }],
        expect: { kind: "returns", value: 3, calls: [{ stub: "firebase_admin", times: 1 }] },
        trace: true,
      });
    });
  });

  it("checks stubs and errors in the editor", async () => {
    const user = userEvent.setup();
    renderTab(makeProbePanel());
    await user.click(await screen.findByRole("button", { name: "New probe" }));
    const form = screen.getByRole("form", { name: "New probe" });
    await user.click(within(form).getByRole("button", { name: "Add a stub" }));
    await user.type(within(form).getByRole("textbox", { name: "Stub 1 target" }), "send");
    await user.selectOptions(within(form).getByRole("combobox", { name: "Stub 1 behaviour" }), "raise");
    await user.type(within(form).getByRole("textbox", { name: "Stub 1 value" }), '"x"');
    await user.click(within(form).getByRole("button", { name: "Add probe" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("say which error");
    await user.click(within(form).getByRole("button", { name: "Remove stub 1" }));
    await user.selectOptions(within(form).getByRole("combobox", { name: "Expected outcome" }), "raises");
    await user.click(within(form).getByRole("button", { name: "Add probe" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Say which error you expect");
    await user.click(within(form).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form", { name: "New probe" })).not.toBeInTheDocument();
  });

  it("runs a probe and shows a failed expectation", async () => {
    const user = userEvent.setup();
    const run = vi.spyOn(probeApi, "run").mockResolvedValue(makeProbeRun({ status: "queued" }));
    renderTab(makeProbePanel({ targets: [makeProbeTarget({ probes: [makeProbe({ last_run: makeProbeRun(), stale: true })] })] }));
    const card = await screen.findByRole("article", { name: "empty rows" });
    expect(within(card).getByText("Fail")).toBeInTheDocument();
    expect(within(card).getByText("Raised ZeroDivisionError: division by zero")).toBeInTheDocument();
    expect(within(card).getByText("at app/metrics.py:5")).toBeInTheDocument();
    expect(within(card).getByText("Expected 0, got ZeroDivisionError.")).toBeInTheDocument();
    expect(within(card).getByText("At an older commit")).toBeInTheDocument();
    expect(within(card).getByText("Expect: returns 0")).toBeInTheDocument();
    expect(within(card).getByText("metric_0_1([])")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Run again" }));
    expect(run).toHaveBeenCalledWith(21);
  });

  it("will not run while running code is off or a run is under way", async () => {
    renderTab(
      makeProbePanel({
        enabled: false,
        targets: [makeProbeTarget({ probes: [makeProbe({ last_run: null }), makeProbe({ id: 22, label: "busy", last_run: makeProbeRun({ status: "running", result: null, verdict: null }) })] })],
      }),
    );
    const card = await screen.findByRole("article", { name: "empty rows" });
    expect(within(card).getByRole("button", { name: "Run" })).toBeDisabled();
    const busy = screen.getByRole("article", { name: "busy" });
    expect(within(busy).getByText("Running…")).toBeInTheDocument();
    expect(within(busy).getByText("Running in the sandbox…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run all" })).toBeDisabled();
  });

  it("stubs a reach-out and changes or deletes a probe", async () => {
    const user = userEvent.setup();
    const update = vi.spyOn(probeApi, "updateProbe").mockResolvedValue(makeProbe());
    const remove = vi.spyOn(probeApi, "deleteProbe").mockResolvedValue({});
    const result = makeProbeResult({
      blocked: [{ host: "fcm.googleapis.com", port: 443, via: "dns", where: { path: "app/notify.py", line: 4 }, function: "send" }],
    });
    renderTab(makeProbePanel({ targets: [makeProbeTarget({ probes: [makeProbe({ last_run: makeProbeRun({ result }) })] })] }));
    const card = await screen.findByRole("article", { name: "empty rows" });
    expect(within(card).getByText("fcm.googleapis.com:443")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Stub send" }));
    expect(update).toHaveBeenCalledWith(21, { stubs: [{ target: "app.notify.send", behaviour: "fake", value: null }] });

    await user.click(within(card).getByRole("button", { name: "Change" }));
    const form = screen.getByRole("form", { name: "Change the probe" });
    expect(within(form).getByRole("textbox", { name: "Arguments" })).toHaveValue("[[]]");
    await user.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(update).toHaveBeenLastCalledWith(21, expect.objectContaining({ args: [[]], expect: { kind: "returns", value: 0, calls: [] } }));
    });
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(remove).toHaveBeenCalledWith(21);
  });

  it("drafts a comment, copies a test and shows a failed sandbox's log", async () => {
    const user = userEvent.setup();
    vi.spyOn(probeApi, "asDraft").mockResolvedValue({ id: 9, path: "app/metrics.py", line: 5 });
    vi.spyOn(probeApi, "asTest").mockResolvedValue({ language: "python", filename: "test_metrics_probe.py", code: "def test_x():\n    pass\n" });
    vi.spyOn(probeApi, "getRun").mockResolvedValue(makeProbeRun({ status: "failed", log: "ERROR: no wheel" }));
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    renderTab(
      makeProbePanel({
        targets: [
          makeProbeTarget({
            probes: [
              makeProbe({ last_run: makeProbeRun() }),
              makeProbe({ id: 22, label: "broken", last_run: makeProbeRun({ id: 32, status: "failed", result: null, error: "Installing the dependencies failed." }) }),
            ],
          }),
        ],
      }),
    );
    const card = await screen.findByRole("article", { name: "empty rows" });
    await user.click(within(card).getByRole("button", { name: "Draft a review comment" }));
    expect(await within(card).findByText(/Drafted on app\/metrics.py:5/)).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Copy as a test" }));
    expect(await within(card).findByText("Copied. Save it as test_metrics_probe.py.")).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith("def test_x():\n    pass\n");
    const broken = screen.getByRole("article", { name: "broken" });
    expect(within(broken).getByText("Installing the dependencies failed.")).toBeInTheDocument();
    await user.click(within(broken).getByRole("button", { name: "Install log" }));
    expect(await within(broken).findByText("ERROR: no wheel")).toBeInTheDocument();
  });

  it("saves the stubs new probes start with", async () => {
    const user = userEvent.setup();
    const save = vi.spyOn(probeApi, "setStubs").mockResolvedValue(makeProbeTarget());
    renderTab(makeProbePanel({ targets: [makeProbeTarget({ stubs: [{ target: "db", behaviour: "fake", value: null }] })] }));
    await user.click(await screen.findByText("Stubs new probes start with (1)"));
    await user.selectOptions(screen.getByRole("combobox", { name: "Stub 1 behaviour" }), "return");
    await user.click(screen.getByRole("textbox", { name: "Stub 1 value" }));
    await user.paste("[]");
    await user.click(screen.getByRole("button", { name: "Save stubs" }));
    await waitFor(() => {
      expect(save).toHaveBeenCalledWith(11, [{ target: "db", behaviour: "return", value: [] }]);
    });
  });

  it("replays a recorded run step by step", async () => {
    const user = userEvent.setup();
    const trace = {
      steps: [
        { kind: "call" as const, path: "app/metrics.py", line: 5, function: "metric_0_1", depth: 0, values: { rows: "[]" } },
        { kind: "line" as const, path: "app/metrics.py", line: 6, function: "metric_0_1", depth: 0, values: {} },
        { kind: "exception" as const, path: "app/metrics.py", line: 6, function: "metric_0_1", depth: 0, values: {}, value: "ZeroDivisionError: division by zero" },
      ],
      truncated: false,
      collapsed: [],
    };
    const full = makeProbeRun({ result: makeProbeResult({ trace, has_trace: true }) });
    vi.spyOn(probeApi, "getRun").mockResolvedValue(full);
    vi.spyOn(api, "getFile").mockResolvedValue({
      path: "app/metrics.py",
      side: "RIGHT",
      binary: false,
      lines: ["", "", "", "", "def metric_0_1(rows):", "    return sum(r[1] for r in rows) / len(rows)"],
      language: "python",
    });
    const { onReplay, onDiagram } = renderTab(
      makeProbePanel({ targets: [makeProbeTarget({ probes: [makeProbe({ trace: true, last_run: makeProbeRun({ result: makeProbeResult({ has_trace: true }) }) })] })] }),
      { replay: { runId: 31, step: 0 } },
    );
    const replay = await screen.findByRole("region", { name: "Replay" });
    expect(await within(replay).findByText("Step 1 of 3")).toBeInTheDocument();
    expect(await within(replay).findByText("def metric_0_1(rows):")).toBeInTheDocument();
    expect(within(replay).getByText("[]")).toBeInTheDocument();
    await user.click(within(replay).getByRole("button", { name: "Last" }));
    expect(within(replay).getByText("Step 3 of 3")).toBeInTheDocument();
    expect(within(replay).getAllByText("metric_0_1: ZeroDivisionError: division by zero").length).toBeGreaterThan(0);
    await user.click(within(replay).getByRole("button", { name: "Follow it on the diagram" }));
    expect(onDiagram).toHaveBeenCalledWith(full, 2);
    await user.click(within(replay).getByRole("button", { name: "Close the replay" }));
    expect(onReplay).toHaveBeenCalledWith(null);
    await user.click(screen.getByRole("button", { name: "Replay step by step" }));
    expect(onReplay).toHaveBeenCalledWith({ runId: 31, step: 0 });
  });
});
