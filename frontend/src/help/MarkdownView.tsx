import React from 'react';
import { parseMarkdown, resolveHelpHref, resolveHelpImageSrc, type MdInline } from './markdown';

interface MarkdownViewProps {
  source: string;
  onOpenGuide?: (guideId: string) => void;
}

export default function MarkdownView({ source, onOpenGuide }: MarkdownViewProps) {
  const blocks = parseMarkdown(source);
  return (
    <div className="help-markdown space-y-3 text-sm leading-relaxed text-fd-body">
      {blocks.map((block, index) => {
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
              <Tag key={index} className={size}>
                <Inline nodes={block.children} onOpenGuide={onOpenGuide} />
              </Tag>
            );
          }
          case 'paragraph':
            return (
              <p key={index}>
                <Inline nodes={block.children} onOpenGuide={onOpenGuide} />
              </p>
            );
          case 'blockquote':
            return (
              <blockquote key={index} className="border-l-2 border-fd-blue/60 bg-fd-sunken px-3 py-2 text-fd-body">
                <Inline nodes={block.children} onOpenGuide={onOpenGuide} />
              </blockquote>
            );
          case 'ul':
            return (
              <ul key={index} className="list-disc space-y-1 pl-5">
                {block.items.map((item, itemIndex) => (
                  <li key={itemIndex}>
                    <Inline nodes={item} onOpenGuide={onOpenGuide} />
                  </li>
                ))}
              </ul>
            );
          case 'ol':
            return (
              <ol key={index} className="list-decimal space-y-1 pl-5">
                {block.items.map((item, itemIndex) => (
                  <li key={itemIndex}>
                    <Inline nodes={item} onOpenGuide={onOpenGuide} />
                  </li>
                ))}
              </ol>
            );
          case 'table':
            return (
              <div key={index} className="overflow-x-auto">
                <table className="min-w-full border-collapse text-left text-sm">
                  <thead>
                    <tr>
                      {block.headers.map((header, headerIndex) => (
                        <th key={headerIndex} className="border border-fd-line bg-fd-sunken px-2 py-1.5 font-semibold text-fd-ink">
                          <Inline nodes={header} onOpenGuide={onOpenGuide} />
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, rowIndex) => (
                      <tr key={rowIndex}>
                        {row.map((cell, cellIndex) => (
                          <td key={cellIndex} className="border border-fd-line px-2 py-1.5 align-top">
                            <Inline nodes={cell} onOpenGuide={onOpenGuide} />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          case 'hr':
            return <hr key={index} className="border-fd-line" />;
          case 'image': {
            const src = resolveHelpImageSrc(block.src);
            if (!src) return null;
            return (
              <figure key={index} className="overflow-hidden rounded border border-fd-line bg-fd-sunken">
                <img src={src} alt={block.alt} className="h-auto w-full" />
                {block.alt && <figcaption className="px-3 py-2 text-xs text-fd-mute">{block.alt}</figcaption>}
              </figure>
            );
          }
          default:
            return null;
        }
      })}
    </div>
  );
}

function Inline({ nodes, onOpenGuide }: { nodes: MdInline[]; onOpenGuide?: (guideId: string) => void }) {
  return (
    <>
      {nodes.map((node, index) => {
        switch (node.type) {
          case 'text':
            return <React.Fragment key={index}>{node.value}</React.Fragment>;
          case 'strong':
            return (
              <strong key={index} className="font-semibold text-fd-ink">
                <Inline nodes={node.children} onOpenGuide={onOpenGuide} />
              </strong>
            );
          case 'em':
            return (
              <em key={index}>
                <Inline nodes={node.children} onOpenGuide={onOpenGuide} />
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
                  <Inline nodes={node.children} onOpenGuide={onOpenGuide} />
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
                  <Inline nodes={node.children} onOpenGuide={onOpenGuide} />
                </a>
              );
            }
            if (resolved.kind === 'hash') {
              return (
                <a key={index} href={resolved.hash} className="text-fd-blue underline-offset-2 hover:underline">
                  <Inline nodes={node.children} onOpenGuide={onOpenGuide} />
                </a>
              );
            }
            return (
              <span key={index}>
                <Inline nodes={node.children} onOpenGuide={onOpenGuide} />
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
