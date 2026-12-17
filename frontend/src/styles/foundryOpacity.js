/**
 * Rewrite Tailwind v4 opacity utilities on Foundry tokens.
 *
 * Tailwind emits, for `bg-fd-blue/15`:
 *
 *   background-color: var(--fd-blue);
 *   @supports (color: color-mix(in lab, red, red)) {
 *     background-color: color-mix(in oklab, var(--fd-blue) 15%, transparent);
 *   }
 *
 * Browsers that fail the @supports test — and browsers that accept the test
 * but then drop or fully-opaque the oklab mix — keep the first declaration.
 * That is 100% `--fd-blue`. A label painted with the same token disappears,
 * and a 5% red nest wash becomes a solid bright red bar.
 *
 * The replacement is `rgba(var(--fd-blue-rgb), 0.15)`. Comma-separated rgba()
 * plus a custom property has worked since Chrome 49 / Android WebView 49.
 * A missing channel variable invalidates the declaration (transparent), which
 * does not hide the label the way a solid fill does.
 *
 * 100% utilities (`bg-fd-blue { background-color: var(--fd-blue); }`) have no
 * @supports child and are left alone.
 */

const LAB_SUPPORTS = /color-mix\(\s*in\s+lab\s*,\s*red\s*,\s*red\s*\)/;

const SIMPLE_MIX =
  /^color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s+([0-9.]+)%\s*,\s*transparent\s*\)$/;

// shadow/ring utilities compose a second mix with --tw-shadow-alpha (default 1).
const ALPHA_MIX =
  /^color-mix\(\s*in\s+oklab\s*,\s*color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s+([0-9.]+)%\s*,\s*transparent\s*\)\s+var\(--tw-[a-z-]+\)\s*,\s*transparent\s*\)$/;

// `shadow-fd-blue` (no slash): the mix only threads --tw-shadow-alpha, which
// Tailwind sets to 100% on that utility. Keeping it would still be color-mix().
const ALPHA_VAR_ONLY =
  /^color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s+var\(--tw-[a-z-]+\)\s*,\s*transparent\s*\)$/;

const INNER_MIX =
  /color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s+([0-9.]+)%\s*,\s*transparent\s*\)/g;

function formatAlpha(percent) {
  const n = Number(percent);
  if (!Number.isFinite(n) || n < 0 || n > 100) return null;
  return String(Math.round((n / 100) * 10000) / 10000);
}

function rgbaToken(name, percent) {
  const alpha = formatAlpha(percent);
  if (alpha == null) return null;
  return `rgba(var(--fd-${name}-rgb), ${alpha})`;
}

function mixToRgba(value) {
  const match = value.match(SIMPLE_MIX) || value.match(ALPHA_MIX);
  if (!match) return null;
  return rgbaToken(match[1], match[2]);
}

function rewriteFoundryOpacity(root) {
  root.walkRules((rule) => {
    const supportsNodes = (rule.nodes || []).filter(
      (node) => node.type === 'atrule' && node.name === 'supports' && LAB_SUPPORTS.test(node.params || ''),
    );
    supportsNodes.forEach((sup) => {
      let rewrote = false;
      sup.walkDecls((decl) => {
        const alphaOnly = decl.value.match(ALPHA_VAR_ONLY);
        const next = alphaOnly ? `var(--fd-${alphaOnly[1]})` : mixToRgba(decl.value);
        if (!next) return;
        const token = decl.value.match(/var\(--fd-([a-z0-9-]+)\)/);
        const solid = token ? `var(--fd-${token[1]})` : null;
        const fallbacks = solid
          ? (rule.nodes || []).filter(
              (node) => node.type === 'decl' && node.prop === decl.prop && node.value.trim() === solid,
            )
          : [];
        if (fallbacks.length) {
          fallbacks.forEach((node) => {
            node.value = next;
          });
        } else {
          rule.insertBefore(sup, { prop: decl.prop, value: next, important: decl.important });
        }
        rewrote = true;
      });
      if (rewrote) sup.remove();
    });
  });

  // Anything Tailwind left as a bare oklab mix of an fd token (no solid sibling).
  root.walkDecls((decl) => {
    if (!decl.value || decl.value.indexOf('color-mix(') === -1 || decl.value.indexOf('--fd-') === -1) return;
    decl.value = decl.value.replace(INNER_MIX, (full, name, percent) => rgbaToken(name, percent) || full);
  });

  return root;
}

function plugin() {
  return {
    postcssPlugin: 'foundry-opacity',
    OnceExit(root) {
      rewriteFoundryOpacity(root);
    },
  };
}

plugin.postcss = true;

module.exports = plugin;
module.exports.rewriteFoundryOpacity = rewriteFoundryOpacity;
module.exports.rgbaToken = rgbaToken;
