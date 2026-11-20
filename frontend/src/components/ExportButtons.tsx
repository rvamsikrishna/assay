import { useState } from "react";

import { api, type MarkdownExport } from "../api";
import { errorMessage } from "../lib/format";
import { Icon } from "./Icon";

function download({ filename, text }: MarkdownExport): void {
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** The assessment and review as Markdown, for a hand-off: to the clipboard or a file. */
export function ExportButtons({ prId }: { prId: number }) {
  const [status, setStatus] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (action: "copy" | "download"): Promise<void> => {
    setBusy(true);
    setStatus(null);
    try {
      const exported = await api.exportMarkdown(prId);
      if (action === "copy") {
        await navigator.clipboard.writeText(exported.text);
        setStatus({ text: "Copied.", error: false });
      } else {
        download(exported);
        setStatus({ text: `Saved ${exported.filename}.`, error: false });
      }
    } catch (err: unknown) {
      setStatus({ text: errorMessage(err), error: true });
    } finally {
      setBusy(false);
    }
  };

  return (
    <span className="row wrap export-buttons">
      <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => void run("copy")}>
        <Icon name="copy" />
        Copy as Markdown
      </button>
      <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => void run("download")}>
        <Icon name="download" />
        Download .md
      </button>
      {status && (
        <span role="status" className={status.error ? "error small" : "muted small"}>
          {status.text}
        </span>
      )}
    </span>
  );
}
