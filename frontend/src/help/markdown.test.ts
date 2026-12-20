import { parseInline, parseMarkdown, resolveHelpHref, resolveHelpImageSrc } from './markdown';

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

  it('keeps raw HTML as text rather than markup', () => {
    const inlines = parseInline('Use <b>HOLD</b> here');
    expect(inlines).toEqual([{ type: 'text', value: 'Use <b>HOLD</b> here' }]);
  });

  it('resolves in-app guide links and local images only', () => {
    expect(resolveHelpHref('./glossary.md')).toEqual({ kind: 'guide', id: 'glossary' });
    expect(resolveHelpHref('javascript:alert(1)')).toEqual({ kind: 'unsafe' });
    expect(resolveHelpImageSrc('images/login.png')).toBe('/help-images/login.png');
    expect(resolveHelpImageSrc('https://evil.example/x.png')).toBeNull();
  });
});
