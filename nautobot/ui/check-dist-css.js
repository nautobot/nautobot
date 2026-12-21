/**
 * Fail the build when the errors in the built CSS do not match `KNOWN_ERRORS`.
 *
 * Browsers skip an invalid declaration without a warning, so a minifier bug can remove styles without anyone noticing.
 */
import fs from 'node:fs';
import path from 'node:path';
import { validate } from 'csstree-validator';

const DIST_CSS_DIR = path.resolve(import.meta.dirname, '..', 'project-static', 'dist', 'css');

// Add an entry only when the error comes from a dependency and has no visible effect. If the error comes from `src`, fix it.
const KNOWN_ERRORS = [
  {
    file: 'nautobot.css',
    error: 'width: 7ch\uFFFD',
    count: 4,
    reason: 'flatpickr has an old IE hack, `7ch\\0`. Browsers use the `width: 6ch` on the line before it.',
  },
  {
    file: 'nautobot.css',
    error: 'text-align: -webkit-match-parent',
    count: 1,
    reason: 'Bootstrap sets this value, and Chrome and Safari support it.',
  },
  {
    file: 'nautobot.css',
    error: '-moz-user-select: auto',
    count: 1,
    reason: 'Bootstrap sets this value, and it is valid in Firefox.',
  },
  ...['npm/graphiql.css', 'npm/monaco-editor.css'].flatMap((file) => [
    {
      file,
      error: 'animation-duration: 0',
      count: 1,
      reason: 'Monaco editor writes `0` without a unit. Browsers ignore it and use the default, which is also zero.',
    },
    {
      file,
      error: 'Unknown property `-webkit-app-region` at "-webkit-app-region:no-drag"',
      count: 1,
      reason: 'Monaco editor sets this Chromium property, which only affects desktop apps.',
    },
  ]),
  {
    file: 'npm/monaco-editor.css',
    error: 'Identifier is expected at ".mtk1{color:var(--vscode-editorGhostText-foreground)"',
    count: 1,
    reason: 'Monaco editor uses nested CSS that csstree-validator cannot parse.',
  },
];

/** Return a string that identifies an error. The string leaves out the line and column, because they change when the CSS changes. */
const describeError = (error, css) => {
  if (error.name === 'SyntaxMatchError' && error.property) {
    return `${error.property}: ${error.css}`;
  }
  const [source] = css.slice(error.offset, error.offset + 100).split(/[;}]/);
  return `${error.message} at "${source}"`;
};

const files = fs
  .globSync('**/*.css', { cwd: DIST_CSS_DIR })
  .map((file) => file.split(path.sep).join('/'))
  .sort();

if (files.length === 0) {
  throw new Error(`No CSS files found in ${DIST_CSS_DIR}.`);
}

const makeKey = (file, error) => `${file}: ${error}`;
const expectedCounts = new Map(KNOWN_ERRORS.map(({ file, error, count }) => [makeKey(file, error), count]));
const actualCounts = new Map();

for (const file of files) {
  const css = fs.readFileSync(path.join(DIST_CSS_DIR, file), 'utf8');
  for (const error of validate(css, file)) {
    const key = makeKey(file, describeError(error, css));
    actualCounts.set(key, (actualCounts.get(key) ?? 0) + 1);
  }
}

const problems = [];
for (const key of new Set([...expectedCounts.keys(), ...actualCounts.keys()])) {
  const expected = expectedCounts.get(key) ?? 0;
  const actual = actualCounts.get(key) ?? 0;
  if (actual !== expected) {
    // Cut the key to 160 characters in the message, because an inline SVG in a CSS value can make it very long.
    const text = key.length > 160 ? `${key.slice(0, 160)}...` : key;
    problems.push(`found ${actual}, expected ${expected}: ${text}`);
  }
}

if (problems.length > 0) {
  console.error('The errors in the built CSS do not match KNOWN_ERRORS in check-dist-css.js:');
  problems.forEach((problem) => console.error(`  ${problem}`));
  process.exitCode = 1;
} else {
  console.log(`Checked ${files.length} built CSS files.`);
}
