import { codeSpans } from "../lib/format";

/** A line of model prose with its `code` spans shown as code; everything else is plain text. */
export function InlineText({ text }: { text: string }) {
  return (
    <>
      {codeSpans(text).map((part, i) =>
        part.code ? (
          <code key={i} className="inline-code">
            {part.text}
          </code>
        ) : (
          part.text
        ),
      )}
    </>
  );
}
