import type { ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";

// PR text and model output are untrusted. Markdown is sanitised, raw HTML is skipped, and
// images are never loaded: a prompt-injected answer must not leak data through an image URL.
// (The content security policy also blocks remote images.)

const baseComponents: Components = {
  img: ({ alt }) => <span className="md-image">[image{alt ? `: ${alt}` : ""}]</span>,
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
