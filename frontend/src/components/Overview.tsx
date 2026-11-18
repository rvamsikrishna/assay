import type { PrDetail } from "../types";

interface Props {
  detail: PrDetail;
  onOpenFile: (path: string) => void;
}

export function Overview({ detail, onOpenFile }: Props) {
  const explanation = detail.explanation;
  const summary = detail.done_run?.summary;

  if (!detail.done_run) return <p className="muted">No finished assessment yet.</p>;

  const reviewed = explanation?.walkthrough.filter((w) => !w.skipped) ?? [];
  const skipped = explanation?.walkthrough.filter((w) => w.skipped) ?? [];

  return (
    <div className="overview">
      {summary && (
        <section>
          <h3>Summary</h3>
          <p>{summary}</p>
        </section>
      )}
      {explanation === null ? (
        <p className="muted">This analysis has no explanation. Re-analyse to get one.</p>
      ) : explanation.error ? (
        <p className="muted">No explanation: {explanation.error}</p>
      ) : (
        <>
          <section>
            <h3>Why</h3>
            <p>{explanation.why || "—"}</p>
          </section>
          <section>
            <h3>How</h3>
            <p>{explanation.how || "—"}</p>
          </section>
          <section>
            <h3>Reading order</h3>
            <ol className="reading-order">
              {reviewed.map((item) => (
                <li key={item.path}>
                  <button
                    type="button"
                    className="link-button mono"
                    onClick={() => {
                      onOpenFile(item.path);
                    }}
                  >
                    {item.path}
                  </button>
                  {item.summary && <span className="file-note"> — {item.summary}</span>}
                </li>
              ))}
            </ol>
            {(detail.context_used.conventions_read.length > 0 || detail.context_used.knowledge_notes > 0) && (
              <p className="muted small">
                Also used:{" "}
                {[
                  ...detail.context_used.conventions_read,
                  ...(detail.context_used.knowledge_notes > 0
                    ? [`${detail.context_used.knowledge_notes} knowledge note${detail.context_used.knowledge_notes === 1 ? "" : "s"}`]
                    : []),
                ].join(", ")}
              </p>
            )}
            {skipped.length > 0 && (
              <p className="muted small">
                Not reviewed: {skipped.map((s) => `${s.path} (${s.skipped ?? ""})`).join(", ")}
              </p>
            )}
          </section>
        </>
      )}
    </div>
  );
}
