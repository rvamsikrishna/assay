import type { ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";

import { parseShield, textOn, type Shield } from "../lib/shields";

// PR text and model output are untrusted. Markdown is sanitised, raw HTML is skipped, and
// images are never loaded: a prompt-injected answer must not leak data through an image URL.
// (The content security policy also blocks remote images.) A shields.io badge is drawn here
// from its URL instead, so the badges on posted comments look in the preview as on GitHub.

function ShieldBadge({ shield, alt }: { shield: Shield; alt: string | undefined }) {
  const part = (hex: string) => ({ background: `#${hex}`, color: textOn(hex) });
  return (
    <span className="shield" role="img" aria-label={alt ?? shield.message}>
      {shield.label !== null && (
        <span className="shield-part" style={part(shield.labelColour)}>
          {shield.label}
        </span>
      )}
      <span className="shield-part" style={part(shield.colour)}>
        {shield.message}
      </span>
    </span>
  );
}

const baseComponents: Components = {
  img: ({ alt, src }) => {
    const shield = parseShield(typeof src === "string" ? src : undefined);
    return shield ? (
      <ShieldBadge shield={shield} alt={alt} />
    ) : (
      <span className="md-image">[image{alt ? `: ${alt}` : ""}]</span>
    );
  },
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow">
      {children}
    </a>
  ),
};

interface Props {
  text: string;
  /** Return a replacement for an inline code span, or null to render it normally. */
  renderInlineCode?: (code: string) => ReactNode;
}

export function Markdown({ text, renderInlineCode }: Props) {
  const components: Components = renderInlineCode
    ? {
        ...baseComponents,
        code: ({ className, children }) => {
          const replaced = typeof children === "string" && !className ? renderInlineCode(children) : null;
          return replaced ?? <code className={className}>{children}</code>;
        },
      }
    : baseComponents;
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeSanitize]}
        components={components}
        skipHtml
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
