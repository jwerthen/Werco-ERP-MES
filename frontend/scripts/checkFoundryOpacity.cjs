/**
 * Compile the real Tailwind stylesheet and refuse the solid-token fallback
 * that older Android WebViews paint as an opaque Foundry fill.
 *
 * Run from frontend/: node scripts/checkFoundryOpacity.cjs
 */
const path = require('path');
const postcss = require('postcss');
const tailwind = require('@tailwindcss/postcss');
const foundry = require('../src/styles/foundryOpacity.js');

const input = '@import "tailwindcss";\n@config "./tailwind.config.js";\n';
const from = path.join(__dirname, '..', 'foundry-opacity-probe.css');

function assertRewritten(css, label) {
  const problems = [];
  const required = [
    [/\.bg-fd-blue\\\/15\s*\{[^}]*rgba\(var\(--fd-blue-rgb\),\s*0\.15\)/, 'bg-fd-blue/15'],
    [/\.bg-fd-red\\\/5\s*\{[^}]*rgba\(var\(--fd-red-rgb\),\s*0\.05\)/, 'bg-fd-red/5'],
    [/\.bg-fd-amber\\\/15\s*\{[^}]*rgba\(var\(--fd-amber-rgb\),\s*0\.15\)/, 'bg-fd-amber/15'],
    [/\.bg-fd-green\\\/15\s*\{[^}]*rgba\(var\(--fd-green-rgb\),\s*0\.15\)/, 'bg-fd-green/15'],
    [/\.bg-fd-cyan\\\/10\s*\{[^}]*rgba\(var\(--fd-cyan-rgb\),\s*0\.1\)/, 'bg-fd-cyan/10'],
    [/\.bg-fd-blue\\\/\\\[0\\\.06\\\]\s*\{[^}]*rgba\(var\(--fd-blue-rgb\),\s*0\.06\)/, 'bg-fd-blue/[0.06]'],
    [/\.bg-fd-blue\s*\{[^}]*background-color:\s*var\(--fd-blue\)/, 'bg-fd-blue'],
    [/\.bg-fd-sunken\s*\{[^}]*background-color:\s*var\(--fd-sunken\)/, 'bg-fd-sunken'],
  ];
  required.forEach(([re, name]) => {
    if (!re.test(css)) problems.push(`${label}: missing ${name}`);
  });
  if (/color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-/.test(css)) {
    problems.push(`${label}: oklab color-mix of an fd token remains`);
  }
  if (/\\\/(?:\d+|\\\[[0-9.]+\\\])\s*\{[^}]*:\s*var\(--fd-/.test(css)) {
    problems.push(`${label}: solid token fallback remains on an fd opacity utility`);
  }
  return problems;
}

function compile(nodeEnv) {
  process.env.NODE_ENV = nodeEnv;
  return postcss([tailwind(), foundry()]).process(input, { from });
}

async function main() {
  const development = await compile('development');
  const production = await compile('production');
  const problems = [
    ...assertRewritten(development.css, 'development'),
    ...assertRewritten(production.css, 'production'),
  ];
  if (problems.length) {
    console.error(problems.join('\n'));
    process.exit(1);
  }
  // Lightning's production minify leaves `{background-color:var(--fd-blue)}` on the
  // 100% utility. The unoptimized sheet is indented. This is what proves the
  // hoisted-@supports path actually ran.
  if (!production.css.includes('{background-color:var(--fd-blue)}')) {
    console.error('production: expected Tailwind to minify; the optimizer did not run');
    process.exit(1);
  }
  if (development.css.includes('{background-color:var(--fd-blue)}')) {
    console.error('development: unexpectedly minified, so the production path was not isolated');
    process.exit(1);
  }
  console.log('foundry opacity utilities rewritten');
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
