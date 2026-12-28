/**
 * Build-time asset pipeline. Runs in the Docker *build* stage only.
 *
 * For every .js and .css file under assets/ and frontend/static/ it writes, into an output tree:
 *   1. a minified copy (esbuild) with an external source map beside it;
 *   2. precompressed .gz and .br siblings of that copy.
 *
 * It never writes into assets/ or frontend/static/. A developer can run it safely: the sources are
 * read-only to this script, and the output goes to build/ (git-ignored). The Dockerfile copies the
 * output over the sources *inside the image*, so the files the server reads are the minified ones.
 *
 * Why that matters for URLs: app/core/assets.py hashes the bytes of the file it serves, so once the
 * image holds minified bytes, ?v=<hash> is the hash of the minified output with no change to
 * app/core/assets.py, app/main.py, the module map, or any relative path. A checkout with no Node
 * serves the unminified sources exactly as before -- which is what local development does.
 *
 * Usage:
 *   node scripts/build_assets.mjs                 # write build/ from assets/ and frontend/static/
 *   node scripts/build_assets.mjs --check         # report only, write nothing
 *   node scripts/build_assets.mjs --out dist      # a different output tree
 */
import { mkdir, readdir, readFile, stat, writeFile } from 'node:fs/promises';
import path from 'node:path';
import zlib from 'node:zlib';
import { promisify } from 'node:util';
import * as esbuild from 'esbuild';

const gzip = promisify(zlib.gzip);
const brotli = promisify(zlib.brotliCompress);

const argv = process.argv.slice(2);
const check = argv.includes('--check');
const outIndex = argv.indexOf('--out');
const outRoot = outIndex === -1 ? 'build' : argv[outIndex + 1];
const ROOTS = ['assets', path.join('frontend', 'static')];

// The service worker is served from its own route with its own cache policy, and it is read by
// people debugging a field device: leave it as written.
const SKIP = new Set(['sw.js']);
const MINIFIABLE = new Set(['.js', '.css']);
// Precompressing something smaller than this loses to its own response headers.
const MIN_COMPRESS_BYTES = 1024;

async function* walk(dir) {
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) yield* walk(full);
    else if (entry.isFile()) yield full;
  }
}

async function main() {
  const summary = { outputTree: outRoot, files: 0, copied: 0, skipped: 0,
                    rawBytes: 0, minBytes: 0, gzipBytes: 0, brotliBytes: 0 };
  for (const root of ROOTS) {
    try { await stat(root); } catch { continue; }
    for await (const file of walk(root)) {
      const ext = path.extname(file);
      const target = path.join(outRoot, file);
      const minifiable = MINIFIABLE.has(ext)
        && !SKIP.has(path.basename(file))
        && !/\.min\.(js|css)$/.test(file);

      if (!minifiable) { summary.skipped += 1; continue; }

      const source = await readFile(file, 'utf8');
      const result = await esbuild.transform(source, {
        loader: ext === '.css' ? 'css' : 'js',
        minify: true,
        target: ['es2019', 'chrome90', 'safari14', 'firefox90'],
        legalComments: 'none',
        sourcemap: 'external',
        sourcefile: path.basename(file),
      });
      const mapName = path.basename(file) + '.map';
      const code = result.code.trimEnd() +
        (ext === '.css' ? `\n/*# sourceMappingURL=${mapName} */\n` : `\n//# sourceMappingURL=${mapName}\n`);
      const bytes = Buffer.from(code, 'utf8');

      summary.files += 1;
      summary.rawBytes += Buffer.byteLength(source, 'utf8');
      summary.minBytes += bytes.length;

      let compressed = null;
      if (bytes.length >= MIN_COMPRESS_BYTES) {
        compressed = await Promise.all([
          gzip(bytes, { level: 9 }),
          brotli(bytes, { params: { [zlib.constants.BROTLI_PARAM_QUALITY]: 11,
                                    [zlib.constants.BROTLI_PARAM_SIZE_HINT]: bytes.length } }),
        ]);
        summary.gzipBytes += compressed[0].length;
        summary.brotliBytes += compressed[1].length;
      }

      if (check) continue;
      await mkdir(path.dirname(target), { recursive: true });
      await writeFile(target, bytes);
      await writeFile(target + '.map', result.map);
      if (compressed) {
        await writeFile(target + '.gz', compressed[0]);
        await writeFile(target + '.br', compressed[1]);
      }
      summary.copied += 1;
    }
  }
  const pct = (a, b) => (b ? (100 * (b - a) / b).toFixed(1) + '%' : 'n/a');
  console.log(JSON.stringify({
    mode: check ? 'check' : 'write',
    ...summary,
    minified_saving: pct(summary.minBytes, summary.rawBytes),
    brotli_vs_gzip: pct(summary.brotliBytes, summary.gzipBytes),
  }, null, 2));
}

await main();
