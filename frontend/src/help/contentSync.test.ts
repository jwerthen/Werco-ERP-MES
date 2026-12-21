import fs from 'fs';
import path from 'path';

const repoRoot = path.resolve(__dirname, '../../..');
const docsDir = path.join(repoRoot, 'docs/onboarding');
const contentDir = path.join(__dirname, 'content');

const FILES = [
  '01-getting-started.md',
  '02-operator-shop-floor.md',
  '03-warehouse.md',
  '04-planner-supervisor-manager.md',
  '05-administrator-it.md',
  'glossary.md',
  'refusal-poster.md',
];

describe('Help Center content stays in agreement with docs/onboarding', () => {
  it.each(FILES)('%s matches the docs copy', file => {
    const docs = fs.readFileSync(path.join(docsDir, file), 'utf8');
    const bundled = fs.readFileSync(path.join(contentDir, file), 'utf8');
    expect(bundled).toBe(docs);
  });

  it('getting-started names the current login tabs and Unlock action', () => {
    const text = fs.readFileSync(path.join(docsDir, '01-getting-started.md'), 'utf8');
    expect(text).toContain('**Employee ID**');
    expect(text).toContain('**Password**');
    expect(text).toContain('**Unlock**');
    expect(text).not.toContain('**Badge ID** and **Email**');
  });
});
