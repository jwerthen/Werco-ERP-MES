/**
 * Crew Station / Kiosk contrast regression.
 *
 * Tailwind v4 prints opacity utilities on CSS-variable colors as the SOLID
 * token, with the tint inside `@supports (color: color-mix(in lab, red, red))`.
 * Android WebViews that miss that test (or that resolve the oklab mix to an
 * opaque color) paint `bg-fd-blue/15` as `#2f81f7` and hide the blue label.
 * The postcss plugin must emit `rgba(var(--fd-*-rgb), alpha)` instead, and
 * the channel variables must stay equal to the hex tokens.
 */
import fs from 'fs';
import path from 'path';
import { spawnSync } from 'child_process';
import postcss from 'postcss';

const { rewriteFoundryOpacity, rgbaToken } = require('./foundryOpacity.js') as {
  rewriteFoundryOpacity: (root: postcss.Root) => postcss.Root;
  rgbaToken: (name: string, percent: string) => string | null;
};

const FRONTEND = path.resolve(__dirname, '../..');

function hexChannels(hex: string): string {
  const n = parseInt(hex, 16);
  return `${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}`;
}

function block(css: string, header: string): string {
  const start = css.indexOf(header);
  if (start < 0) throw new Error(`missing ${header}`);
  const open = css.indexOf('{', start);
  const close = css.indexOf('\n}', open);
  return css.slice(open + 1, close);
}

function rule(selector: string, decls: Array<[string, string]>, supportsValue?: string): postcss.Rule {
  const node = postcss.rule({ selector });
  decls.forEach(([prop, value]) => node.append(postcss.decl({ prop, value })));
  if (supportsValue) {
    const sup = postcss.atRule({
      name: 'supports',
      params: '(color: color-mix(in lab, red, red))',
    });
    const [prop] = decls[decls.length - 1];
    sup.append(postcss.decl({ prop, value: supportsValue }));
    node.append(sup);
  }
  return node;
}

describe('foundry opacity utilities', () => {
  it('rewrites the solid Tailwind fallback to rgba and leaves 100% tokens alone', () => {
    const root = postcss.root();
    root.append(
      rule(
        '.bg-fd-blue\\/15',
        [['background-color', 'var(--fd-blue)']],
        'color-mix(in oklab, var(--fd-blue) 15%, transparent)',
      ),
    );
    root.append(rule('.bg-fd-blue', [['background-color', 'var(--fd-blue)']]));
    root.append(
      rule(
        '.bg-fd-red\\/5',
        [['background-color', 'var(--fd-red)']],
        'color-mix(in oklab, var(--fd-red) 5%, transparent)',
      ),
    );
    root.append(
      rule(
        '.border-fd-amber\\/50',
        [['border-color', 'var(--fd-amber)']],
        'color-mix(in oklab, var(--fd-amber) 50%, transparent)',
      ),
    );
    root.append(
      rule(
        '.shadow-fd-blue\\/20',
        [['--tw-shadow-color', 'var(--fd-blue)']],
        'color-mix(in oklab, color-mix(in oklab, var(--fd-blue) 20%, transparent) var(--tw-shadow-alpha), transparent)',
      ),
    );
    // Fabrication-quote mixes two tokens in srgb. That is not the solid fallback.
    root.append(
      rule(
        '.shadow-fd-blue',
        [['--tw-shadow-color', 'var(--fd-blue)']],
        'color-mix(in oklab, var(--fd-blue) var(--tw-shadow-alpha), transparent)',
      ),
    );
    root.append(
      rule('.fq', [['background', 'color-mix(in srgb, var(--fd-blue) 10%, var(--fd-panel))']]),
    );

    rewriteFoundryOpacity(root);
    const css = root.toString();

    expect(css).toContain('background-color: rgba(var(--fd-blue-rgb), 0.15)');
    expect(css).toContain('background-color: rgba(var(--fd-red-rgb), 0.05)');
    expect(css).toContain('border-color: rgba(var(--fd-amber-rgb), 0.5)');
    expect(css).toContain('--tw-shadow-color: rgba(var(--fd-blue-rgb), 0.2)');
    expect(css).toMatch(/\.shadow-fd-blue \{\s*--tw-shadow-color: var\(--fd-blue\)/);
    expect(css).not.toContain('color-mix(in oklab, var(--fd-');
    expect(css).not.toContain('@supports');
    expect(css).toMatch(/\.bg-fd-blue \{\s*background-color: var\(--fd-blue\)/);
    expect(css).toContain('color-mix(in srgb, var(--fd-blue) 10%, var(--fd-panel))');
    expect(rgbaToken('cyan', '10')).toBe('rgba(var(--fd-cyan-rgb), 0.1)');
    expect(rgbaToken('blue', '101')).toBeNull();
  });

  it('rewrites the production optimizer output, including grouped selectors and bracket alphas', () => {
    const root = postcss.root();
    const grouped = postcss.rule({ selector: '.bg-fd-cyan,.bg-fd-cyan\\/5' });
    grouped.append(postcss.decl({ prop: 'background-color', value: 'var(--fd-cyan)' }));
    root.append(grouped);
    const supports = postcss.atRule({
      name: 'supports',
      params: '(color: color-mix(in lab, red, red))',
    });
    const tinted = postcss.rule({ selector: '.bg-fd-cyan\\/5' });
    tinted.append(
      postcss.decl({
        prop: 'background-color',
        value: 'color-mix(in oklab, var(--fd-cyan) 5%, transparent)',
      }),
    );
    supports.append(tinted);
    root.append(supports);

    const bracket = postcss.rule({ selector: '.bg-fd-blue\\/\\[0\\.06\\]' });
    bracket.append(postcss.decl({ prop: 'background-color', value: 'var(--fd-blue)' }));
    root.append(bracket);
    const bracketSupports = postcss.atRule({
      name: 'supports',
      params: '(color:color-mix(in lab,red,red))',
    });
    const bracketInner = postcss.rule({ selector: '.bg-fd-blue\\/\\[0\\.06\\]' });
    bracketInner.append(
      postcss.decl({
        prop: 'background-color',
        value: 'color-mix(in oklab, var(--fd-blue) calc(0.06 * 100%), transparent)',
      }),
    );
    bracketSupports.append(bracketInner);
    root.append(bracketSupports);

    rewriteFoundryOpacity(root);
    const css = root.toString();

    expect(css).toContain('.bg-fd-cyan {\n    background-color: var(--fd-cyan)');
    expect(css).toContain('background-color: rgba(var(--fd-cyan-rgb), 0.05)');
    expect(css).toContain('background-color: rgba(var(--fd-blue-rgb), 0.06)');
    expect(css).not.toMatch(/\\\/5 \{[^}]*var\(--fd-cyan\)/);
    expect(css).not.toContain('color-mix(in oklab');
  });

  it('keeps --fd-*-rgb channels identical to the hex tokens, including kiosk overrides', () => {
    const css = fs.readFileSync(path.join(FRONTEND, 'src/index.css'), 'utf8');
    for (const header of ['\n:root {', '\n.fd-scope-kiosk {']) {
      const body = block(css, header);
      let count = 0;
      body.split('\n').forEach((line) => {
        const match = line.match(/--fd-([a-z0-9-]+):\s*#([0-9a-fA-F]{6})\s*;/);
        if (!match) return;
        count += 1;
        expect(body).toContain(`--fd-${match[1]}-rgb: ${hexChannels(match[2])};`);
      });
      expect(count).toBeGreaterThan(5);
    }
    const kiosk = block(css, '\n.fd-scope-kiosk {');
    expect(kiosk).not.toContain('--fd-blue:');
    expect(kiosk).not.toContain('--fd-red-rgb:');
  });

  it('is wired into PostCSS after Tailwind', () => {
    const config = fs.readFileSync(path.join(FRONTEND, 'postcss.config.js'), 'utf8');
    const tailwindAt = config.indexOf('@tailwindcss/postcss');
    const foundryAt = config.indexOf('./src/styles/foundryOpacity.js');
    expect(tailwindAt).toBeGreaterThan(-1);
    expect(foundryAt).toBeGreaterThan(tailwindAt);
  });

  it('rewrites the real Tailwind fd opacity utilities and does not emit a solid fallback', () => {
    // Tailwind's compiler needs structuredClone, which this Jest jsdom does not
    // provide. Run the compile in plain Node.
    const result = spawnSync(process.execPath, ['scripts/checkFoundryOpacity.cjs'], {
      cwd: FRONTEND,
      encoding: 'utf8',
      timeout: 30000,
    });
    expect(result.stderr).toBe('');
    expect(result.stdout).toContain('foundry opacity utilities rewritten');
    expect(result.status).toBe(0);
  }, 60000);
});

function srgbChannel(c: number): number {
  const s = c / 255;
  return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

function luminance(r: number, g: number, b: number): number {
  return 0.2126 * srgbChannel(r) + 0.7152 * srgbChannel(g) + 0.0722 * srgbChannel(b);
}

function contrast(fg: [number, number, number], bg: [number, number, number]): number {
  const l1 = luminance(...fg);
  const l2 = luminance(...bg);
  const [hi, lo] = l1 >= l2 ? [l1, l2] : [l2, l1];
  return (hi + 0.05) / (lo + 0.05);
}

function over(panel: [number, number, number], ink: [number, number, number], alpha: number): [number, number, number] {
  return [
    (1 - alpha) * panel[0] + alpha * ink[0],
    (1 - alpha) * panel[1] + alpha * ink[1],
    (1 - alpha) * panel[2] + alpha * ink[2],
  ];
}

describe('kiosk tint contrast', () => {
  const panel: [number, number, number] = [12, 16, 23];
  const sunken: [number, number, number] = [7, 9, 16];
  const body: [number, number, number] = [154, 167, 184];
  const ink: [number, number, number] = [230, 237, 243];

  it('keeps same-hue button labels at least 4.5:1 on the 15% tint over the kiosk panel', () => {
    const buttons: Array<[string, [number, number, number]]> = [
      ['blue', [47, 129, 247]],
      ['green', [63, 185, 80]],
      ['amber', [210, 153, 34]],
      ['cyan', [57, 197, 207]],
    ];
    buttons.forEach(([name, rgb]) => {
      const tinted = contrast(rgb, over(panel, rgb, 0.15));
      const collapsed = contrast(rgb, rgb);
      // Large bold kiosk targets. The tint stays readable; the solid collapse
      // (same hue on the same hue) is the Android failure and is ~1:1.
      expect({ name, tinted }).toEqual({ name, tinted: expect.any(Number) });
      expect(tinted).toBeGreaterThanOrEqual(4);
      expect(collapsed).toBeLessThan(1.05);
    });
  });

  it('keeps nest metadata readable on the dark sunken bar', () => {
    expect(contrast(body, sunken)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(ink, sunken)).toBeGreaterThanOrEqual(4.5);
  });
});
