/**
 * Safe Markdown subset for in-app Help Center guides.
 *
 * Guide text is rendered as React nodes, never as HTML. Raw tags in the source
 * stay literal text, so a guide cannot inject markup.
 */

export type MdInline =
  | { type: 'text'; value: string }
  | { type: 'strong'; children: MdInline[] }
  | { type: 'em'; children: MdInline[] }
  | { type: 'code'; value: string }
  | { type: 'link'; href: string; children: MdInline[] }
  | { type: 'image'; src: string; alt: string };

export type MdBlock =
  | { type: 'heading'; level: 1 | 2 | 3 | 4; children: MdInline[] }
  | { type: 'paragraph'; children: MdInline[] }
  | { type: 'blockquote'; children: MdInline[] }
  | { type: 'ul'; items: MdInline[][] }
  | { type: 'ol'; items: MdInline[][] }
  | { type: 'table'; headers: MdInline[][]; rows: MdInline[][][] }
  | { type: 'hr' }
  | { type: 'image'; src: string; alt: string };

const HEADING = /^(#{1,4})\s+(.+)$/;
const UL = /^[-*]\s+(.+)$/;
const OL = /^\d+\.\s+(.+)$/;
const HR = /^(-{3,}|\*{3,})$/;
const IMAGE_ONLY = /^!\[([^\]]*)\]\(([^)]+)\)$/;
const TABLE_ROW = /^\|(.+)\|$/;
const TABLE_DIVIDER = /^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$/;

export function parseMarkdown(source: string): MdBlock[] {
  const lines = source.replace(/\r\n/g, '\n').split('\n');
  const blocks: MdBlock[] = [];
  let i = 0;

  const flushParagraph = (buf: string[]) => {
    const text = buf.join(' ').trim();
    if (text) blocks.push({ type: 'paragraph', children: parseInline(text) });
    buf.length = 0;
  };

  while (i < lines.length) {
    const raw = lines[i];
    const line = raw.trimEnd();
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }
    if (trimmed.startsWith('<!--')) {
      while (i < lines.length && !lines[i].includes('-->')) i += 1;
      i += 1;
      continue;
    }
    if (HR.test(trimmed)) {
      blocks.push({ type: 'hr' });
      i += 1;
      continue;
    }
    const heading = trimmed.match(HEADING);
    if (heading) {
      blocks.push({
        type: 'heading',
        level: heading[1].length as 1 | 2 | 3 | 4,
        children: parseInline(heading[2].trim()),
      });
      i += 1;
      continue;
    }
    const imageOnly = trimmed.match(IMAGE_ONLY);
    if (imageOnly) {
      blocks.push({ type: 'image', src: imageOnly[2].trim(), alt: imageOnly[1] });
      i += 1;
      continue;
    }
    if (trimmed.startsWith('>')) {
      const quote: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quote.push(lines[i].trim().replace(/^>\s?/, ''));
        i += 1;
      }
      blocks.push({ type: 'blockquote', children: parseInline(quote.join(' ').trim()) });
      continue;
    }
    if (TABLE_ROW.test(trimmed) && i + 1 < lines.length && TABLE_DIVIDER.test(lines[i + 1].trim())) {
      const headers = splitTableRow(trimmed).map(parseInline);
      i += 2;
      const rows: MdInline[][][] = [];
      while (i < lines.length && TABLE_ROW.test(lines[i].trim())) {
        rows.push(splitTableRow(lines[i].trim()).map(parseInline));
        i += 1;
      }
      blocks.push({ type: 'table', headers, rows });
      continue;
    }
    if (UL.test(trimmed)) {
      const items: MdInline[][] = [];
      while (i < lines.length && UL.test(lines[i].trim())) {
        items.push(parseInline(lines[i].trim().replace(UL, '$1')));
        i += 1;
      }
      blocks.push({ type: 'ul', items });
      continue;
    }
    if (OL.test(trimmed)) {
      const items: MdInline[][] = [];
      while (i < lines.length && OL.test(lines[i].trim())) {
        items.push(parseInline(lines[i].trim().replace(OL, '$1')));
        i += 1;
      }
      blocks.push({ type: 'ol', items });
      continue;
    }

    const para: string[] = [trimmed];
    i += 1;
    while (i < lines.length) {
      const next = lines[i].trim();
      if (
        !next ||
        next.startsWith('#') ||
        next.startsWith('>') ||
        next.startsWith('<!--') ||
        HR.test(next) ||
        UL.test(next) ||
        OL.test(next) ||
        IMAGE_ONLY.test(next) ||
        TABLE_ROW.test(next)
      ) {
        break;
      }
      para.push(next);
      i += 1;
    }
    flushParagraph(para);
  }

  return blocks;
}

function splitTableRow(line: string): string[] {
  return line
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map(cell => cell.trim());
}

export function parseInline(text: string): MdInline[] {
  const nodes: MdInline[] = [];
  let i = 0;

  const pushText = (value: string) => {
    if (!value) return;
    const last = nodes[nodes.length - 1];
    if (last?.type === 'text') last.value += value;
    else nodes.push({ type: 'text', value });
  };

  while (i < text.length) {
    if (text.startsWith('![', i)) {
      const closeAlt = text.indexOf(']', i + 2);
      if (closeAlt !== -1 && text[closeAlt + 1] === '(') {
        const closeSrc = text.indexOf(')', closeAlt + 2);
        if (closeSrc !== -1) {
          nodes.push({
            type: 'image',
            alt: text.slice(i + 2, closeAlt),
            src: text.slice(closeAlt + 2, closeSrc).trim(),
          });
          i = closeSrc + 1;
          continue;
        }
      }
    }
    if (text[i] === '[') {
      const closeLabel = text.indexOf(']', i + 1);
      if (closeLabel !== -1 && text[closeLabel + 1] === '(') {
        const closeHref = text.indexOf(')', closeLabel + 2);
        if (closeHref !== -1) {
          nodes.push({
            type: 'link',
            href: text.slice(closeLabel + 2, closeHref).trim(),
            children: parseInline(text.slice(i + 1, closeLabel)),
          });
          i = closeHref + 1;
          continue;
        }
      }
    }
    if (text.startsWith('**', i)) {
      const end = text.indexOf('**', i + 2);
      if (end !== -1) {
        nodes.push({ type: 'strong', children: parseInline(text.slice(i + 2, end)) });
        i = end + 2;
        continue;
      }
    }
    if (text[i] === '`') {
      const end = text.indexOf('`', i + 1);
      if (end !== -1) {
        nodes.push({ type: 'code', value: text.slice(i + 1, end) });
        i = end + 1;
        continue;
      }
    }
    if (text[i] === '*' && text[i + 1] !== '*') {
      const end = text.indexOf('*', i + 1);
      if (end !== -1) {
        nodes.push({ type: 'em', children: parseInline(text.slice(i + 1, end)) });
        i = end + 1;
        continue;
      }
    }
    pushText(text[i]);
    i += 1;
  }

  return nodes;
}

const GUIDE_FILE_TO_ID: Record<string, string> = {
  '01-getting-started.md': 'getting-started',
  '02-operator-shop-floor.md': 'operator',
  '03-warehouse.md': 'warehouse',
  '04-planner-supervisor-manager.md': 'planner',
  '05-administrator-it.md': 'admin',
  'glossary.md': 'glossary',
  'refusal-poster.md': 'refusals',
};

export function resolveHelpHref(href: string): { kind: 'guide'; id: string } | { kind: 'external'; href: string } | { kind: 'hash'; hash: string } | { kind: 'unsafe' } {
  const trimmed = href.trim();
  if (!trimmed || trimmed.startsWith('javascript:') || trimmed.startsWith('data:')) return { kind: 'unsafe' };
  if (trimmed.startsWith('#')) return { kind: 'hash', hash: trimmed };
  if (/^https?:\/\//i.test(trimmed)) return { kind: 'external', href: trimmed };
  const file = trimmed.replace(/^\.\//, '').split('#')[0];
  const id = GUIDE_FILE_TO_ID[file];
  if (id) return { kind: 'guide', id };
  return { kind: 'unsafe' };
}

export function resolveHelpImageSrc(src: string): string | null {
  const trimmed = src.trim();
  if (!trimmed || trimmed.startsWith('javascript:') || trimmed.startsWith('data:')) return null;
  if (/^https?:\/\//i.test(trimmed)) return null;
  const file = trimmed.replace(/^\.\//, '').replace(/^images\//, '');
  if (!/^[A-Za-z0-9._-]+\.(png|jpg|jpeg|gif|webp)$/.test(file)) return null;
  return `/help-images/${file}`;
}
