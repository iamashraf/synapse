// A small Markdown renderer for the GUIDE files. Everything becomes React text nodes: raw HTML is shown as text.
// Covers what the guides use: headings, paragraphs, lists, tables, code, quotes, bold, emphasis, links.
import { type ReactNode } from 'react';
import { demoHash } from './logic.ts';

type Block =
  | { t: 'h'; level: number; text: string }
  | { t: 'p'; text: string }
  | { t: 'code'; text: string }
  | { t: 'quote'; text: string }
  | { t: 'list'; ordered: boolean; items: string[] }
  | { t: 'table'; head: string[]; rows: string[][] }
  | { t: 'hr' };

const LIST = /^\s*([-*+]|\d+[.)])\s+(.*)$/;
const cells = (l: string) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());

export function parseBlocks(md: string): Block[] {
  const lines = md.replace(/\r\n?/g, '\n').split('\n');
  const out: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const l = lines[i] ?? '';
    if (!l.trim()) { i++; continue; }
    if (/^\s*```/.test(l)) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i] ?? '')) body.push(lines[i++] ?? '');
      i++;
      out.push({ t: 'code', text: body.join('\n') });
      continue;
    }
    const h = /^(#{1,6})\s+(.*)$/.exec(l);
    if (h) { out.push({ t: 'h', level: h[1]?.length ?? 1, text: (h[2] ?? '').trim() }); i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) { out.push({ t: 'hr' }); i++; continue; }
    if (l.trim().startsWith('|')) {
      const rows: string[][] = [];
      while (i < lines.length && (lines[i] ?? '').trim().startsWith('|')) rows.push(cells(lines[i++] ?? ''));
      const [head = [], sep, ...rest] = rows;
      const isSep = sep?.every((c) => /^:?-+:?$/.test(c)) ?? false;
      out.push({ t: 'table', head, rows: isSep ? rest : rows.slice(1) });
      continue;
    }
    if (l.startsWith('>')) {
      const body: string[] = [];
      while (i < lines.length && (lines[i] ?? '').startsWith('>')) body.push((lines[i++] ?? '').replace(/^>\s?/, ''));
      out.push({ t: 'quote', text: body.join(' ') });
      continue;
    }
    const li = LIST.exec(l);
    if (li) {
      const ordered = /\d/.test(li[1] ?? '');
      const items: string[] = [];
      while (i < lines.length) {
        const cur = lines[i] ?? '';
        const m = LIST.exec(cur);
        if (m && /\d/.test(m[1] ?? '') === ordered) { items.push(m[2] ?? ''); i++; continue; }
        if (cur.trim() && /^\s+/.test(cur) && items.length > 0) { items.push(`${items.pop() ?? ''} ${cur.trim()}`); i++; continue; }
        break;
      }
      out.push({ t: 'list', ordered, items });
      continue;
    }
    const body: string[] = [];
    while (i < lines.length) {
      const cur = lines[i] ?? '';
      if (!cur.trim() || /^(#{1,6}\s|\s*```|>|\|)/.test(cur) || LIST.test(cur)) break;
      body.push(cur.trim());
      i++;
    }
    out.push({ t: 'p', text: body.join(' ') });
  }
  return out;
}

/** A link target the player can follow: http(s), or another demo's GUIDE.md as an in-app route. Else null. */
export function safeHref(href: string): { href: string; external: boolean } | null {
  if (/^https?:\/\//i.test(href)) return { href, external: true };
  const g = /^(?:\.\.\/)?([a-z0-9][a-z0-9-]*)\/GUIDE\.md$/.exec(href);
  if (g?.[1]) return { href: demoHash(g[1], { tab: 'guide' }), external: false };
  return null;
}

const INLINE = /(`[^`]+`)|(\*\*[^*]+\*\*)|\[([^\]]+)\]\(([^)\s]+)\)|(\*[^*\s][^*]*\*)/g;

export function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let k = 0;
  for (const m of text.matchAll(INLINE)) {
    const at = m.index;
    if (at > last) out.push(text.slice(last, at));
    if (m[1]) out.push(<code key={k++}>{m[1].slice(1, -1)}</code>);
    else if (m[2]) out.push(<strong key={k++}>{inline(m[2].slice(2, -2))}</strong>);
    else if (m[3] !== undefined && m[4] !== undefined) {
      const link = safeHref(m[4]);
      out.push(link
        ? <a key={k++} href={link.href} {...(link.external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}>{inline(m[3])}</a>
        : <span key={k++}>{inline(m[3])}</span>);
    } else if (m[5]) out.push(<em key={k++}>{inline(m[5].slice(1, -1))}</em>);
    last = at + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** Headings move down one level (h1 to h2) because the page already has its h1. */
export function Markdown({ source }: { source: string }) {
  return (
    <div className="md">
      {parseBlocks(source).map((b, i) => {
        switch (b.t) {
          case 'h': {
            const Tag = `h${String(Math.min(6, b.level + 1))}` as 'h2';
            return <Tag key={i}>{inline(b.text)}</Tag>;
          }
          case 'p': return <p key={i}>{inline(b.text)}</p>;
          case 'code': return <pre key={i}><code>{b.text}</code></pre>;
          case 'quote': return <blockquote key={i}>{inline(b.text)}</blockquote>;
          case 'hr': return <hr key={i} />;
          case 'list': {
            const items = b.items.map((it, j) => <li key={j}>{inline(it)}</li>);
            return b.ordered ? <ol key={i}>{items}</ol> : <ul key={i}>{items}</ul>;
          }
          case 'table': return (
            <div key={i} className="md-table">
              <table>
                <thead><tr>{b.head.map((c, j) => <th key={j} scope="col">{inline(c)}</th>)}</tr></thead>
                <tbody>{b.rows.map((r, j) => <tr key={j}>{r.map((c, n) => <td key={n}>{inline(c)}</td>)}</tr>)}</tbody>
              </table>
            </div>
          );
        }
      })}
    </div>
  );
}
