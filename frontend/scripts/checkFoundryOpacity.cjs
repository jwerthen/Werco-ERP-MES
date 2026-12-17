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

postcss([tailwind(), foundry()])
  .process(input, { from: path.join(__dirname, '..', 'foundry-opacity-probe.css') })
  .then((result) => {
    const css = result.css;
    const problems = [];
    const required = [
      [/\.bg-fd-blue\\\/15\s*\{[^}]*rgba\(var\(--fd-blue-rgb\), 0\.15\)/, 'bg-fd-blue/15'],
      [/\.bg-fd-red\\\/5\s*\{[^}]*rgba\(var\(--fd-red-rgb\), 0\.05\)/, 'bg-fd-red/5'],
      [/\.bg-fd-amber\\\/15\s*\{[^}]*rgba\(var\(--fd-amber-rgb\), 0\.15\)/, 'bg-fd-amber/15'],
      [/\.bg-fd-green\\\/15\s*\{[^}]*rgba\(var\(--fd-green-rgb\), 0\.15\)/, 'bg-fd-green/15'],
      [/\.bg-fd-cyan\\\/10\s*\{[^}]*rgba\(var\(--fd-cyan-rgb\), 0\.1\)/, 'bg-fd-cyan/10'],
      [/\.bg-fd-blue\s*\{[^}]*background-color:\s*var\(--fd-blue\)/, 'bg-fd-blue'],
      [/\.bg-fd-sunken\s*\{[^}]*background-color:\s*var\(--fd-sunken\)/, 'bg-fd-sunken'],
    ];
    required.forEach(([re, label]) => {
      if (!re.test(css)) problems.push(`missing ${label}`);
    });
    if (/color-mix\(\s*in\s+oklab\s*,\s*var\(--fd-/.test(css)) {
      problems.push('oklab color-mix of an fd token remains');
    }
    if (/\.bg-fd-(?:blue|red|amber|green|cyan)\\\/\d+\s*\{[^}]*background-color:\s*var\(--fd-/.test(css)) {
      problems.push('solid background fallback remains on an fd opacity utility');
    }
    if (problems.length) {
      console.error(problems.join('\n'));
      process.exit(1);
    }
    console.log('foundry opacity utilities rewritten');
  })
  .catch((err) => {
    console.error(err);
    process.exit(1);
  });
