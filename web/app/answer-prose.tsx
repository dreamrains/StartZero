import { Fragment, type ReactNode } from "react";
import katex from "katex";
import type { Answer } from "./api";
import { cells } from "./answer-layout";
import { DataTable } from "./ui";

function Formula({ source, display = false, fence = display ? "$$" : "$" }: { source: string; display?: boolean; fence?: string }) {
  const Tag = display ? "div" : "span";
  try {
    const html = katex.renderToString(source, { displayMode: display, trust: false, strict: "ignore" });
    return <Tag className={display ? "sk-formula" : "sk-math"} dangerouslySetInnerHTML={{ __html: html }} />;
  } catch {
    return <Tag>{fence === "\\(" ? `\\(${source}\\)` : fence === "\\[" ? `\\[${source}\\]` : `${fence}${source}${fence}`}</Tag>;
  }
}

// Inline tokens, longest marker first. A \( … \) span is LaTeX like $ … $; a backslash before punctuation
// is a Markdown escape that shows the punctuation itself (exec\_a1 → exec_a1).
const INLINE = /(\[\[[^\]\n]+\]\]|`[^`]+`|\*\*[^*\n]+\*\*|\\\((?![\s])(?:\\.|[^\\\n])+?(?<!\s)\\\)|(?<!\\)\$(?![\s$])(?:\\.|[^\n$])+?(?<!\s)\$(?![\d$])|~~[^~\n]+~~|\[[^\]\n]+\]\(https?:\/\/[^)\s]+\)|(?<!\*)\*(?![\s*])[^*\n]+?(?<!\s)\*(?!\*)|\\[!-/:-@\[-`{-~])/;

function inline(text: string, citations: Answer["citations"]) {
  return text.split(INLINE).map((part, index) => {
    if (!(index % 2)) return part;
    if (part.startsWith("[[")) {
      const key = part.slice(2, -2);
      return Object.hasOwn(citations, key) ? <sup key={index} className="sk-ref" data-tip={citations[key]}>{key}</sup> : part;
    }
    if (part.startsWith("\\(")) return <Formula key={index} source={part.slice(2, -2)} fence="\\(" />;
    if (part.startsWith("\\")) return part.slice(1);
    if (part.startsWith("[")) {
      const end = part.indexOf("](");
      return <span className="sk-wlink" key={index}>{part.slice(1, end)} <span className="sk-wlink__url">{part.slice(end + 2, -1)}</span></span>;
    }
    if (part.startsWith("**")) return <strong key={index}>{inline(part.slice(2, -2), citations)}</strong>;
    if (part.startsWith("*")) return <em key={index}>{inline(part.slice(1, -1), citations)}</em>;
    if (part.startsWith("~~")) return <del key={index}>{inline(part.slice(2, -2), citations)}</del>;
    if (part.startsWith("$")) return <Formula key={index} source={part.slice(1, -1)} />;
    return <code key={index}>{part.slice(1, -1)}</code>;
  });
}

const marker = /^([ \t]*)(?:(\d{1,9})[.)]|[-*+])\s+(.+)$/;
const boundary = /^\s*(?:#{1,6}\s|---\s*$|>|\*\*[^*\n]{1,60}\*\*[：:。！!]?\s*$)/;

function prose(text: string, citations: Answer["citations"], lead = false, previous?: number, depth = 0) {
  const lines = text.split(/\r?\n/);
  const nodes: ReactNode[] = [];
  let at = 0;
  let next = previous;
  const table = () => lines[at].includes("|") && /^\s*\|?\s*:?-{2,}/.test(lines[at + 1] ?? "") && !!lines[at + 2]?.includes("|");
  const startsBlock = () => !lines[at].trim() || boundary.test(lines[at]) || table();
  const indent = (line: string) => line.match(/^\s*/)![0].replaceAll("\t", "    ").length;

  function list(level: number, resume?: number) {
    const key = at;
    const inset = indent(lines[at]);
    const first = marker.exec(lines[at])![2];
    const ordered = first !== undefined;
    const start = first === "1" && resume !== undefined ? resume : Number(first ?? 1);
    const Tag = ordered ? "ol" : "ul";
    let number = start;
    const items: ReactNode[] = [];
    while (at < lines.length) {
      const item = marker.exec(lines[at]);
      if (!item || indent(lines[at]) !== inset || (item[2] !== undefined) !== ordered) break;
      const row = at++;
      const jump = ordered && item[2] !== "1" && Number(item[2]) !== number;
      if (jump) number = Number(item[2]);
      const body: ReactNode[] = [];
      let value = item[3];
      while (at < lines.length && !startsBlock()) {
        if (marker.test(lines[at])) {
          if (indent(lines[at]) <= inset || level >= 32) break;
          if (value) body.push(<span key={"t" + at} className="sk-anslist__text sz-lines">{inline(value, citations)}</span>);
          value = "";
          body.push(list(level + 1));
        } else {
          if (level && indent(lines[at]) < inset) break;
          value += (value ? "\n" : "") + lines[at++].trimStart();
        }
      }
      const mark = ordered ? String(number) + "." : level === 1 ? "–" : "•";
      items.push(<li key={row} value={jump ? number : undefined}>
        <span className="sk-anslist__mark" aria-hidden="true">{mark}</span>
        {body}{value && <span className="sk-anslist__text sz-lines">{inline(value, citations)}</span>}
      </li>);
      if (ordered) number++;
    }
    if (!level) next = ordered ? number : undefined;
    return <Tag key={key} className={"sk-anslist sz-anslist" + (level ? " sk-anslist--nested" : "")}
      role="list" start={ordered ? start : undefined}>{items}</Tag>;
  }

  while (at < lines.length) {
    const key = at;
    const line = lines[at].trim();
    if (!line) { at++; continue; }
    if (marker.test(lines[at])) { nodes.push(list(0, next)); continue; }
    next = undefined;
    if (line.startsWith(">") && depth < 16) {
      const quoted: string[] = [];
      while (at < lines.length && /^\s*>/.test(lines[at])) quoted.push(lines[at++].replace(/^\s*> ?/, ""));
      nodes.push(<blockquote className="sk-answer__quote sz-quote" key={key}>
        {prose(quoted.join("\n"), citations, false, undefined, depth + 1).nodes}</blockquote>);
    } else if (table()) {
      at += 2;
      while (at < lines.length && lines[at].includes("|")) at++;
      nodes.push(<DataTable key={key} columns={cells(line)} rows={lines.slice(key + 2, at).map(cells)} />);
    } else if (line === "---") {
      nodes.push(<hr key={key} className="sk-answer__hr sz-rule" />);
      at++;
    } else if (/^#{1,6}\s/.test(line)) {
      nodes.push(<h3 key={key}>{inline(line.replace(/^#{1,6}\s+/, ""), citations)}</h3>);
      at++;
    } else {
      at++;
      const heading = boundary.test(line) && !line.startsWith(">");
      if (!heading && !depth) while (at < lines.length && !startsBlock() && !marker.test(lines[at])) at++;
      nodes.push(<p key={key} className={lead && !nodes.length ? "sk-lead" : heading ? "sk-answer__h" : "sz-lines"}>
        {inline(lines.slice(key, at).join("\n").trim(), citations)}</p>);
    }
  }
  return { nodes, next };
}

// Only a consecutive list can resume across answer blocks, including a result between them.
// A new explicit start wins. Quotes, code, tables and display math have their own scope.
// Fenced code, display math written with $$ … $$ or \[ … \], each taken whole before the prose is parsed.
const BLOCKS = /(`{3}[^\n]*\n[\s\S]*?`{3}|(?:^|\n)\s*\$\$[\s\S]+?\$\$(?=\s*(?:\n|$))|\\\[[^\[][\s\S]+?\\\])/;
function renderText(text: string, citations: Answer["citations"], lead = false, sources?: ReactNode, previous?: number) {
  let next = previous;
  const nodes: ReactNode[] = [];
  const parts = text.split(BLOCKS);
  for (const [group, part] of parts.entries()) {
    if (group % 2) {
      next = undefined;
      const math = part.trim();
      nodes.push(math.startsWith("$$") ? <Formula key={group} display source={math.slice(2, -2)} /> :
        math.startsWith("\\[") ? <Formula key={group} display fence="\\[" source={math.slice(2, -2)} /> :
        <pre key={group} className="sk-answer__pre"><code>{part.slice(part.indexOf("\n") + 1, -3)}</code></pre>);
    } else {
      const parsed = prose(part, citations, lead && !nodes.length, next);
      next = parsed.next;
      if (parsed.nodes.length) {
        nodes.push(<Fragment key={group}>{parsed.nodes[0]}</Fragment>);
        if (parsed.nodes.length > 1) nodes.push(<Fragment key={"rest" + group}>{parsed.nodes.slice(1)}</Fragment>);
      }
    }
  }
  return { next, content: <>{nodes[0]}{sources}{nodes.slice(1)}</> };
}

export function Text({ text, citations }: { text: string; citations: Answer["citations"] }) {
  return renderText(text, citations).content;
}

export function answerProse(groups: ({kind: "text"; block: {text: string}} | {kind: "hypotheses"})[],
  citations: Answer["citations"], sources: ReactNode) {
  let next: number | undefined;
  return groups.map((group, index) => {
    if (group.kind === "hypotheses") { next = undefined; return; }
    const parsed = renderText(group.block.text, citations, index === 0, index === 0 && sources, next);
    next = parsed.next;
    return parsed.content;
  });
}
