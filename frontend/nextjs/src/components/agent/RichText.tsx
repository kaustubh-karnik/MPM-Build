import { Fragment, ReactNode } from "react";

/**
 * Just enough Markdown for agent replies: ``` fences, `code`, **bold**, headings and
 * list bullets. Builds React elements only (no HTML injection), so model output can't
 * inject markup.
 */
export function RichText({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  const lines = text.split("\n");
  let i = 0;
  let paragraph: string[] = [];

  const flush = () => {
    if (paragraph.length) {
      blocks.push(
        <p key={`p${blocks.length}`} className="rt-p">
          {paragraph.map((line, n) => (
            <Fragment key={n}>
              {n > 0 && <br />}
              {inline(line)}
            </Fragment>
          ))}
        </p>,
      );
      paragraph = [];
    }
  };

  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(/^\s*```(\S*)\s*$/);
    if (fence) {
      flush();
      const code: string[] = [];
      i += 1;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
        code.push(lines[i]);
        i += 1;
      }
      blocks.push(
        <pre key={`c${blocks.length}`} className="rt-code" data-lang={fence[1] || undefined}>
          {code.join("\n")}
        </pre>,
      );
      i += 1;
      continue;
    }
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      flush();
      blocks.push(
        <p key={`h${blocks.length}`} className={`rt-h rt-h${heading[1].length}`}>
          {inline(heading[2])}
        </p>,
      );
    } else if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      flush();
      const items: string[] = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""));
        i += 1;
      }
      blocks.push(
        <ul key={`l${blocks.length}`} className="rt-list">
          {items.map((item, n) => (
            <li key={n}>{inline(item)}</li>
          ))}
        </ul>,
      );
      continue;
    } else if (!line.trim()) {
      flush();
    } else {
      paragraph.push(line);
    }
    i += 1;
  }
  flush();
  return <div className="rt">{blocks}</div>;
}

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  const pattern = /(`[^`]+`|\*\*[^*]+\*\*)/g;
  let last = 0;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text))) {
    if (match.index > last) out.push(text.slice(last, match.index));
    const token = match[0];
    out.push(
      token.startsWith("`") ? (
        <code key={match.index} className="rt-inline">
          {token.slice(1, -1)}
        </code>
      ) : (
        <strong key={match.index}>{token.slice(2, -2)}</strong>
      ),
    );
    last = match.index + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
