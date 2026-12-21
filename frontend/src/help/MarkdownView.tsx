import React, { useEffect, useMemo, useRef } from 'react';
import {
  githubHeadingSlug,
  inlinePlainText,
  parseMarkdown,
  resolveHelpHref,
  resolveHelpImageSrc,
  uniqueHeadingId,
  type MdBlock,
  type MdInline,
} from './markdown';

interface MarkdownViewProps {
  source: string;
  onOpenGuide?: (guideId: string) => void;
}

export default function MarkdownView({ source, onOpenGuide }: MarkdownViewProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const blocks = useMemo(() => parseMarkdown(source), [source]);
  const headingIds = useMemo(() => assignHeadingIds(blocks), [blocks]);

  useEffect(() => {
    const hash = window.location.hash.replace(/^#/, '');
    if (!hash) return;
    scrollHelpHeading(rootRef.current, hash);
  }, [source]);

  return (
    <div ref={rootRef} className="help-markdown space-y-3 text-sm leading-relaxed text-fd-body">
      {blocks.map((block, index) => (
        <MarkdownBlock
          key={index}
          block={block}
          headingId={block.type === 'heading' ? headingIds.get(block) : undefined}
          onOpenGuide={onOpenGuide}
          rootRef={rootRef}
        />
      ))}
    </div>
  );
}

function assignHeadingIds(blocks: MdBlock[]): Map<MdBlock, string> {
  const used = new Map<string, number>();
  const ids = new Map<MdBlock, string>();
  const walk = (nodes: MdBlock[]) => {
    for (const block of nodes) {
      if (block.type === 'heading') {
        ids.set(block, uniqueHeadingId(githubHeadingSlug(inlinePlainText(block.children)), used));
      } else if (block.type === 'ul' || block.type === 'ol') {
        for (const item of block.items) walk(item.blocks);
      }
    }
  };
  walk(blocks);
  return ids;
}

function scrollHelpHeading(root: HTMLElement | null, rawId: string) {
  if (!root) return;
  const id = decodeURIComponent(rawId);
  const heading = root.querySelector(`#${cssEscape(id)}`);
  heading?.scrollIntoView({ block: 'start' });
}

function cssEscape(value: string): string {
  if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') return CSS.escape(value);
  return value.replace(/[^A-Za-z0-9_-]/g, '\\$&');
}

function MarkdownBlock({
  block,
  headingId,
  onOpenGuide,
  rootRef,
}: {
  block: MdBlock;
  headingId?: string;
  onOpenGuide?: (guideId: string) => void;
  rootRef: React.RefObject<HTMLDivElement | null>;
}) {
  switch (block.type) {
    case 'heading': {
      const Tag = `h${block.level}` as 'h1' | 'h2' | 'h3' | 'h4';
      const size =
        block.level === 1
          ? 'text-2xl font-bold text-fd-ink'
          : block.level === 2
            ? 'text-lg font-semibold text-fd-ink mt-4'
            : 'text-base font-semibold text-fd-ink mt-3';
      return (
        <Tag id={headingId} className={size}>
          <Inline nodes={block.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
        </Tag>
      );
    }
    case 'paragraph':
      return (
        <p>
          <Inline nodes={block.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
        </p>
      );
    case 'blockquote':
      return (
        <blockquote className="border-l-2 border-fd-blue/60 bg-fd-sunken px-3 py-2 text-fd-body">
          <Inline nodes={block.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
        </blockquote>
      );
    case 'ul':
      return (
        <ul className="list-disc space-y-1 pl-5">
          {block.items.map((item, itemIndex) => (
            <li key={itemIndex}>
              <Inline nodes={item.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
              {item.blocks.length > 0 && (
                <div className="mt-1 space-y-2">
                  {item.blocks.map((nested, nestedIndex) => (
                    <MarkdownBlock
                      key={nestedIndex}
                      block={nested}
                      onOpenGuide={onOpenGuide}
                      rootRef={rootRef}
                    />
                  ))}
                </div>
              )}
            </li>
          ))}
        </ul>
      );
    case 'ol':
      return (
        <ol className="list-decimal space-y-1 pl-5">
          {block.items.map((item, itemIndex) => (
            <li key={itemIndex}>
              <Inline nodes={item.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
              {item.blocks.length > 0 && (
                <div className="mt-1 space-y-2">
                  {item.blocks.map((nested, nestedIndex) => (
                    <MarkdownBlock
                      key={nestedIndex}
                      block={nested}
                      onOpenGuide={onOpenGuide}
                      rootRef={rootRef}
                    />
                  ))}
                </div>
              )}
            </li>
          ))}
        </ol>
      );
    case 'table':
      return (
        <div className="overflow-x-auto">
          <table className="min-w-full border-collapse text-left text-sm">
            <thead>
              <tr>
                {block.headers.map((header, headerIndex) => (
                  <th key={headerIndex} className="border border-fd-line bg-fd-sunken px-2 py-1.5 font-semibold text-fd-ink">
                    <Inline nodes={header} onOpenGuide={onOpenGuide} rootRef={rootRef} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex} className="border border-fd-line px-2 py-1.5 align-top">
                      <Inline nodes={cell} onOpenGuide={onOpenGuide} rootRef={rootRef} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case 'hr':
      return <hr className="border-fd-line" />;
    case 'image': {
      const src = resolveHelpImageSrc(block.src);
      if (!src) return null;
      return (
        <figure className="overflow-hidden rounded border border-fd-line bg-fd-sunken">
          <img src={src} alt={block.alt} className="h-auto w-full" />
          {block.alt && <figcaption className="px-3 py-2 text-xs text-fd-mute">{block.alt}</figcaption>}
        </figure>
      );
    }
    default:
      return null;
  }
}

function Inline({
  nodes,
  onOpenGuide,
  rootRef,
}: {
  nodes: MdInline[];
  onOpenGuide?: (guideId: string) => void;
  rootRef: React.RefObject<HTMLDivElement | null>;
}) {
  return (
    <>
      {nodes.map((node, index) => {
        switch (node.type) {
          case 'text':
            return <React.Fragment key={index}>{node.value}</React.Fragment>;
          case 'strong':
            return (
              <strong key={index} className="font-semibold text-fd-ink">
                <Inline nodes={node.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
              </strong>
            );
          case 'em':
            return (
              <em key={index}>
                <Inline nodes={node.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
              </em>
            );
          case 'code':
            return (
              <code key={index} className="rounded bg-fd-sunken px-1 py-0.5 font-mono text-[12px] text-fd-ink">
                {node.value}
              </code>
            );
          case 'image': {
            const src = resolveHelpImageSrc(node.src);
            if (!src) return null;
            return <img key={index} src={src} alt={node.alt} className="inline h-auto max-w-full" />;
          }
          case 'link': {
            const resolved = resolveHelpHref(node.href);
            if (resolved.kind === 'guide') {
              return (
                <button
                  key={index}
                  type="button"
                  className="text-fd-blue underline-offset-2 hover:underline"
                  onClick={() => onOpenGuide?.(resolved.id)}
                >
                  <Inline nodes={node.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
                </button>
              );
            }
            if (resolved.kind === 'external') {
              return (
                <a
                  key={index}
                  href={resolved.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-fd-blue underline-offset-2 hover:underline"
                >
                  <Inline nodes={node.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
                </a>
              );
            }
            if (resolved.kind === 'hash') {
              return (
                <a
                  key={index}
                  href={resolved.hash}
                  className="text-fd-blue underline-offset-2 hover:underline"
                  onClick={event => {
                    event.preventDefault();
                    const id = resolved.hash.replace(/^#/, '');
                    scrollHelpHeading(rootRef.current, id);
                    if (window.location.hash !== resolved.hash) {
                      const { pathname, search } = window.location;
                      window.history.replaceState(
                        window.history.state,
                        '',
                        `${pathname}${search}${resolved.hash}`
                      );
                    }
                  }}
                >
                  <Inline nodes={node.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
                </a>
              );
            }
            return (
              <span key={index}>
                <Inline nodes={node.children} onOpenGuide={onOpenGuide} rootRef={rootRef} />
              </span>
            );
          }
          default:
            return null;
        }
      })}
    </>
  );
}
