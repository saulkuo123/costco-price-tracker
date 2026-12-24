'use strict';
(() => {
// Every frame is a pure function of time, so frames can be rendered in any order.
const HERO = '1487739'; // the product act two follows; it must be in both 3 天內降價 and 即將到期
const SW = 1000, SH = 1450, S = SW / 390, ANCHOR = 560, VIEW = SH / S;
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const ease = (x) => { x = clamp(x); return x < .5 ? 4 * x ** 3 : 1 - (-2 * x + 2) ** 3 / 2; };
const out = (x) => 1 - (1 - clamp(x)) ** 3;
const spring = (x) => { x = clamp(x); return 1 + 2.4 * (x - 1) ** 3 + 1.4 * (x - 1) ** 2; };
const glide = (x) => { const a = .16, v = 1 / (1 - a); x = clamp(x); return x < a ? v * x * x / (2 * a) : x > 1 - a ? 1 - v * (1 - x) ** 2 / (2 * a) : v * (x - a / 2); };
const $ = (id) => document.getElementById(id);
const el = (cls, parent, html = '') => { const n = document.createElement('div'); n.className = cls; n.innerHTML = html; parent.append(n); return n; };

// ---------- act one: searching the web by hand (made up for the video) ----------
const QUERY = '今天有什麼特價', TYPE = [.8, 2.2], SEARCH = 2.55, OUT = 11;
const icon = (d) => `<svg viewBox="0 0 96 96"><path d="${d}"/></svg>`;
const GOODS = {
  shade: ['遮陽傘', '$297', icon('M12 48a36 32 0 0 1 72 0Z M48 48v26a8 8 0 0 1-16 0 M48 16v-6')],
  shoe: ['毛絨拖鞋', '$747', icon('M10 62c0-8 8-10 18-13 9-3 14-15 28-15 16 0 30 12 30 24 0 8-5 12-13 12H18c-5 0-8-3-8-8Z M34 48c8 2 16 8 18 22')],
  mug: ['咖啡豆', '$599', icon('M20 38h44v26a14 14 0 0 1-14 14H34a14 14 0 0 1-14-14Z M64 44h6a10 10 0 0 1 0 20h-6 M34 18c-4 5 4 7 0 12 M50 18c-4 5 4 7 0 12')],
  bowl: ['陶瓷飯碗', '$447', icon('M12 40h72c0 22-14 36-36 36S12 62 12 40Z M36 82h24 M40 28c-3-5 3-7 0-12 M56 28c-3-5 3-7 0-12')],
  coat: ['羽絨外套', '$1,639', icon('M36 12 48 22 60 12 80 24 88 56 76 60 70 44V82H26V44L20 60 8 56 16 24Z M48 22v60')],
  oil: ['橄欖油', '$629', icon('M40 8h16v18l10 14v42a6 6 0 0 1-6 6H36a6 6 0 0 1-6-6V40l10-14Z M30 52h36 M30 70h36')],
  choc: ['巧克力', '$629', icon('M18 14h60v68H18Z M38 14v68 M58 14v68 M18 37h60 M18 60h60')],
  wrap: ['包裝紙', '$179', icon('M14 24c0-4 18-4 18 0v52c0 4-18 4-18 0Z M39 20c0-4 18-4 18 0v56c0 4-18 4-18 0Z M64 24c0-4 18-4 18 0v52c0 4-18 4-18 0Z M14 42l18-10 M14 58l18-10 M14 74l18-10 M39 40l18-10 M39 56l18-10 M39 72l18-10 M64 42l18-10 M64 58l18-10 M64 74l18-10')],
};
const CARDS = [ // product, centre x, centre y, tilt, time
  ['shade', 470, 1130, -3, 3.7], ['shoe', 690, 1010, 5, 4.5], ['mug', 330, 1290, -8, 5.2], ['bowl', 760, 1400, 7, 5.75],
  ['coat', 330, 900, 6, 6.2], ['oil', 620, 1540, -5, 6.55], ['choc', 780, 870, -6, 6.8], ['wrap', 510, 1230, 3, 7.0],
];
const ASKS = [['之前賣多少？', 70, 680, -4, 7.8], ['特價到哪天？', 380, 1010, 3, 8.6], ['還會再降嗎？', 110, 1370, -2, 9.4]];
const web = { tabs: [], rows: [], cards: [], asks: [] };
const start = () => el('', $('rows'), '<i></i>'.repeat(8));
function buildWeb() {
  web.start = start(); web.start.id = 'start';
  for (const name of ['搜尋結果', ...CARDS.map((c) => GOODS[c[0]][0])]) web.tabs.push(el('tab', $('tabs'), `<i></i><span>${name}</span>`));
  for (const [name, cost, pic] of Object.values(GOODS).slice(0, 6)) web.rows.push(el('row', $('rows'),
    `<div class="pic">${pic}</div><div><div class="name">${name}</div><div class="bone"></div><div class="bone" style="width:62%"></div></div><div class="cost"><span class="badge">特價</span>${cost}</div>`));
  for (const [key] of CARDS) { const [name, cost, pic] = GOODS[key]; web.cards.push(el('card', $('pile'),
    `<div class="head">×</div><div class="pic">${pic}</div><div class="name">${name}</div><div class="cost"><span class="badge">特價</span>${cost}</div><div class="bone"></div><div class="bone" style="width:46%"></div>`)); }
  for (const [text] of ASKS) web.asks.push(el('slip ask', $('pile'), `<b>${text}</b>`));
}
function seekWeb(t) {
  $('dull').style.opacity = 1 - ease((t - OUT) / .7);
  const on = t < OUT + 1; $('webLayer').style.visibility = on ? 'visible' : 'hidden';
  const field = $('field').children, typed = [...QUERY].slice(0, Math.floor(clamp((t - TYPE[0]) / (TYPE[1] - TYPE[0])) * QUERY.length + 1e-6)).join('');
  field[0].textContent = typed; web.tabs[0].lastChild.textContent = t < SEARCH + .1 ? '新分頁' : '搜尋結果'; web.start.style.opacity = 1 - clamp((t - SEARCH - .05) / .12);
  field[1].style.visibility = on && t < SEARCH && (t > TYPE[0] && t < TYPE[1] || Math.floor(t * 2) % 2 === 0) ? 'visible' : 'hidden';
  web.rows.forEach((n, i) => { const k = ease((t - SEARCH - .12 - i * .06) / .3); n.style.opacity = k; n.style.transform = `translateY(${(1 - k) * 34}px)`; });
  const grown = [1, ...CARDS.map((c) => ease((t - c[4]) / .22))], width = Math.min(300, (SW - 24) / grown.reduce((a, b) => a + b)), last = grown.findLastIndex((g) => g > 0); let x = 12;
  web.tabs.forEach((n, i) => { const w = width * grown[i]; Object.assign(n.style, { left: x + 'px', width: Math.max(0, w - 6) + 'px', visibility: on && w > 8 ? 'visible' : 'hidden' }); n.classList.toggle('on', i === last); x += w; });
  const drop = (i) => { const k = clamp((t - OUT - i * .025) / .55); return k * k; };
  $('browser').style.transform = `translateY(${drop(3) * 1700}px)`;
  web.cards.forEach((n, i) => { const [, cx, cy, tilt, at] = CARDS[i], k = (t - at) / .26, f = drop(i % 5); n.style.visibility = on && k > 0 ? 'visible' : 'hidden';
    n.style.opacity = clamp(k * 3); n.style.transform = `translate(${cx}px,${cy + f * 1700}px) rotate(${tilt + f * (i % 2 ? 22 : -22)}deg) scale(${.84 + .16 * spring(k)})`; });
  web.asks.forEach((n, i) => { const [, left, y, tilt, at] = ASKS[i], k = (t - at) / .24, f = drop(i); n.style.visibility = on && k > 0 ? 'visible' : 'hidden';
    n.style.opacity = clamp(k * 3); n.style.transform = `translate(${left}px,${y + f * 1700}px) rotate(${tilt}deg) scale(${1.14 - .14 * out(k)})`; });
}

// ---------- act two: the real site ----------
const FRAMES = { // page, height, lists that are unfolded
  home: ['index.html', 2000, []], drops: ['index.html', 2900, ['#drops']], ending: ['index.html', 3500, ['#drops', '#ending']], product: [`p/${HERO}.html`, 1700, []],
};
const frames = {};
const doc = (f) => frames[f].contentDocument;
const box = (r) => ({ l: r.left, t: r.top, w: r.width, h: r.height });
const find = (f, sel) => { const e = typeof sel === 'string' ? doc(f).querySelector(sel) : sel; if (!e) throw new Error('missing ' + f + ' ' + sel); return e; };
const rect = (f, sel) => box(find(f, sel).getBoundingClientRect());
const whole = (f, sel) => { const r = doc(f).createRange(); r.selectNodeContents(find(f, sel)); return box(r.getBoundingClientRect()); };
function words(f, sel, text) { // the box of the text itself, not of its block
  const walk = doc(f).createTreeWalker(find(f, sel), NodeFilter.SHOW_TEXT), r = doc(f).createRange();
  for (let n; (n = walk.nextNode());) { const i = n.data.indexOf(text); if (i >= 0) { r.setStart(n, i); r.setEnd(n, i + text.length); return box(r.getBoundingClientRect()); } }
  throw new Error('missing text ' + text);
}
const scrollTo = (y, s = S) => ({ cx: 195, cy: y + ANCHOR / s, s });
const shelf = (f, id) => scrollTo(rect(f, id).t - 14);
let T; // the timeline, built once the pages are ready
function camera(track, t) {
  let c = track[0].to;
  for (const k of track.slice(1)) {
    const e = (k.by || ease)((t - k.at) / k.d);
    if (e > 0) c = { cx: c.cx + (k.to.cx - c.cx) * e, cy: c.cy + (k.to.cy - c.cy) * e, s: Math.exp(Math.log(c.s) + (Math.log(k.to.s) - Math.log(c.s)) * e) };
  }
  return { s: c.s, x: clamp(c.cx - SW / 2 / c.s, 0, 390 - SW / c.s), y: Math.max(0, c.cy - ANCHOR / c.s) };
}

function build() {
  const hero = `a[href="p/${HERO}.html"]`, items = [...doc('drops').querySelectorAll('#drops .item')].map((n) => rect('drops', n)), last = items.at(-1);
  const goal = rect('ending', `#ending ${hero}`), chart = rect('product', 'figure'), plot = rect('product', '.chart-plot>svg');
  const points = [...doc('product').querySelectorAll('.chart-plot .plot-point.actual')].map((n) => rect('product', n)).sort((a, b) => a.l - b.l).map((r) => [r.l + r.w / 2, r.t + r.h / 2]);
  const ends = (f, n) => [...doc(f).querySelectorAll('#ending .item')].slice(0, n).map((e) => words(f, e, '12/24 截止'));
  const verdict = '.verdict p:last-child', price = rect('product', '.price-figure');
  // the captions make claims, so stop if today's data no longer supports them
  const history = JSON.parse(find('product', '[data-history]').dataset.history).rows.filter((r) => r[1] !== null), picks = [history[0], history.at(-2), history.at(-1)];
  const must = (ok, what) => { if (!ok) throw new Error('caption does not match the data: ' + what); };
  must(picks[2][1] === Math.min(...history.map((r) => r[1])), 'the last price is not the lowest'); must(picks.every((r) => r[1] < r[2]), 'not every listed day was a special');
  must(find('product', verdict).textContent.includes('（70%）'), 'the discount is not 70%'); must($('fine').textContent.includes(find('home', '.edition time').textContent), 'the date on the end card');
  const at = (x) => OUT + x; // act two is timed from the moment the site appears
  const cam = (first, ...moves) => [{ to: first }, ...moves.map(([x, d, to, by]) => ({ at: at(x), d, to, by }))];
  const t = {
    dur: at(32.4), up: at(.15), down: at(28.2), end: at(28.4),
    scenes: [
      { f: 'home', from: OUT, cam: cam(scrollTo(5), [3.1, .65, shelf('home', '#drops')], [4.35, .65, shelf('home', '#ending')], [5.6, .65, shelf('home', '#deals')], [7.1, .8, shelf('home', '#drops')]) },
      { f: 'drops', from: at(8.65), cam: cam(shelf('drops', '#drops'), [8.95, 3.7, scrollTo(last.t + last.h + 14 - VIEW), glide], [12.9, .8, shelf('drops', '#ending')]) },
      { f: 'ending', from: at(15.15), cam: cam(shelf('ending', '#ending'), [15.45, 1.3, scrollTo(goal.t - 250), glide]) },
      { f: 'product', from: at(17.4), enter: 'slide', cam: cam(scrollTo(100), [18.9, .9, scrollTo(price.t - 3)], [21.3, .9, scrollTo(chart.t - 14)], [22.4, .8, { cx: 187, cy: plot.t - 2 + ANCHOR / 3.4, s: 3.4 }]) },
    ],
    caps: [
      [-1, 3.45, '想撿特價，\n先上網找'], [3.6, 7.45, '一頁一頁點開，\n越比越亂'], [7.6, OUT, '看完還是不知道\n划不划算'],
      ...[[.7, 3.05, '這次打開\n好市多買物筆記'], [3.2, 7.05, '今天有什麼特價，\n一頁看完'], [7.2, 12.85, '這三天降價的，\n點開一長串'], [13, 17.3, '快結束的特價，\n也排在一起'],
        [17.6, 21.25, '這款包裝紙，\n省 70%'], [21.4, 24.75, '跟之前的價格\n比比看'], [24.9, 28.1, '一樣是特價，\n現在才是最低']].map(([a, b, text]) => [at(a), at(b), text]),
    ],
    marks: [
      ...['#drops', '#ending', '#deals'].map((id, i) => ({ f: 'home', r: whole('home', id + ' h2'), at: at(3.8 + i * 1.25) })),
      { f: 'drops', r: whole('drops', '#drops h2'), at: 0, quiet: true }, { f: 'drops', r: whole('drops', '#ending h2'), at: at(13.7) },
      ...ends('drops', 3).map((r, i) => ({ f: 'drops', r, at: at(14.15 + i * .16), quiet: i > 0 })),
      { f: 'ending', r: whole('ending', '#ending h2'), at: 0, quiet: true }, ...ends('ending', 3).map((r) => ({ f: 'ending', r, at: 0, quiet: true })),
      { f: 'ending', r: words('ending', `#ending ${hero}`, '12/25 截止'), at: at(16.75) },
      { f: 'product', r: words('product', verdict, '比原價省 $420（70%）'), at: at(19.85) }, { f: 'product', r: words('product', verdict, '活動到 12/25'), at: at(20.55) },
    ],
    taps: [
      { at: SEARCH, stage: $('go') }, { at: 3.6, stage: web.rows[0] },
      { at: at(8.6), f: 'home', r: whole('home', '#drops summary') }, { at: at(15.1), f: 'drops', r: whole('drops', '#ending summary') }, { at: at(17.3), f: 'ending', r: goal },
    ],
    count: { from: at(8.85), to: at(12.9), at: (y) => 1 + items.filter((r) => r.t + r.h / 2 < y + VIEW - 14).length }, // the lead story is the first drop
    log: at(23.3), picks, since: history[0][0].replaceAll('-', '/'), rings: [points[0], points.at(-2), points.at(-1)].map((p, i) => ({ p, at: at(23.4 + i * .75) })),
  };
  // every sound sits on the thing it belongs to
  const track = t.scenes[1].cam, sound = (kind, at, n = 0) => ({ kind, at: Math.round(at * 1000) / 1000, n }), ticks = [];
  for (let x = t.count.from, was = 0; x < t.count.to; x += 1 / 120) { const n = t.count.at(camera(track, x).y); if (was && n > was) ticks.push(sound('tick', x, n)); was = n; }
  t.sounds = [
    ...[...QUERY].map((_, i) => sound('key', TYPE[0] + (i + 1) / QUERY.length * (TYPE[1] - TYPE[0]), i)), ...t.taps.map((a) => sound('tap', a.at)),
    ...CARDS.map((c, i) => sound('pop', c[4], i)), ...ASKS.map((a, i) => sound('ask', a[4], i)), sound('fall', OUT), sound('rise', OUT + .45),
    ...t.scenes.flatMap((s) => s.cam.slice(1).filter((k) => !k.by).map((k) => sound('flick', k.at))), ...ticks,
    ...t.marks.filter((m) => !m.quiet).map((m) => sound('mark', m.at)), sound('slide', at(17.4)), ...t.rings.map((r, i) => sound('note', r.at, i)), sound('best', t.rings[2].at + .3),
    sound('fall', t.down), sound('end', t.end + .25),
  ].sort((a, b) => a.at - b.at);
  return t;
}

function prepare() {
  for (const c of T.caps) { c.node = el('cap', $('caps')); c.node.textContent = c[2]; }
  for (const m of T.marks) m.node = el('mark', $('over'));
  for (const r of T.rings) r.node = el('ring', $('over'));
  T.count.node = el('slip', $('over'), '<span>這三天降價</span><b></b>');
  const log = el('slip', $('over'), T.picks.map(([day, cost], i) => `<div><span>${day.slice(5).replace('-', '/')}</span><span>特價</span><b>$${cost.toLocaleString('en-US')}</b>${i === 2 ? '<em>最低</em>' : ''}</div>`).join('') + `<p>以 ${T.since} 起的紀錄比較</p>`); log.id = 'log';
  for (const a of T.taps) a.node = el('tap', $('front'));
}

function seek(t) {
  seekWeb(t);
  $('endLayer').style.visibility = t >= T.end ? 'visible' : 'hidden';
  $('slogan').style.opacity = clamp((t - T.end) / .25); $('slogan').style.transform = `scale(${1.1 - .1 * out((t - T.end) / .35)})`;
  const s = (t - T.end - .3) / .3; $('sign').style.opacity = clamp(s * 2); $('sign').style.transform = `translateY(${(1 - out(s)) * 60}px)`; $('fine').style.opacity = clamp((t - T.end - .8) / .3);
  const rise = 1 - ease((t - T.up) / .75) + ease((t - T.down) / .6);
  $('sheetLayer').style.visibility = rise < 1 ? 'visible' : 'hidden'; $('sheetLayer').style.transform = `translateY(${rise * (SH + 10)}px)`;

  for (const f of Object.keys(frames)) frames[f].style.visibility = 'hidden';
  const live = {}, i = T.scenes.findLastIndex((n) => t >= n.from), sheet = rise * (SH + 10);
  if (i >= 0 && rise < 1) {
    const scene = T.scenes[i], slide = scene.enter === 'slide', e = slide ? ease((t - scene.from) / .4) : 1;
    if (e < 1) { place(T.scenes[i - 1], t, -e * 260, live); live[T.scenes[i - 1].f].edge = (1 - e) * SW; }
    place(scene, t, (1 - e) * SW, live); frames[scene.f].style.boxShadow = e < 1 ? '0 0 18px rgba(34,43,64,.28)' : 'none';
  }
  const show = (node, on) => { node.style.visibility = on ? 'visible' : 'hidden'; return on; };
  for (const m of T.marks) {
    const v = live[m.f]; if (!show(m.node, v && t >= m.at)) continue;
    const x = v.X(m.r.l - 3), w = (m.r.w + 6) * v.s, over = v.edge === undefined ? 0 : x + w - v.edge;
    Object.assign(m.node.style, { left: x + 'px', top: v.Y(m.r.t + 1) + 'px', width: w + 'px', height: (m.r.h - 2) * v.s + 'px', transform: `scaleX(${ease((t - m.at) / .35)})`, clipPath: over > 0 ? `inset(0 ${Math.min(over, w)}px 0 0)` : 'none' });
  }
  for (const r of T.rings) {
    const v = live.product, k = (t - r.at) / .3; if (!show(r.node, v && k > 0)) continue;
    Object.assign(r.node.style, { left: v.X(r.p[0]) + 'px', top: v.Y(r.p[1]) + 'px', opacity: clamp(k * 3), transform: `scale(${1.7 - .7 * out(k)})` });
  }
  if (show(T.count.node, live.drops && t >= T.count.from && t < T.count.to + .15)) {
    const k = (t - T.count.from) / .25, gone = clamp((t - T.count.to) / .15); T.count.node.lastChild.textContent = `${T.count.at(live.drops.y)} 項`;
    T.count.node.style.cssText += `;opacity:${Math.min(clamp(k * 3), 1 - gone)};transform:translate(60px,1160px) scale(${1.12 - .12 * out(k)});min-width:380px`;
  }
  const log = $('log');
  if (show(log, live.product && t >= T.log)) {
    log.style.transform = `translateY(${SH - 660 * ease((t - T.log) / .45)}px)`;
    [...log.querySelectorAll('div')].forEach((n, j) => { for (const c of n.children) c.style.opacity = clamp((t - T.rings[j].at) / .18); });
    const best = log.querySelector('em'), b = (t - T.rings[2].at - .3) / .24; best.style.opacity = clamp(b * 3); best.style.transform = `scale(${1.5 - .5 * out(b)})`; log.lastChild.style.opacity = clamp(b);
  }
  for (const a of T.taps) {
    const k = t - a.at, v = live[a.f]; if (!show(a.node, k > -.6 && k < .28 && (a.stage || v))) continue;
    const come = out((k + .6) / .4), press = k < -.12 ? 1 : k < 0 ? 1 - .24 * (k + .12) / .12 : .76 + .5 * out(k / .28);
    let x, y; if (a.stage) { const r = a.stage.getBoundingClientRect(); [x, y] = [r.left + r.width / 2, r.top + r.height / 2]; } else [x, y] = [40 + v.X(a.r.l + a.r.w / 2), 470 + sheet + v.Y(a.r.t + a.r.h / 2)];
    Object.assign(a.node.style, { opacity: k < 0 ? come : 1 - clamp(k / .28), transform: `translate(${x + (1 - come) * 70}px,${y + (1 - come) * 110}px) scale(${press})` });
  }
  for (const c of T.caps) if (show(c.node, t >= c[0] && t < c[1])) c.node.style.opacity = Math.min(clamp((t - c[0]) / .15), clamp((c[1] - t) / .12));
}
function place(scene, t, dx, live) {
  const c = camera(scene.cam, t), f = frames[scene.f], left = Math.round(dx - c.x * c.s), top = Math.round(-c.y * c.s); // whole pixels keep scrolling text sharp once compressed
  f.style.visibility = 'visible'; f.style.zIndex = 1 + T.scenes.indexOf(scene); f.style.transform = `translate(${left}px, ${top}px) scale(${c.s})`;
  live[scene.f] = { s: c.s, y: c.y, X: (x) => x * c.s + left, Y: (y) => y * c.s + top };
}

async function ready() {
  buildWeb();
  await Promise.all(Object.entries(FRAMES).map(([name, [src, h]]) => new Promise((ok) => {
    const f = document.createElement('iframe'); f.style.height = h + 'px'; f.onload = ok; f.src = src; $('frames').append(f); frames[name] = f;
  })));
  for (const [name, [,, open]] of Object.entries(FRAMES)) for (const id of open) find(name, id + ' details.more').open = true;
  const until = async (check, what) => { for (let i = 0; i < 200; i++) { if (check()) return; await new Promise((r) => setTimeout(r, 100)); } throw new Error('timeout ' + what); };
  await until(() => doc('product').querySelectorAll('.chart-plot .plot-point.actual').length > 2, 'chart');
  const images = Object.keys(frames).flatMap((n) => [...doc(n).images].filter((i) => { const r = i.getBoundingClientRect(); return r.width && r.top < FRAMES[n][1]; }));
  for (const i of images) { i.loading = 'eager'; i.decoding = 'sync'; }
  await until(() => images.every((i) => i.complete || !i.isConnected), 'images');
  await Promise.all(images.map((i) => i.decode().catch(() => {})));
  await Promise.all([92, 108, 224].map((n) => document.fonts.load(`700 ${n}px "Songti TC"`)));
  T = build(); prepare(); seek(0);
  return { dur: T.dur, sounds: T.sounds, images: images.length, broken: images.filter((i) => i.isConnected && !i.naturalWidth).length };
}
Object.assign(window, { ready, seek });
})();
