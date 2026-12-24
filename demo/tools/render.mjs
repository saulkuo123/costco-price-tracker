// node render.mjs <work dir> still <t,t,...>   saves single pictures to <work dir>/shots
// node render.mjs <work dir> video <workers>    saves every frame to <work dir>/frames and the sound list to sounds.json
import { launch } from './cdp.mjs'; import { mkdirSync, writeFileSync } from 'node:fs';
const [,, dir, mode, value] = process.argv, FPS = 30, browsers = [];
// One browser per worker: background tabs of a shared browser never paint.
async function stage() {
  const b = await launch(dir); browsers.push(b);
  const p = await b.page(1080, 1920); await p.goto('http://127.0.0.1:8791/stage.html');
  return { p, info: await p.evaluate('ready()') };
}
const soon = (work, what) => Promise.race([work, new Promise((_, no) => setTimeout(() => no(new Error('stuck: ' + what)), 60000).unref())]);
const frame = async (p, t, type) => { await p.evaluate(`new Promise(r=>{seek(${t});requestAnimationFrame(()=>r())})`); return p.shot(type === 'png' ? {} : { format: 'jpeg', quality: 95 }); };
const quiet = (p) => p.logs.filter((l) => !l.includes('favicon'));
try {
  if (mode === 'still') {
    const { p, info } = await soon(stage(), 'load'); mkdirSync(`${dir}/shots`, { recursive: true });
    console.log(info.dur, 's,', info.images, 'images,', info.broken, 'broken', quiet(p));
    for (const t of value.split(',')) writeFileSync(`${dir}/shots/${Number(t).toFixed(2).padStart(5, '0')}.png`, await soon(frame(p, t, 'png'), t));
  } else {
    const folder = `${dir}/frames`, started = Date.now(), clock = () => ((Date.now() - started) / 1000).toFixed(1) + 's'; mkdirSync(folder, { recursive: true });
    const stages = await soon(Promise.all(Array.from({ length: Number(value) }, stage)), 'load'), total = Math.round(stages[0].info.dur * FPS); let next = 0;
    if (stages.some((s) => s.info.broken)) throw new Error('some product photos did not load');
    writeFileSync(`${dir}/sounds.json`, JSON.stringify({ dur: stages[0].info.dur, sounds: stages[0].info.sounds }));
    console.log('ready', clock());
    await Promise.all(stages.map(async ({ p }) => { for (let i; (i = next++) < total;) writeFileSync(`${folder}/${String(i).padStart(5, '0')}.jpg`, await soon(frame(p, i / FPS), i)); }));
    console.log(total, 'frames', clock(), stages.flatMap((s) => quiet(s.p)).slice(0, 5));
  }
} catch (e) { console.error('FAILED', e.message); process.exitCode = 1; }
await Promise.all(browsers.map((b) => b.close()));
process.exit(process.exitCode || 0); // a half-closed socket must not keep us waiting
