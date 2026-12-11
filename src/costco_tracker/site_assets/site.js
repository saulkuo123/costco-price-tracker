/* Search and compare read only the generated, same-origin catalog and histories. */
(() => {
  'use strict';
  const main = document.getElementById('main');
  const page = document.body.dataset.page;
  const params = new URLSearchParams(location.search);
  const number = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 2 });
  const money = (amount) => Number.isFinite(amount) ? '$' + number.format(amount) : '價格未公開';
  const codePattern = /^[0-9A-Za-z][0-9A-Za-z_-]{0,63}(?![\s\S])/u;
  const pageSize = 24;
  const root = page === 'product' ? '../' : '';
  const histories = new Map();
  let catalog;

  function el(tag, className = '', content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = content;
    return node;
  }

  function productLink(product, className = '', content = product.name) {
    const link = el('a', className, content);
    link.href = root + 'p/' + encodeURIComponent(product.code) + '.html';
    return link;
  }

  async function json(path) {
    const response = await fetch(root + path);
    if (!response.ok) throw new Error('讀取網站資料失敗');
    return response.json();
  }

  function historyFor(code) {
    if (!codePattern.test(code)) return Promise.reject(new Error('品號格式不符'));
    if (!histories.has(code)) {
      const pending = json('data/history/' + encodeURIComponent(code) + '.json').catch((error) => {
        histories.delete(code);
        throw error;
      });
      histories.set(code, pending);
    }
    return histories.get(code);
  }

  function normalize(text) {
    return text.normalize('NFKC').toLowerCase();
  }

  function products() {
    catalog ??= json('data/products.json').then((rows) => {
      return rows.filter((row) => codePattern.test(row.code)).map((product) => ({
        ...product, search: normalize([product.code, product.name, product.english || ''].join(' ')),
      }));
    }).catch((error) => {
      catalog = null;
      throw error;
    });
    return catalog;
  }

  function find(rows, query) {
    const words = normalize(query).split(/\s+/u);
    return rows.filter((product) => words.every((word) => product.search.includes(word)));
  }

  function appendName(node, name) {
    const measurement = /(?:[Xx×] )?\d+(?:[.,]\d+)?(?:公克|公斤|公升|毫升|公分|英吋|吋|件|個|瓶|包|入|顆|片|抽|粒|組|歲)/gu;
    let start = 0;
    for (const match of name.matchAll(measurement)) {
      node.append(name.slice(start, match.index), el('span', 'unbroken', match[0]));
      start = match.index + match[0].length;
    }
    node.append(name.slice(start));
  }

  function safeImage(value) {
    if (typeof value !== 'string' || /[\u0000-\u0020\u007f\\]/u.test(value)) return null;
    try {
      const url = new URL(value);
      if (url.origin === 'https://www.costco.com.tw' && !url.username && !url.password) return value;
    } catch {
      return null;
    }
    return null;
  }

  const svgNS = 'http://www.w3.org/2000/svg';
  function fallback() {
    const node = el('div', 'image-fallback');
    node.setAttribute('role', 'img');
    node.setAttribute('aria-label', '暫無商品照片');
    const svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('viewBox', '0 0 32 32');
    svg.setAttribute('width', '26');
    svg.setAttribute('height', '26');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(svgNS, 'path');
    path.setAttribute('d', 'M5 10.5 16 5l11 5.5V22l-11 5.5L5 22V10.5Zm0 0L16 16l11-5.5M16 16v11.5M10.5 7.8l11 5.4');
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '1.5');
    path.setAttribute('stroke-linejoin', 'round');
    svg.append(path);
    node.append(svg, el('span', '', '暫無照片'));
    return node;
  }

  function imageFailed(img) {
    const photo = img.closest('.photo');
    if (!photo) return;
    img.remove();
    photo.classList.add('missing');
    const placeholder = photo.querySelector('.photo-placeholder');
    if (placeholder) placeholder.hidden = false;
    else photo.append(fallback());
  }

  document.addEventListener('error', (event) => {
    if (event.target instanceof HTMLImageElement) imageFailed(event.target);
  }, true);
  for (const img of document.querySelectorAll('.photo img')) {
    if (img.complete && !img.naturalWidth) imageFailed(img);
  }

  function photo(product) {
    const frame = el('div', 'photo');
    const image = safeImage(product.image);
    if (!image) {
      frame.classList.add('missing');
      frame.append(fallback());
      return frame;
    }
    const img = el('img');
    img.alt = '';
    img.width = 360;
    img.height = 360;
    img.loading = 'lazy';
    img.decoding = 'async';
    img.referrerPolicy = 'no-referrer';
    img.addEventListener('error', () => imageFailed(img), { once: true });
    img.src = image;
    frame.append(img);
    return frame;
  }

  function searchCard(product) {
    const item = el('li', 'item');
    const link = productLink(product, 'item-link', '');
    const copy = el('div', 'item-copy');
    const name = el('span', 'item-name');
    appendName(name, product.name);
    copy.append(name);
    const meta = el('div', 'item-meta');
    if (product.status) meta.append(el('span', 'stock-text', product.status));
    if (product.end) {
      const [month, day] = product.end.slice(5).split('-').map(Number);
      meta.append(el('span', 'ends', month + '/' + day + ' 截止'));
    }
    copy.append(meta);
    const amount = el('div', 'item-amount');
    amount.append(el('strong', Number.isFinite(product.price) ? 'item-price' : 'private-price', money(product.price)));
    link.append(photo(product), copy, amount);
    item.append(link);
    return item;
  }

  function pages(container, rows, makeRow) {
    const list = el('ul', 'item-list');
    let shown = 0;
    const more = el('button', 'secondary page-more', '顯示更多商品');
    more.type = 'button';
    const append = (moveFocus = false) => {
      const first = list.children.length;
      const next = rows.slice(shown, shown + pageSize);
      list.append(...next.map(makeRow));
      shown += next.length;
      more.hidden = shown >= rows.length;
      if (moveFocus) list.children[first]?.querySelector('a, button:not(:disabled)')?.focus();
    };
    more.addEventListener('click', () => append(true));
    append();
    container.append(list, more);
  }

  function message(title, subtitle, label, action) {
    const box = el('div', 'no-results');
    const button = el('button', 'secondary', label);
    button.type = 'button';
    button.addEventListener('click', action);
    box.append(el('h3', '', title), el('p', '', subtitle), button);
    return box;
  }

  function setParam(key, value) {
    const url = new URL(location.href);
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
    window.history.replaceState(null, '', url);
  }

  function home() {
    const form = main.querySelector('form');
    const input = form.querySelector('input');
    const results = document.getElementById('results');
    let version = 0;

    async function showResults(query, moveFocus) {
      const request = ++version;
      main.classList.toggle('is-search', Boolean(query));
      main.querySelector('.home-headline').hidden = Boolean(query);
      main.querySelector('.search-headline').hidden = !query;
      results.hidden = !query;
      if (!query) return;
      const heading = el('h2', '', '搜尋結果');
      heading.id = 'search-title';
      heading.tabIndex = -1;
      results.replaceChildren(heading, el('p', 'search-query', '載入商品中'));
      try {
        const rows = await products();
        if (request !== version) return;
        const matches = find(rows, query);
        results.replaceChildren(heading, el('p', 'search-query', '「' + query + '」找到 ' + number.format(matches.length) + ' 項商品'));
        if (matches.length) pages(results, matches, searchCard);
        else results.append(message('找不到符合的商品', '請試試品牌、品號，或縮短關鍵字。', '重新搜尋', () => {
          input.value = '';
          setParam('q', '');
          showResults('', false);
          input.focus();
        }));
      } catch {
        if (request !== version) return;
        results.replaceChildren(heading, message('無法載入商品資料', '請重新載入後再搜尋。', '重新載入', () => showResults(query, true)));
      }
      if (moveFocus) heading.focus();
    }

    input.value = params.get('q') || '';
    showResults(input.value.trim(), false);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const query = input.value.trim();
      setParam('q', query);
      showResults(query, true);
    });
    input.addEventListener('search', () => {
      if (!input.value) form.requestSubmit();
    });
  }

  function chartMessage(figure, title, explanation) {
    const caption = el('figcaption', 'chart-heading');
    caption.append(el('h2', '', title));
    figure.replaceChildren(caption, el('p', 'chart-empty', explanation));
  }

  async function product() {
    const figure = main.querySelector('figure');
    const code = figure.dataset.code;
    try {
      window.PriceChart.mount(figure, [await historyFor(code)]);
    } catch {
      chartMessage(figure, '價格歷史', '無法載入價格紀錄，請重新整理頁面。');
    }
  }

  async function compare() {
    const selected = main.querySelector('.selected-products');
    const count = main.querySelector('.compare-count');
    const matches = main.querySelector('.compare-results');
    const form = main.querySelector('form');
    const input = form.querySelector('input');
    const figure = main.querySelector('figure');
    const { mount, legendKey } = window.PriceChart;
    let rows;
    try {
      rows = await products();
    } catch {
      selected.append(el('p', 'compare-empty', '無法載入商品資料，請重新整理頁面。'));
      chartMessage(figure, '價格走勢比較', '目前無法比較。');
      return;
    }
    const byCode = new Map(rows.map((p) => [p.code, p]));
    const requested = (params.get('ids') || '').split(',', 4);
    const slots = Array.from({ length: 4 }, (_, i) => {
      const code = requested[i];
      return byCode.get(code)?.comparable && requested.indexOf(code) === i ? code : '';
    });
    let unmount = () => {};
    let version = 0;

    async function showSelection(remember) {
      const request = ++version;
      const active = slots.flatMap((code, slot) => code ? [{ ...byCode.get(code), slot }] : []);
      count.textContent = active.length + '／4';
      selected.replaceChildren();
      if (active.length) {
        const list = el('ol');
        for (const product of active) {
          const row = el('li');
          const key = el('span', 'compare-key');
          key.append(legendKey('series-' + product.slot, product.slot), el('span', '', product.slot + 1));
          const link = productLink(product, '', '');
          appendName(link, product.name);
          const remove = el('button', 'remove', '移除');
          remove.type = 'button';
          remove.setAttribute('aria-label', '移除 ' + product.name);
          remove.addEventListener('click', () => {
            slots[product.slot] = '';
            showSelection(true);
            showMatches();
            input.focus();
          });
          row.append(key, link, remove);
          list.append(row);
        }
        selected.append(list);
      } else {
        selected.append(el('p', 'compare-empty', '還沒有加入商品'));
      }
      if (remember) setParam('ids', active.length ? slots.join(',') : '');
      unmount();
      if (active.length) chartMessage(figure, '價格走勢比較', '載入價格紀錄中');
      try {
        const data = await Promise.all(active.map(async (product) => ({
          ...product, ...await historyFor(product.code),
        })));
        if (request === version) unmount = mount(figure, data, true);
      } catch {
        if (request === version) chartMessage(figure, '價格走勢比較', '無法載入價格紀錄，請重新整理頁面。');
      }
    }

    function showMatches() {
      const query = input.value.trim();
      matches.replaceChildren();
      if (!query) return;
      const data = find(rows, query).filter((product) => product.comparable);
      if (!data.length) {
        matches.append(el('p', '', '找不到有公開價格的商品。'));
        return;
      }
      const full = slots.every(Boolean);
      if (full) matches.append(el('p', '', '已選滿 4 項，移除後即可再加入。'));
      pages(matches, data, (product) => {
        const row = el('li');
        const name = el('span');
        appendName(name, product.name);
        const exists = slots.includes(product.code);
        const button = el('button', '', exists ? '已加入' : '加入');
        button.type = 'button';
        button.disabled = exists || full;
        button.setAttribute('aria-label', button.textContent + ' ' + product.name);
        button.addEventListener('click', () => {
          const vacancy = slots.indexOf('');
          if (vacancy === -1 || slots.includes(product.code)) return;
          slots[vacancy] = product.code;
          showSelection(true);
          showMatches();
          input.focus();
        });
        row.append(name, button);
        return row;
      });
    }

    form.addEventListener('submit', (event) => {
      event.preventDefault();
      showMatches();
    });
    showSelection(false);
  }

  if (page === 'home') home();
  if (page === 'product') product();
  if (page === 'compare') compare();
})();
