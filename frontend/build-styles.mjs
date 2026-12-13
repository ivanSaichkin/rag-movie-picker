// The Go router serves a fixed set of filenames. Bundle local assets for that route.
import { readFileSync, writeFileSync } from 'node:fs';

const file = path => new URL(path, import.meta.url);
const types = { webp: 'image/webp', svg: 'image/svg+xml', woff2: 'font/woff2' };
const css = readFileSync(file('styles.src.css'), 'utf8').replaceAll('\r\n', '\n');
const bundled = css.replace(/url\("\.\/assets\/([\w-]+\.(webp|svg|woff2))"\)/g,
  (_, name, ext) => {
    const data = readFileSync(file('assets/' + name)).toString('base64');
    return 'url("data:' + types[ext] + ';base64,' + data + '")';
  });
if (bundled.includes('./assets/')) throw new Error('Unsupported asset URL');
writeFileSync(file('styles.css'), bundled.replace('@charset "UTF-8";',
  '@charset "UTF-8";\n/* Generated from styles.src.css with node build-styles.mjs */'));
