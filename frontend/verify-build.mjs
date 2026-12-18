import assert from 'node:assert/strict';
import { readFile, readdir, stat } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('.', import.meta.url));
const dist = resolve(root, 'dist');
async function compare(source, output) {
  if ((await stat(source)).isDirectory()) {
    const names = await readdir(source);
    for (const name of names) await compare(resolve(source, name), resolve(output, name));
  } else {
    assert.deepEqual(await readFile(source), await readFile(output), `Build changed ${source}`);
  }
}
for (const file of ['index.html', 'privacy.html', 'terms.html', 'compress-video-to-size.html']) {
  await compare(resolve(root, file), resolve(dist, file));
}
for (const file of ['style.css', 'cinema.css', 'fonts', 'media', 'vendor']) await compare(resolve(root, file), resolve(dist, 'assets', file));
assert.ok((await stat(resolve(dist, 'assets/script.js'))).size > 0);
assert.ok((await stat(resolve(dist, 'assets/js/intro-entry.js'))).size > 0);
assert.ok((await readdir(resolve(dist, 'assets'))).some(name => /^browser-video-worker-.*\.js$/.test(name)));
if (process.env.MEDIATRANSCODE_PREVIEW === '1' || process.env.VERCEL_ENV === 'preview') {
  const config = await readFile(resolve(dist, 'assets/config.js'), 'utf8');
  assert.ok(config.includes('MEDIATRANSCODE_ANALYTICS_ALLOWED = false'));
  assert.ok(config.includes('MEDIATRANSCODE_PREVIEW = true'));
  assert.ok(!config.includes('mediatranscode2-api.onrender.com'));
}
console.log('HTML, CSS, cinematic media, fonts and vendor assets are byte-identical to the source.');
