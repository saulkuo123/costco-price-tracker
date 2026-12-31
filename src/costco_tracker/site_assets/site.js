/* Search and compare read only the generated, same-origin catalog and product pages. */
(() => {
  'use strict';
  const main = document.getElementById('main');
  const page = document.body.dataset.page;
  const day = window.Deals.calendar();
  window.Deals.watchDate(day.today);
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

  async function load(path) {
    const response = await fetch(root + path, { cache: 'no-cache' });
    if (!response.ok) throw new Error('讀取網站資料失敗');
    return response;
  }

  async function json(path) {
    return (await load(path)).json();
  }

  // Each product page carries its own price history; parsing it never runs or loads its content.
  async function pageHistory(code) {
    const text = await (await load('p/' + encodeURIComponent(code) + '.html')).text();
    const figure = new DOMParser().parseFromString(text, 'text/html').querySelector('figure[data-history]');
    return JSON.parse(figure.dataset.history);
  }

  function historyFor(code) {
    if (!codePattern.test(code)) return Promise.reject(new Error('品號格式不符'));
    if (!histories.has(code)) {
      const pending = pageHistory(code).catch((error) => {
        histories.delete(code);
        throw error;
      });
      histories.set(code, pending);
    }
    return histories.get(code);
  }

  function products() {
    catalog ??= json('data/products.json').then((rows) => {
      return rows.filter((row) => codePattern.test(row.code)).map(day.prepare).map(window.ProductSearch.prepare);
    }).catch((error) => {
      catalog = null;
      throw error;
    });
    return catalog;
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
      meta.append(el('span', 'ends', day.label(product.end)));
    }
    copy.append(meta);
    const amount = el('div', 'item-amount');
    amount.append(el('strong', Number.isFinite(product.price) ? 'item-price' : 'private-price', money(product.price)));
    link.append(photo(product), copy, amount);
    item.append(link);
    return item;
  }

  function pages(container, rows, makeRow, size = pageSize) {
    const list = el('ul', 'item-list');
    let shown = 0;
    const more = el('button', 'secondary page-more', '顯示更多商品');
    more.type = 'button';
    const append = (moveFocus = false) => {
      const first = list.children.length;
      const next = rows.slice(shown, shown + size);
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

  function setParam(key, value, state = null) {
    const url = new URL(location.href);
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
    window.history.replaceState(state, '', url);
  }

  async function refreshDeals() {
    for (const item of main.querySelectorAll('[data-end]')) {
      const end = item.dataset.end;
      const label = item.querySelector('.ends');
      if (label) label.textContent = day.label(end);
      else if (day.expired(end)) {
        item.querySelector('.item-meta, .lead-figures').append(el('span', 'ends', '優惠已結束'));
      }
    }
    const ending = main.querySelector('#ending');
    const deals = main.querySelector('#deals');
    function reveal() {
      for (const fallback of main.querySelectorAll('.deal-fallback')) fallback.remove();
      ending.hidden = deals.hidden = false;
    }
    if (document.querySelector('footer time')?.dateTime === day.today) return reveal();

    // 跨日後，原本未列入前三天或超出靜態清單上限的商品也可能要補上。
    ending.querySelector('.shelf-heading p').textContent = '3 天內截止（至 ' + day.short(day.through) + '）';
    for (const shelf of [ending, deals]) {
      shelf.replaceChildren(shelf.querySelector('.shelf-heading'), el('p', 'shelf-empty', '載入優惠中'));
    }
    let rows;
    try {
      rows = await products();
    } catch {
      for (const fallback of main.querySelectorAll('.deal-fallback')) {
        fallback.append(el('p', 'shelf-empty', '無法載入優惠，請重新整理頁面。'));
      }
      return;
    }
    const active = rows.filter(row => !row.excludeHome && discountRate(row) > 0);
    const savingOrder = (a, b) => (b.base - b.price) - (a.base - a.price) || a.code.localeCompare(b.code);
    const soon = active.filter(day.ending).sort((a, b) => a.end.localeCompare(b.end) || savingOrder(a, b));
    active.sort((a, b) => discountRate(b) - discountRate(a) || savingOrder(a, b));
    function show(shelf, items, size, empty) {
      if (!items.length) {
        shelf.lastChild.textContent = empty;
        return;
      }
      shelf.lastChild.remove();
      pages(shelf, items, browseCard, size);
    }
    show(ending, soon, 3, '目前沒有 3 天內截止的優惠。');
    show(deals, active, 4, '目前沒有特價商品。');
    reveal();
  }

  function home() {
    refreshDeals();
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
        const matches = window.ProductSearch.find(rows, query);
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

  const discountRate = (product) => Number.isFinite(product.base) && Number.isFinite(product.price) && product.base > product.price
    ? (product.base - product.price) / product.base : 0;
  const percentLabel = (rate) => rate < .005 ? '（不到 1%）' : '（' + Math.round(rate * 100) + '%）';

  function browseCard(product) {
    const item = el('li', 'item');
    const link = productLink(product, 'item-link', '');
    const copy = el('div', 'item-copy');
    const name = el('span', 'item-name');
    appendName(name, product.name);
    const meta = el('div', 'item-meta');
    const off = discountRate(product);
    if (off) meta.append(el('span', 'delta', '省 ' + money(product.base - product.price) + percentLabel(off)));
    if (product.end) {
      meta.append(el('span', 'ends', day.label(product.end)));
    }
    if (product.status) meta.append(el('span', 'stock-text', product.status));
    copy.append(name, meta);
    const amount = el('div', 'item-amount');
    amount.append(el('strong', Number.isFinite(product.price) ? 'item-price' : 'private-price', money(product.price)));
    if (off) amount.append(el('span', 'was', '原價 ' + money(product.base)));
    link.append(photo(product), copy, amount);
    item.append(link);
    return item;
  }

  async function browse() {
    const nav = document.getElementById('browse-categories');
    const title = document.getElementById('browse-title');
    const subs = main.querySelector('.browse-subs');
    const sale = main.querySelector('input[name="sale"]');
    const stock = main.querySelector('input[name="stock"]');
    const sort = main.querySelector('select[name="sort"]');
    const count = main.querySelector('.browse-count');
    const list = main.querySelector('.browse-list');
    const state = {
      cat: params.get('cat') || '', sub: params.get('sub') || '',
      sale: params.get('sale') === '1', stock: params.get('stock') === '1', sort: params.get('sort') || 'discount',
    };
    if (![...sort.options].some((option) => option.value === state.sort)) state.sort = 'discount';
    sale.checked = state.sale;
    stock.checked = state.stock;
    sort.value = state.sort;
    count.textContent = '載入商品中';
    let categories;
    let rows;
    try {
      [categories, rows] = await Promise.all([json('data/categories.json'), products()]);
    } catch {
      count.textContent = '';
      list.replaceChildren(message('無法載入商品資料', '請重新載入頁面。', '重新載入', () => location.reload()));
      return;
    }
    rows = rows.filter((product) => product.cat);
    const byKey = new Map(categories.map((category) => [category.key, category]));
    if (!byKey.has(state.cat)) state.cat = '';
    if (!byKey.get(state.cat)?.subs.some((sub) => sub.key === state.sub)) state.sub = '';
    // 載入期間使用者可能已經改過條件，以畫面上的為準
    Object.assign(state, { sale: sale.checked, stock: stock.checked, sort: sort.value });

    const priceOrder = (direction) => (a, b) => {
      const pa = Number.isFinite(a.price), pb = Number.isFinite(b.price);
      if (pa !== pb) return pa ? -1 : 1;
      return pa ? direction * (a.price - b.price) : 0;
    };
    const orders = {
      discount: (a, b) => discountRate(b) - discountRate(a) || priceOrder(1)(a, b),
      'price-asc': priceOrder(1),
      'price-desc': priceOrder(-1),
    };

    function remember() {
      const url = new URL(location.href);
      url.search = '';
      if (state.cat) url.searchParams.set('cat', state.cat);
      if (state.sub) url.searchParams.set('sub', state.sub);
      if (state.sale) url.searchParams.set('sale', '1');
      if (state.stock) url.searchParams.set('stock', '1');
      if (state.sort !== 'discount') url.searchParams.set('sort', state.sort);
      window.history.replaceState(null, '', url);
    }

    function chip(key, label, total) {
      const button = el('button', 'secondary chip');
      button.type = 'button';
      button.setAttribute('aria-pressed', String(state.sub === key));
      button.append(el('span', '', label), el('span', 'count', number.format(total)));
      button.addEventListener('click', () => {
        state.sub = key;
        render();
        subs.querySelector('[aria-pressed="true"]')?.focus();
      });
      return button;
    }

    function render(moveFocus = false) {
      const category = byKey.get(state.cat);
      for (const link of nav.querySelectorAll('a')) {
        if (link.dataset.cat === state.cat) {
          link.setAttribute('aria-current', 'true');
          const strip = nav.parentElement;
          strip.scrollLeft += link.getBoundingClientRect().left - strip.getBoundingClientRect().left;
        } else link.removeAttribute('aria-current');
      }
      const sub = category?.subs.find((item) => item.key === state.sub);
      title.textContent = category ? category.name + (sub ? '：' + sub.name : '') : '全部商品';
      subs.replaceChildren();
      subs.hidden = !category || category.subs.length < 2;
      if (!subs.hidden) {
        subs.append(chip('', '全部', category.count), ...category.subs.map((item) => chip(item.key, item.name, item.count)));
      }
      const matches = rows.filter((product) => (!state.cat || product.cat === state.cat)
        && (!state.sub || product.sub === state.sub)
        && (!state.sale || discountRate(product) > 0)
        && (!state.stock || !product.status)).sort(orders[state.sort]);
      count.textContent = '共 ' + number.format(matches.length) + ' 項';
      list.replaceChildren();
      if (matches.length) pages(list, matches, browseCard, 60);
      else list.append(message('這個條件沒有商品', '可以取消「只看特價」或「只看有貨」，或換一個分類。', '清除篩選', () => {
        state.sale = sale.checked = false;
        state.stock = stock.checked = false;
        render(true);
      }));
      remember();
      if (moveFocus) title.focus();
    }

    nav.addEventListener('click', (event) => {
      const link = event.target.closest('a[data-cat]');
      if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
      event.preventDefault();
      state.cat = byKey.has(link.dataset.cat) ? link.dataset.cat : '';
      state.sub = '';
      render(true);
    });
    sale.addEventListener('change', () => { state.sale = sale.checked; render(); });
    stock.addEventListener('change', () => { state.stock = stock.checked; render(); });
    sort.addEventListener('change', () => { state.sort = sort.value; render(); });
    render();
  }

  function chartMessage(figure, title, explanation) {
    const caption = el('figcaption', 'chart-heading');
    caption.append(el('h2', '', title));
    figure.replaceChildren(caption, el('p', 'chart-empty', explanation));
  }

  function product() {
    const verdict = main.querySelector('.verdict');
    const end = verdict.dataset.end;
    if (day.expired(end)) {
      verdict.querySelector('h2').textContent = '優惠已結束';
      verdict.lastElementChild.textContent = '售價與單價為最後紀錄，請至好市多確認最新價格。';
      main.querySelector('.price-block span').textContent = '最後紀錄售價';
      main.querySelector('.regular-price').remove();
      main.querySelector('.deadline').append('（已結束）');
    } else if (end === day.today) {
      main.querySelector('.deadline').append('（今天截止）');
    }
    main.querySelector('.deal-fallback')?.remove();
    verdict.hidden = main.querySelector('.price-block').hidden = false;
    const figure = main.querySelector('figure');
    try {
      window.PriceChart.mount(figure, [JSON.parse(figure.dataset.history)]);
    } catch {
      chartMessage(figure, '價格歷史', '無法載入價格紀錄，請重新整理頁面。');
    }
    const link = main.querySelector('.compare-add');
    if (link) compareButton(link);
  }

  const savedCompare = () => window.CompareTools.savedList(() => window.localStorage);

  // 其他分頁改了清單，或按上一頁回到這裡時，畫面要跟著更新
  function onListChange(update) {
    // 只理會清單本身：讀取時的試寫也會發出事件，全部回應的話兩個分頁會互相觸發停不下來
    window.addEventListener('storage', (event) => {
      if (event.key === window.CompareTools.key || event.key === null) update();
    });
    window.addEventListener('pageshow', (event) => { if (event.persisted) update(); });
  }

  // 沒有 JavaScript 或瀏覽器不給存時，保留原本連到比較頁的連結
  function compareButton(link) {
    const { limit } = window.CompareTools;
    const { code } = link.dataset;
    const saved = savedCompare();
    const status = el('p', 'compare-status');
    status.id = 'compare-status';
    status.setAttribute('role', 'status');
    link.parentElement.append(status);
    const button = el('button', 'secondary compare-toggle');
    button.type = 'button';
    button.setAttribute('aria-describedby', status.id);
    const view = el('a', 'secondary', '看比較清單');
    view.href = root + 'compare.html';

    function cannotSave() {
      const focused = document.activeElement === button;
      button.replaceWith(link);
      view.remove();
      status.textContent = '瀏覽器不讓網站存資料，清單無法累積。請到比較頁，用搜尋加入其他商品。';
      if (focused) link.focus();
    }

    function render(message = '') {
      const codes = saved.read();
      if (!codes) return cannotSave();
      const added = codes.includes(code);
      const full = !added && codes.length >= limit;
      button.textContent = (added ? '移除比較' : full ? '比較清單已滿' : '加入比較') + '（' + codes.length + '／' + limit + '）';
      button.setAttribute('aria-disabled', String(full));
      view.hidden = !codes.length;
      status.textContent = full ? '最多比較 ' + limit + ' 項。先到比較清單移除一項，就能加入這項商品。' : message;
      if (link.isConnected) link.replaceWith(button, view);
    }

    button.addEventListener('click', () => {
      const codes = saved.read();
      if (!codes) return cannotSave();
      const added = codes.includes(code);
      if (!added && codes.length >= limit) return render();
      const next = added ? codes.filter((other) => other !== code) : [...codes, code];
      if (!saved.write(next)) return cannotSave();
      render(added ? '已從比較清單移除。' : '已加入比較清單。');
    });
    onListChange(() => render());
    render();
  }

  function unitLine(product, best) {
    const line = el('span', 'unit-line');
    const { unit } = product;
    if (!unit) {
      line.append('單價：好市多沒有提供');
      return line;
    }
    const amount = unit.value < 10 && (!unit.slack || unit.slack < .01) ? unit.value.toFixed(3) : number.format(unit.value);
    // slack 不是一分錢，代表已經從每公克、每公斤換算過
    const notes = [!unit.slack ? '本站計算' : unit.slack === .01 ? '好市多標示' : '由好市多標示換算'];
    if (unit.odd) notes.push('和品名的數量對不上');
    if (product.status === '已下架') notes.push('已下架');
    if (product.expired) notes.push('優惠已結束');
    if (notes.length > 1) notes.push('不列入比較');
    line.append('單價 $' + amount + '／' + unit.per + '（' + notes.join('，') + '）');
    if (best) line.append(' ', el('strong', 'unit-best', '單價最低'));
    return line;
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
    const usable = (codes) => Array.from({ length: 4 }, (_, i) => (
      byCode.get(codes[i])?.comparable && codes.indexOf(codes[i]) === i ? codes[i] : ''
    ));
    // 畫面為了保留線條顏色，順序可能和存的不同，所以只看有哪些品號
    const sameCodes = (a, b) => a.length === b.length && a.every((code) => b.includes(code));
    const source = main.querySelector('.compare-source');
    const saved = savedCompare();
    const stored = saved.read();
    const codesInUrl = (params.get('ids') || '').split(',');
    const requested = usable(codesInUrl.slice(0, 4));
    // own：畫面上是使用者自己的清單，改動會存起來。別人分享的網址只照網址顯示，不碰存好的清單。
    // 自己的清單也會寫進網址方便分享，所以用 history.state 記住它是自己的
    let own = Boolean(stored) && (!params.get('ids') || Boolean(window.history.state?.own)
      || sameCodes(codesInUrl.filter(Boolean), stored));
    const slots = own ? usable(stored) : requested;
    let unmount = () => {};
    let version = 0;

    function remember() {
      const codes = slots.filter(Boolean);
      if (own && !saved.write(codes)) own = false;
      setParam('ids', codes.length ? slots.join(',') : '', own ? { own: true } : null);
      showSource();
    }

    function showSource() {
      const mine = saved.read();
      source.replaceChildren();
      if (!mine) {
        source.append(el('p', '', '瀏覽器不讓網站存資料，這份清單只留在網址裡，離開前可以把網址存起來。'));
        return;
      }
      if (own) {
        source.append(el('p', '', '清單只存在這個瀏覽器，不會上傳。複製網址就能分享。'));
        return;
      }
      source.append(el('p', '', '這是網址帶來的清單，在這裡增減不會動到你自己的清單。'));
      const actions = el('div', 'compare-source-actions');
      const choose = (label, action) => {
        const button = el('button', 'secondary', label);
        button.type = 'button';
        button.addEventListener('click', () => {
          const current = saved.read();
          if (!current) {
            showSource();
            return;
          }
          action(current);
          own = true;
          showSelection(true);
          showMatches();
          source.focus();
        });
        actions.append(button);
      };
      const mineCount = usable(mine).filter(Boolean).length;
      if (mineCount) choose('看我的清單（' + mineCount + ' 項）', (current) => slots.splice(0, 4, ...usable(current)));
      if (slots.some(Boolean)) choose(mineCount ? '用這份取代我的清單' : '存成我的清單', () => {});
      source.append(actions);
    }

    onListChange(() => {
      const mine = own && saved.read();
      if (!mine) {
        const focused = source.contains(document.activeElement);
        showSource();
        if (focused) source.focus();
        return;
      }
      if (sameCodes(usable(mine).filter(Boolean), slots.filter(Boolean))) return;
      // 還在清單裡的商品留在原位，線條顏色才不會變
      slots.forEach((code, i) => { if (!mine.includes(code)) slots[i] = ''; });
      for (const code of usable(mine)) if (code && !slots.includes(code)) slots[slots.indexOf('')] = code;
      showSelection(false);
      setParam('ids', slots.some(Boolean) ? slots.join(',') : '', { own: true });
      showMatches();
    });

    async function showSelection(changed) {
      const request = ++version;
      if (changed) remember();
      const active = slots.flatMap((code, slot) => code ? [{ ...byCode.get(code), slot }] : []);
      count.textContent = active.length + '／4';
      selected.replaceChildren();
      const units = window.CompareTools.unitSummary(active);
      main.querySelector('.unit-summary').textContent = units.message;
      main.querySelector('.unit-help').hidden = !active.some((product) => product.unit);
      if (active.length) {
        const list = el('ol');
        for (const product of active) {
          const row = el('li');
          const key = el('span', 'compare-key');
          key.append(legendKey('series-' + product.slot, product.slot), el('span', '', product.slot + 1));
          const link = productLink(product, '', '');
          appendName(link, product.name);
          const copy = el('div', 'compare-copy');
          const deadline = product.end ? '・' + day.label(product.end) : '';
          copy.append(link, el('span', 'compare-price', money(product.price) + deadline + (product.status ? '・' + product.status : '')),
            unitLine(product, units.best.includes(product.code)));
          const remove = el('button', 'remove', '移除');
          remove.type = 'button';
          remove.setAttribute('aria-label', '移除 ' + product.name);
          remove.addEventListener('click', () => {
            slots[product.slot] = '';
            showSelection(true);
            showMatches();
            input.focus();
          });
          row.append(key, copy, remove);
          list.append(row);
        }
        selected.append(list);
      } else {
        selected.append(el('p', 'compare-empty', '還沒有加入商品'));
      }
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
      const data = window.ProductSearch.find(rows, query).filter((product) => product.comparable);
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
    // 自己的清單順便寫進網址，並清掉已經不能比較的品號；別人分享的先不動任何東西
    if (!own) showSource();
    showSelection(own);
  }

  if (page === 'home') home();
  if (page === 'product') product();
  if (page === 'compare') compare();
  if (page === 'browse') browse();
})();
