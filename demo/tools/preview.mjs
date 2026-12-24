// node preview.mjs <work dir> <out.webp>
// Silent moving picture for the GitHub page, which does not play mp4 files. Reads the frames through serve.py.
import { launch } from './cdp.mjs'; import { readdirSync, writeFileSync } from 'node:fs';
const [,, dir, out] = process.argv, FPS = 30, WORKERS = 4;
const W = 540, H = 960, STEP = 2, QUALITY = 0.3; // every 2nd frame: 15 pictures a second
const total = readdirSync(`${dir}/frames`).filter((f) => f.endsWith('.jpg')).length;

// Runs in the browser: shrink each frame and keep only the rectangle that changed since the last picture.
async function encode(from, to, STEP, FPS, W, H, quality) {
  const canvas = new OffscreenCanvas(W, H), c = canvas.getContext('2d', { alpha: false, willReadFrequently: true }), list = [];
  let shown;
  for (let i = from; i < to; i += STEP) {
    const answer = await fetch(`/frames/${String(i).padStart(5, '0')}.jpg`);
    if (!answer.ok) throw new Error('frame ' + i + ' is missing');
    const image = await createImageBitmap(await answer.blob(), { resizeWidth: W, resizeHeight: H, resizeQuality: 'high' });
    c.drawImage(image, 0, 0); image.close();
    const now = new Uint32Array(c.getImageData(0, 0, W, H).data.buffer), ms = Math.round((i + STEP) * 1000 / FPS) - Math.round(i * 1000 / FPS);
    let x0 = W, y0 = H, x1 = -1, y1 = -1;
    if (!shown) { shown = now.slice(); x0 = y0 = 0; x1 = W - 1; y1 = H - 1; }
    else for (let y = 0, k = 0; y < H; y++) for (let x = 0; x < W; x++, k++) {
      const a = now[k], b = shown[k];
      if (a === b || Math.max(Math.abs((a & 255) - (b & 255)), Math.abs((a >> 8 & 255) - (b >> 8 & 255)), Math.abs((a >> 16 & 255) - (b >> 16 & 255))) < 4) continue;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; y1 = y;
    }
    if (x1 < 0) { list.at(-1).ms += ms; continue; }
    x0 &= ~1; y0 &= ~1; // the format only stores even positions
    const w = x1 - x0 + 1, h = y1 - y0 + 1, part = new OffscreenCanvas(w, h);
    for (let y = y0; y <= y1; y++) shown.set(now.subarray(y * W + x0, y * W + x1 + 1), y * W + x0);
    part.getContext('2d', { alpha: false }).drawImage(canvas, x0, y0, w, h, 0, 0, w, h);
    const bytes = new Uint8Array(await (await part.convertToBlob({ type: 'image/webp', quality })).arrayBuffer());
    let text = ''; for (let k = 0; k < bytes.length; k += 32768) text += String.fromCharCode(...bytes.subarray(k, k + 32768));
    list.push({ x: x0, y: y0, w, h, ms, data: btoa(text) });
  }
  return list;
}

const u24 = (n) => Buffer.from([n & 255, n >> 8 & 255, n >> 16 & 255]);
const chunk = (name, ...parts) => { const body = Buffer.concat(parts), head = Buffer.alloc(8); head.write(name, 'latin1'); head.writeUInt32LE(body.length, 4); return Buffer.concat([head, body, Buffer.alloc(body.length % 2)]); };
function picture(file) { // the image data inside a single-picture webp file
  for (let at = 12; at < file.length;) { const end = at + 8 + file.readUInt32LE(at + 4); if (/^VP8[ L]$/.test(file.toString('latin1', at, at + 4))) return file.subarray(at, end + end % 2); at = end + end % 2; }
  throw new Error('no picture data');
}

const b = await launch(dir);
try {
  const size = Math.ceil(total / WORKERS / STEP) * STEP;
  const lists = await Promise.all(Array.from({ length: WORKERS }, async (_, n) => {
    const p = await b.page(200, 200); await p.goto('http://127.0.0.1:8791/stage.css');
    return p.evaluate(`(${encode})(${[n * size, Math.min(total, (n + 1) * size), STEP, FPS, W, H, QUALITY]})`);
  }));
  const list = lists.flat(), file = Buffer.concat([Buffer.from('WEBP'),
    chunk('VP8X', Buffer.from([2, 0, 0, 0]), u24(W - 1), u24(H - 1)), // 2 = animated
    chunk('ANIM', Buffer.alloc(6)), // loop forever
    ...list.map((f) => chunk('ANMF', u24(f.x / 2), u24(f.y / 2), u24(f.w - 1), u24(f.h - 1), u24(f.ms), Buffer.from([2]), picture(Buffer.from(f.data, 'base64'))))]);
  const head = Buffer.alloc(8); head.write('RIFF'); head.writeUInt32LE(file.length, 4); writeFileSync(out, Buffer.concat([head, file]));
  console.log('preview', `${W}x${H}`, list.length, 'pictures', (list.reduce((s, f) => s + f.ms, 0) / 1000).toFixed(1) + 's', ((file.length + 8) / 1e6).toFixed(1) + ' MB');
} catch (e) { console.error('FAILED', e.message); process.exitCode = 1; }
await b.close();
process.exit(process.exitCode || 0);
