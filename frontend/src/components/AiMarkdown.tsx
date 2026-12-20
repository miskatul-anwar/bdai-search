import React, { useState } from "react";
import { Check, Copy } from "lucide-react";
import { cn } from "@/lib/utils";

interface AiMarkdownProps {
  text: string;
  compact?: boolean;
  className?: string;
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);

  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      // clipboard blocked
    }
  };

  return (
    <div className="et-ai-codeblock">
      <div className="et-ai-codehead">
        <span>{lang || "code"}</span>
        <button
          type="button"
          onClick={() => void onCopy()}
          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text)] cursor-pointer"
        >
          {copied ? <Check className="h-3 w-3 text-[#1e8e3e] dark:text-[#81c995]" /> : <Copy className="h-3 w-3" />}
          <span>{copied ? "Copied" : "Copy"}</span>
        </button>
      </div>
      <pre>
        <code>{code}</code>
      </pre>
    </div>
  );
}

/** XSS-safe inline markdown tokenizer: `code`, **bold**, *italic*, [label](https://...). */
function renderInline(input: string): React.ReactNode[] {
  const pattern = /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\(https?:\/\/[^\s)]+\)|(?<!\*)\*[^*\n]+\*(?!\*))/g;
  const out: React.ReactNode[] = [];
  let last = 0;
  let match: RegExpExecArray | null;
  let idx = 0;

  while ((match = pattern.exec(input)) !== null) {
    if (match.index > last) {
      out.push(input.slice(last, match.index));
    }
    const token = match[0];
    if (token.startsWith("`") && token.endsWith("`")) {
      out.push(
        <code key={idx++} className="et-inline-code">
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith("**") && token.endsWith("**")) {
      out.push(<strong key={idx++}>{renderInline(token.slice(2, -2))}</strong>);
    } else if (token.startsWith("[")) {
      const m = token.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
      if (m) {
        out.push(
          <a key={idx++} href={m[2]} target="_blank" rel="noreferrer">
            {m[1]}
          </a>,
        );
      } else {
        out.push(token);
      }
    } else if (token.startsWith("*") && token.endsWith("*")) {
      out.push(<em key={idx++}>{token.slice(1, -1)}</em>);
    }
    last = pattern.lastIndex;
  }

  if (last < input.length) {
    out.push(input.slice(last));
  }
  return out;
}

const HEADING_RE = /^(#{1,4})\s+(.+)$/;
const UL_RE = /^\s*[-*•]\s+(.+)$/;
const OL_RE = /^\s*\d+[.)]\s+(.+)$/;
const QUOTE_RE = /^\s*>\s?(.*)$/;
const HR_RE = /^\s*([-*_])\1{2,}\s*$/;
const TABLE_SEP_RE = /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/;

function splitTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

/**
 * Custom HTML/CSS markdown renderer tailored for modern AI agent responses.
 * Safely renders headings, custom-bullet lists, ordered lists, inline code chips,
 * fenced code blocks with copy button, tables, and callout blockquotes.
 */
export function AiMarkdown({ text, compact = false, className }: AiMarkdownProps) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    // Fenced code block ```lang ... ```
    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim();
      const buf: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        buf.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++; // skip closing fence
      blocks.push(<CodeBlock key={key++} lang={lang} code={buf.join("\n")} />);
      continue;
    }

    // Horizontal rule
    if (HR_RE.test(trimmed)) {
      blocks.push(<hr key={key++} className="et-ai-hr" />);
      i++;
      continue;
    }

    // Headings (# .. ####)
    const hm = raw.match(HEADING_RE);
    if (hm) {
      const level = hm[1].length;
      const content = renderInline(hm[2].trim());
      if (level <= 2) {
        blocks.push(
          <h2 key={key++} className="et-ai-h2">
            {content}
          </h2>,
        );
      } else if (level === 3) {
        blocks.push(
          <h3 key={key++} className="et-ai-h3">
            {content}
          </h3>,
        );
      } else {
        blocks.push(
          <h4 key={key++} className="et-ai-h4">
            {content}
          </h4>,
        );
      }
      i++;
      continue;
    }

    // Markdown table
    if (raw.includes("|") && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1])) {
      const headers = splitTableRow(raw);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitTableRow(lines[i]));
        i++;
      }
      blocks.push(
        <div key={key++} className="et-ai-table-wrap">
          <table>
            <thead>
              <tr>
                {headers.map((h, ci) => (
                  <th key={ci}>{renderInline(h)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri}>
                  {r.map((cell, ci) => (
                    <td key={ci}>{renderInline(cell)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    // Blockquote
    if (QUOTE_RE.test(raw)) {
      const qLines: string[] = [];
      while (i < lines.length && QUOTE_RE.test(lines[i])) {
        const m = lines[i].match(QUOTE_RE);
        if (m) qLines.push(m[1]);
        i++;
      }
      blocks.push(
        <blockquote key={key++} className="et-ai-quote">
          {renderInline(qLines.join(" "))}
        </blockquote>,
      );
      continue;
    }

    // Unordered list
    if (UL_RE.test(raw)) {
      const items: string[] = [];
      while (i < lines.length && UL_RE.test(lines[i])) {
        const m = lines[i].match(UL_RE);
        if (m) items.push(m[1]);
        i++;
      }
      blocks.push(
        <ul key={key++} className="et-ai-list">
          {items.map((item, ii) => (
            <li key={ii}>{renderInline(item)}</li>
          ))}
        </ul>,
      );
      continue;
    }

    // Ordered list
    if (OL_RE.test(raw)) {
      const items: string[] = [];
      while (i < lines.length && OL_RE.test(lines[i])) {
        const m = lines[i].match(OL_RE);
        if (m) items.push(m[1]);
        i++;
      }
      blocks.push(
        <ol key={key++} className="et-ai-ol">
          {items.map((item, ii) => (
            <li key={ii}>{renderInline(item)}</li>
          ))}
        </ol>,
      );
      continue;
    }

    // Paragraph (stop as soon as the next line starts a heading, list, quote, fence, or table)
    const pLines: string[] = [raw.trim()];
    i++;
    while (i < lines.length) {
      const next = lines[i];
      if (
        !next.trim() ||
        next.trim().startsWith("```") ||
        HEADING_RE.test(next) ||
        UL_RE.test(next) ||
        OL_RE.test(next) ||
        QUOTE_RE.test(next) ||
        HR_RE.test(next) ||
        (next.includes("|") && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1]))
      ) {
        break;
      }
      pLines.push(next.trim());
      i++;
    }

    const joined = pLines.join(" ");
    // Treat standalone bold section lines like "**Hierarchy Structure:**" as a crisp subheading
    if (/^\*\*[^*]+:?\*\*$/.test(joined) || /^\*\*[^*]+\*\*:$/.test(joined)) {
      const cleanTitle = joined.replace(/\*\*/g, "").replace(/:$/, "");
      blocks.push(
        <h3 key={key++} className="et-ai-h3">
          {cleanTitle}
        </h3>,
      );
    } else {
      blocks.push(
        <p key={key++} className="et-ai-p">
          {renderInline(joined)}
        </p>,
      );
    }
  }

  return (
    <div className={cn("et-ai-prose", compact && "et-ai-prose-compact", className)}>
      {blocks}
    </div>
  );
}
