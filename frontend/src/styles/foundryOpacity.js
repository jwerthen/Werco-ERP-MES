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
 * The production optimizer then hoists that @supports out of the utility, so
 * the solid declaration and the mix live in sibling rules:
 *
 *   .bg-fd-blue\/15 { background-color: var(--fd-blue) }
 *   @supports (color: color-mix(in lab, red, red)) {
 *     .bg-fd-blue\/15 { background-color: color-mix(...) }
 *   }
 *
 * A 100% utility is often grouped onto the same solid rule
 * (`.bg-fd-cyan, .bg-fd-cyan\/5`). The opacity selector has to be split out
 * before the solid declaration is replaced, or the 100% utility would tint too.
 *
 * The replacement is `rgba(var(--fd-blue-rgb), 0.15)`. Comma-separated rgba()
 * plus a custom property has worked since Chrome 49 / Android WebView 49.
 * A missing channel variable invalidates the declaration (transparent), which
 * does not hide the label the way a solid fill does.
 *
 * 100% utilities (`bg-fd-blue { background-color: var(--fd-blue); }`) have no
 * @supports partner and are left alone.
 */

const LAB_SUPPORTS = /color-mix\(\s*in\s+lab\s*,\s*red\s*,\s*red\s*\)/;

const SIMPLE_MIX =
  /^color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s*([0-9.]+)%\s*,\s*transparent\s*\)$/;

// shadow/ring utilities compose a second mix with --tw-shadow-alpha (default 1).
const ALPHA_MIX =
  /^color-mix\(\s*in\s+oklab\s*,\s*color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s*([0-9.]+)%\s*,\s*transparent\s*\)\s+var\(--tw-[a-z-]+\)\s*,\s*transparent\s*\)$/;

// Bracket alphas (`bg-fd-blue/[0.06]`) before the production optimizer.
const CALC_MIX =
  /^color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s*calc\(\s*([0-9.]+)\s*\*\s*100%\s*\)\s*,\s*transparent\s*\)$/;

const CALC_ALPHA_MIX =
  /^color-mix\(\s*in\s+oklab\s*,\s*color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s*calc\(\s*([0-9.]+)\s*\*\s*100%\s*\)\s*,\s*transparent\s*\)\s+var\(--tw-[a-z-]+\)\s*,\s*transparent\s*\)$/;

// `shadow-fd-blue` (no slash): the mix only threads --tw-shadow-alpha, which
// Tailwind sets to 100% on that utility. Keeping it would still be color-mix().
const ALPHA_VAR_ONLY =
  /^color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s*var\(--tw-[a-z-]+\)\s*,\s*transparent\s*\)$/;

const INNER_MIX =
  /color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s*([0-9.]+)%\s*,\s*transparent\s*\)/g;

const INNER_CALC =
  /color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-([a-z0-9-]+)\)\s*calc\(\s*([0-9.]+)\s*\*\s*100%\s*\)\s*,\s*transparent\s*\)/g;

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
  const percent = value.match(SIMPLE_MIX) || value.match(ALPHA_MIX);
  if (percent) return rgbaToken(percent[1], percent[2]);
  const calc = value.match(CALC_MIX) || value.match(CALC_ALPHA_MIX);
  if (!calc) return null;
  return rgbaToken(calc[1], String(Number(calc[2]) * 100));
}

function replacementFor(value) {
  const alphaOnly = value.match(ALPHA_VAR_ONLY);
  if (alphaOnly) return `var(--fd-${alphaOnly[1]})`;
  return mixToRgba(value);
}

function tokenName(value) {
  const match = value.match(/var\(--fd-([a-z0-9-]+)\)/);
  return match ? match[1] : null;
}

function selectorsOf(selector) {
  const parts = [];
  let current = '';
  let depth = 0;
  for (const ch of selector) {
    if (ch === '(') depth += 1;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    if (ch === ',' && depth === 0) {
      if (current.trim()) parts.push(current.trim());
      current = '';
    } else {
      current += ch;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

function paintSolid(rule, prop, solid, next) {
  rule.walkDecls(prop, (decl) => {
    if (decl.value.trim() === solid) decl.value = next;
  });
}

// A grouped fallback (`.bg-fd-cyan, .bg-fd-cyan\/5`) shares one solid
// declaration. Replace it only on the opacity selector.
function rewriteFallbackRule(rule, selector, prop, solid, next) {
  const target = selector.trim();
  const parts = selectorsOf(rule.selector);
  if (!parts.includes(target)) return;
  if (parts.length === 1) {
    paintSolid(rule, prop, solid, next);
    return;
  }
  rule.selector = parts.filter((part) => part !== target).join(',');
  const clone = rule.clone({ selector: target });
  clone.walkAtRules((at) => at.remove());
  paintSolid(clone, prop, solid, next);
  rule.after(clone);
}

function fallbackRule(supportsNode, selector) {
  const target = selector.trim();
  let prev = supportsNode.prev();
  while (prev) {
    if (prev.type === 'rule' && selectorsOf(prev.selector).includes(target)) return prev;
    prev = prev.prev();
  }
  return null;
}

// One walk covers three shapes Tailwind emits:
// a solid declaration beside @supports inside a rule, the same pair nested
// under a hover/@media rule, and the production optimizer's hoisted @supports
// whose solid fallback is the previous rule (sometimes grouped with the 100%
// utility).
function rewriteSupportsAtRule(sup) {
  let rewrote = false;
  sup.walkDecls((decl) => {
    const next = replacementFor(decl.value);
    if (!next) return;
    const name = tokenName(decl.value);
    const solid = name ? `var(--fd-${name})` : null;
    decl.value = next;
    rewrote = true;
    let kept = false;
    if (solid && sup.parent && sup.parent.nodes) {
      const siblings = sup.parent.nodes.filter(
        (node) => node.type === 'decl' && node.prop === decl.prop && node.value.trim() === solid,
      );
      if (siblings.length) {
        siblings.forEach((node) => {
          node.value = next;
        });
        kept = true;
      }
    }
    if (solid && decl.parent && decl.parent.type === 'rule' && sup.parent && sup.parent.type !== 'rule') {
      const fallback = fallbackRule(sup, decl.parent.selector);
      if (fallback) {
        rewriteFallbackRule(fallback, decl.parent.selector, decl.prop, solid, next);
        kept = true;
      } else if (sup.parent) {
        sup.parent.insertBefore(sup, decl.parent.clone());
        kept = true;
      }
    }
    if (!kept && sup.parent) {
      sup.parent.insertBefore(sup, { prop: decl.prop, value: next, important: decl.important });
    }
  });
  if (rewrote) sup.remove();
}

function rewriteFoundryOpacity(root) {
  const supportsNodes = [];
  root.walkAtRules('supports', (sup) => {
    if (LAB_SUPPORTS.test(sup.params || '')) supportsNodes.push(sup);
  });
  supportsNodes.forEach(rewriteSupportsAtRule);

  // Anything Tailwind left as a bare oklab mix of an fd token (no solid sibling).
  root.walkDecls((decl) => {
    if (!decl.value || decl.value.indexOf('color-mix(') === -1 || decl.value.indexOf('--fd-') === -1) return;
    decl.value = decl.value
      .replace(INNER_MIX, (full, name, percent) => rgbaToken(name, percent) || full)
      .replace(INNER_CALC, (full, name, fraction) => rgbaToken(name, String(Number(fraction) * 100)) || full);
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
