// Minimal Chrome DevTools client. Uses a throwaway profile and no extra packages.
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'; import { createHash } from 'node:crypto';
export async function launch(dir) {
  const profile = mkdtempSync(dir + '/chrome-');
  const child = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', [
    '--headless=new', '--remote-debugging-port=0', '--user-data-dir=' + profile, '--no-first-run',
    '--no-default-browser-check', '--disable-extensions', '--disable-sync', '--disable-background-networking',
    '--hide-scrollbars', '--force-color-profile=srgb', '--disable-renderer-backgrounding',
    '--disable-background-timer-throttling',
    '--disable-gpu-rasterization', // text drawn by the GPU now and then lost part of a character, which flickers in the video
    'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const url = await new Promise((ok, no) => {
    let s = ''; child.stderr.on('data', (d) => { s += d; const m = s.match(/ws:\/\/\S+/); if (m) ok(m[0]); });
    child.on('exit', () => no(new Error('chrome exited: ' + s)));
  });
  const ws = new WebSocket(url); await new Promise((ok) => ws.addEventListener('open', ok, { once: true }));
  let id = 0; const waiting = new Map(); const listeners = [];
  ws.addEventListener('message', (e) => {
    const m = JSON.parse(e.data);
    if (m.id) { const w = waiting.get(m.id); waiting.delete(m.id); m.error ? w.no(new Error(JSON.stringify(m.error))) : w.ok(m.result); }
    else for (const l of listeners) l(m);
  });
  const send = (method, params = {}, sessionId) => new Promise((ok, no) => {
    waiting.set(++id, { ok, no }); ws.send(JSON.stringify({ id, method, params, sessionId }));
  });
  async function page(width, height, scale = 1) {
    const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
    const s = (m, p) => send(m, p, sessionId);
    await s('Page.enable'); await s('Runtime.enable'); await s('Log.enable');
    await s('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: scale, mobile: false });
    const logs = [];
    // Product photos: Chrome fetches each one once, later runs and other workers read the saved copy.
    mkdirSync(dir + '/photos', { recursive: true });
    await s('Fetch.enable', { patterns: [{ urlPattern: 'https://*' }] });
    listeners.push(async (m) => {
      if (m.sessionId !== sessionId || m.method !== 'Fetch.requestPaused') return;
      const { requestId, request, responseStatusCode, responseErrorReason, responseHeaders } = m.params, file = `${dir}/photos/${createHash('sha1').update(request.url).digest('hex')}`;
      try {
        if (responseStatusCode === undefined && !responseErrorReason) {
          if (!existsSync(file)) return await s('Fetch.continueRequest', { requestId, interceptResponse: true });
          const { type, body } = JSON.parse(readFileSync(file, 'utf8'));
          return await s('Fetch.fulfillRequest', { requestId, responseCode: 200, responseHeaders: [{ name: 'content-type', value: type }], body });
        }
        if (responseStatusCode === 200) {
          const r = await s('Fetch.getResponseBody', { requestId }), type = responseHeaders.find((h) => h.name.toLowerCase() === 'content-type')?.value || 'image/jpeg';
          if (type.startsWith('image/')) writeFileSync(file, JSON.stringify({ type, body: r.base64Encoded ? r.body : Buffer.from(r.body).toString('base64') }));
        }
        await s('Fetch.continueRequest', { requestId });
      } catch (e) { logs.push('PHOTO ' + e.message); }
    });
    listeners.push((m) => {
      if (m.sessionId !== sessionId) return;
      if (m.method === 'Runtime.exceptionThrown') logs.push('EXC ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
      if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') logs.push('LOG ' + m.params.entry.text + ' ' + (m.params.entry.url || ''));
      if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') logs.push('CON ' + m.params.args.map((a) => a.value || a.description).join(' '));
    });
    const evaluate = async (expression) => {
      const r = await s('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
      return r.result.value;
    };
    const goto = async (u) => {
      const loaded = new Promise((ok) => { const l = (m) => { if (m.sessionId === sessionId && m.method === 'Page.loadEventFired') { listeners.splice(listeners.indexOf(l), 1); ok(); } }; listeners.push(l); });
      await s('Page.navigate', { url: u }); await loaded;
      for (let i = 0; i < 100 && !(await evaluate('document.readyState==="complete" && location.href!=="about:blank"')); i++) await new Promise((r) => setTimeout(r, 50));
    };
    const shot = async (opts = {}) => Buffer.from((await s('Page.captureScreenshot', { format: 'png', optimizeForSpeed: true, ...opts })).data, 'base64');
    return { s, evaluate, goto, shot, logs };
  }
  return { page, close: async () => { // wait for a clean exit, then make sure nothing is left running
    const gone = new Promise((ok) => child.exitCode !== null || child.signalCode ? ok() : child.once('exit', ok));
    send('Browser.close').catch(() => {});
    if (await Promise.race([gone.then(() => 0), new Promise((ok) => setTimeout(ok, 4000, 1))])) { child.kill('SIGKILL'); await gone; }
    ws.close(); for (let i = 0; i < 10; i++) try { rmSync(profile, { recursive: true, force: true }); break; } catch { await new Promise((ok) => setTimeout(ok, 200)); }
  } };
}
