import fs from 'fs';
import path from 'path';
import {
  githubHeadingSlug,
  inlinePlainText,
  parseInline,
  parseMarkdown,
  resolveHelpHref,
  resolveHelpImageSrc,
  uniqueHeadingId,
} from './markdown';

const contentDir = path.join(__dirname, 'content');

describe('help markdown parser', () => {
  it('parses headings, lists, tables, and quotes', () => {
    const blocks = parseMarkdown(`# Title

Hello **world**.

- one
- two

| A | B |
| --- | --- |
| 1 | 2 |

> Tip: stay safe
`);
    expect(blocks.map(block => block.type)).toEqual([
      'heading',
      'paragraph',
      'ul',
      'table',
      'blockquote',
    ]);
  });

  it('keeps wrapped list lines and nested bullets inside the parent item', () => {
    const blocks = parseMarkdown(`1. Scan your badge
and wait for the queue.
   - COMPLETE fills in the remaining pieces.
2. Clock out when you leave.
`);
    expect(blocks).toHaveLength(1);
    expect(blocks[0].type).toBe('ol');
    if (blocks[0].type !== 'ol') throw new Error('expected ordered list');
    expect(blocks[0].items).toHaveLength(2);
    expect(inlinePlainText(blocks[0].items[0].children)).toContain('Scan your badge and wait for the queue.');
    expect(blocks[0].items[0].blocks[0]?.type).toBe('ul');
    expect(inlinePlainText(blocks[0].items[1].children)).toBe('Clock out when you leave.');
  });

  it('keeps a numbered checklist together across blank lines and nested notes', () => {
    const blocks = parseMarkdown(`1. Open the Dashboard.
   - What you'll see: exception tiles.

   ![Dashboard](images/dashboard.png)

2. Open Scheduling.
`);
    expect(blocks).toHaveLength(1);
    if (blocks[0].type !== 'ol') throw new Error('expected ordered list');
    expect(blocks[0].items).toHaveLength(2);
    expect(blocks[0].items[0].blocks.map(block => block.type)).toEqual(['ul', 'image']);
  });

  it('keeps raw HTML as text rather than markup', () => {
    const inlines = parseInline('Use <b>HOLD</b> here');
    expect(inlines).toEqual([{ type: 'text', value: 'Use <b>HOLD</b> here' }]);
  });

  it('resolves in-app guide links and local images only', () => {
    expect(resolveHelpHref('./glossary.md')).toEqual({ kind: 'guide', id: 'glossary' });
    expect(resolveHelpHref('#roles--permissions')).toEqual({ kind: 'hash', hash: '#roles--permissions' });
    expect(resolveHelpHref('javascript:alert(1)')).toEqual({ kind: 'unsafe' });
    expect(resolveHelpImageSrc('images/login.png')).toBe('/help-images/login.png');
    expect(resolveHelpImageSrc('https://evil.example/x.png')).toBeNull();
  });

  it('builds GitHub-style heading anchors that match the bundled guide links', () => {
    expect(githubHeadingSlug('Your work queue: what to run first')).toBe('your-work-queue-what-to-run-first');
    expect(githubHeadingSlug('Roles & permissions')).toBe('roles--permissions');
    expect(githubHeadingSlug('Fixing an over-count (you entered too many)')).toBe(
      'fixing-an-over-count-you-entered-too-many'
    );

    const files = fs.readdirSync(contentDir).filter(file => file.endsWith('.md'));
    for (const file of files) {
      const source = fs.readFileSync(path.join(contentDir, file), 'utf8');
      const ids = headingIdsFor(source);
      const hashPattern = /\]\(#([^)]+)\)/g;
      let match = hashPattern.exec(source);
      while (match) {
        expect(ids.has(match[1])).toBe(true);
        match = hashPattern.exec(source);
      }
    }
  });
});

function headingIdsFor(source: string): Set<string> {
  const used = new Map<string, number>();
  const ids = new Set<string>();
  for (const block of parseMarkdown(source)) {
    if (block.type !== 'heading') continue;
    ids.add(uniqueHeadingId(githubHeadingSlug(inlinePlainText(block.children)), used));
  }
  return ids;
}
