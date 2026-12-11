/* One TWD axis. A point always comes from a confirmed Taipei observation. */
window.PriceChart = (() => {
  'use strict';
  const day = 86400000;
  const millis = (date) => Date.parse(date + 'T00:00:00+08:00');
  const shortDate = (date) => date.slice(5, 10).split('-').map(Number).join('/');
  const fullDate = (date) => date.replaceAll('-', '/');
  const number = new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 2 });
  const valid = Number.isFinite;
  const value = (point) => point === undefined ? '無紀錄' : valid(point.price) ? '$' + number.format(point.price) : '價格未公開';

  function html(tag, className = '', text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function svg(tag, attributes) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    return node;
  }

  function ticksFor(values) {
    let min = Infinity;
    let max = -Infinity;
    for (const price of values) {
      min = Math.min(min, price);
      max = Math.max(max, price);
    }
    const span = Math.max(max - min, max * 0.13, 4);
    const paddedMin = Math.max(0, min - span * 0.18);
    const paddedMax = max + span * 0.22;
    const ideal = (paddedMax - paddedMin) / 4;
    const unit = 10 ** Math.floor(Math.log10(ideal));
    const step = [1, 2, 2.5, 5, 10].find((size) => size * unit >= ideal) * unit;
    const first = Math.floor(paddedMin / step) * step;
    const last = Math.ceil(paddedMax / step) * step;
    if (!Number.isFinite(last)) return [0, max];
    return Array.from({ length: Math.round((last - first) / step) + 1 }, (_, i) => first + i * step);
  }

  function marker(style, pattern, x, y) {
    const shape = pattern === 1 ? svg('rect', { x: x - 4, y: y - 4, width: 8, height: 8, rx: 1 })
      : pattern === 2 ? svg('path', { d: `M ${x} ${y - 6} l 6 10 h -12 Z` })
      : pattern === 3 ? svg('path', { d: `M ${x} ${y - 6} l 6 6 -6 6 -6 -6 Z` })
      : svg('circle', { cx: x, cy: y, r: style === 'regular' ? 3 : 4.5 });
    const node = svg('g', { class: 'plot-point ' + style, 'data-point': '' });
    node.append(shape);
    return node;
  }

  function legendKey(style, pattern) {
    const node = svg('svg', { class: 'line-key', width: 28, height: 16, viewBox: '0 0 28 16', 'aria-hidden': 'true' });
    node.append(svg('path', { class: 'series-line ' + style, d: 'M 0 8 H 28' }));
    if (style !== 'regular') node.append(marker(style, pattern, 14, 8));
    return node;
  }

  function observations(product, column) {
    return new Map(product.rows.map((row) => [row[0], { price: row[column], breakBefore: Boolean(row[3]) }]));
  }

  function seriesFor(products, compare) {
    if (compare) return products.map((p) => ({
      key: String(p.slot + 1), name: p.name, style: 'series-' + p.slot, pattern: p.slot,
      values: observations(p, 1),
    }));
    return [
      { name: '售價', style: 'actual', values: observations(products[0], 1) },
      { name: '原價', style: 'regular', values: observations(products[0], 2) },
    ];
  }

  function table(title, dates, series, compare) {
    const details = html('details', 'chart-data');
    const grid = html('table');
    const caption = grid.createCaption();
    caption.className = 'sr-only';
    caption.textContent = title + '（新台幣）';
    const head = grid.createTHead().insertRow();
    const headings = ['日期', ...series.map((item) => compare ? item.key + ' 號' : item.name)];
    for (const label of headings) {
      const cell = html('th', '', label);
      cell.scope = 'col';
      head.append(cell);
    }
    const body = grid.createTBody();
    for (const date of dates) {
      const row = body.insertRow();
      const cell = html('th', '', fullDate(date));
      cell.scope = 'row';
      row.append(cell);
      for (const item of series) row.insertCell().textContent = value(item.values.get(date));
    }
    details.append(html('summary', '', '查看每日價格'), grid);
    return details;
  }

  function mount(figure, products, compare = false) {
    const dates = [...new Set(products.flatMap((p) => p.rows.map((row) => row[0])))].sort();
    const series = seriesFor(products, compare);
    const prices = series.flatMap((item) => [...item.values.values()].map((point) => point.price).filter(valid));
    const ranged = dates.length > 1
      ? fullDate(dates[0]) + '–' + fullDate(dates.at(-1))
      : dates.length ? fullDate(dates[0]) : '';
    const promos = compare ? [] : products[0].promos;
    const title = compare ? '價格走勢比較' : '價格歷史';
    const caption = html('figcaption', 'chart-heading');
    const heading = html('div');
    heading.append(html('h2', '', title));
    if (dates.length) heading.append(html('p', '', ranged + '，' + dates.length + ' 天紀錄'));
    caption.append(heading);
    if (prices.length) caption.append(html('span', 'chart-unit', '新台幣'));
    figure.replaceChildren(caption);
    if (!prices.length) {
      const description = products.length ? '目前沒有公開價格可繪製' : '請先加入想比較的商品';
      figure.append(html('p', 'chart-empty', description));
      if (dates.length) figure.append(table(title, dates, series, compare));
      return () => {};
    }

    const legend = html('ul', 'chart-legend');
    for (const item of series) {
      const key = html('li');
      key.append(legendKey(item.style, item.pattern), html('span', '', compare ? item.key + '　' + item.name : item.name));
      legend.append(key);
    }
    if (promos.length) {
      const key = html('li');
      key.append(html('span', 'promo-key'), '促銷期間');
      legend.append(key);
    }

    const plot = html('div', 'chart-plot');
    const drawing = svg('svg', { 'aria-hidden': 'true' });
    plot.append(drawing);
    const controls = html('div', 'plot-controls');
    const readout = html('div', 'chart-readout');
    const readoutDate = html('span', 'readout-date');
    const readoutValues = html('span', 'readout-values');
    readout.append(readoutDate, readoutValues);
    const announcement = html('p', 'sr-only');
    announcement.setAttribute('aria-live', 'polite');
    figure.append(legend, plot, controls, readout, announcement, table(title, dates, series, compare));

    const ticks = ticksFor(prices);
    const lastDays = compare ? [] : series.map((item) => dates.findLast((date) => valid(item.values.get(date)?.price)));
    const sameLastPrice = lastDays[0] !== undefined && lastDays[0] === lastDays[1] &&
      series[0].values.get(lastDays[0]).price === series[1].values.get(lastDays[1]).price;
    let dateIndex = dates.length - 1;
    let scale;
    let guide;
    let slider;
    const buttons = [];

    function select(index, announce = false) {
      dateIndex = index;
      const date = dates[index];
      readoutDate.textContent = fullDate(date);
      const labels = series.map((item) => {
        const name = compare ? item.key + ' 號' : item.name;
        const price = value(item.values.get(date));
        const line = html('span', '', name + ' ');
        line.append(html('strong', '', price));
        return line;
      });
      readoutValues.replaceChildren(...labels);
      if (announce) announcement.textContent = fullDate(date) + '，' + labels.map((line) => line.textContent).join('，');
      if (guide) guide.setAttribute('transform', `translate(${scale(millis(date) + day / 2)} 0)`);
      buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(index === i)));
      if (slider) {
        slider.value = index;
        slider.setAttribute('aria-valuetext', fullDate(date));
      }
    }

    if (dates.length <= 5) {
      dates.forEach((date, i) => {
        const button = html('button', '', shortDate(date));
        button.type = 'button';
        button.setAttribute('aria-label', fullDate(date) + '的價格');
        button.addEventListener('focus', () => select(i, true));
        button.addEventListener('click', () => select(i, true));
        controls.append(button);
        buttons.push(button);
      });
    } else {
      slider = html('input');
      slider.type = 'range';
      slider.min = 0;
      slider.max = dates.length - 1;
      slider.setAttribute('aria-label', '紀錄日期');
      slider.addEventListener('input', () => select(Number(slider.value), true));
      controls.append(slider);
    }

    function draw() {
      const width = Math.round(plot.getBoundingClientRect().width);
      if (!width) return;
      const height = width < 480 ? 208 : 260;
      const left = ticks.at(-1) >= 10000 ? 60 : 48;
      const right = width - (compare ? 24 : sameLastPrice ? 132 : 100);
      const top = 12;
      const bottom = height - 12;
      const start = millis(dates[0]);
      const end = millis(dates.at(-1)) + day;
      scale = (timestamp) => left + ((timestamp - start) / (end - start)) * (right - left);
      const y = (price) => bottom - (price - ticks[0]) / (ticks.at(-1) - ticks[0]) * (bottom - top);
      drawing.setAttribute('viewBox', `0 0 ${width} ${height}`);
      drawing.setAttribute('height', height);
      drawing.replaceChildren();

      for (const [before, after] of promos) {
        const x0 = Math.max(left, scale(before));
        const x1 = Math.min(right, scale(after));
        if (x1 > x0) drawing.append(svg('rect', { class: 'promo-band', x: x0, y: top, width: x1 - x0, height: bottom - top }));
      }
      for (const tick of ticks) {
        const tickY = y(tick);
        const label = svg('text', { class: 'axis-tick', x: left - 8, y: tickY + 4, 'text-anchor': 'end' });
        label.textContent = tick >= 1e8 ? tick.toExponential(0) : number.format(tick);
        drawing.append(svg('path', { class: 'grid-line', d: `M ${left} ${tickY} H ${right}` }), label);
      }
      guide = svg('path', { class: 'chart-guide', d: `M 0 ${top} V ${bottom}` });
      drawing.append(svg('path', { class: 'axis-line', d: `M ${left} ${top} V ${bottom} H ${right}` }), guide);

      const labels = [];
      for (const item of [...series].reverse()) {
        let previous;
        let last;
        const pieces = [];
        const dots = [];
        for (const date of dates) {
          const point = item.values.get(date);
          if (!point || !valid(point.price)) {
            previous = undefined;
            continue;
          }
          const timestamp = millis(date);
          const x = scale(timestamp + day / 2);
          const py = y(point.price);
          const continues = previous === timestamp - day && !point.breakBefore;
          pieces.push(`${continues ? 'L' : 'M'} ${x} ${py}`);
          dots.push(marker(item.style, item.pattern, x, py));
          previous = timestamp;
          last = { item, x, y: py, price: point.price };
        }
        drawing.append(svg('path', { class: 'series-line ' + item.style, d: pieces.join(' ') }));
        const points = document.createDocumentFragment();
        dots.forEach((dot) => points.append(dot));
        drawing.append(points);
        if (last) labels.push({ ...last, label: compare ? item.key : item.name + ' ' + (last.price >= 1e7 ? last.price.toExponential(0) : number.format(last.price)) });
      }

      if (sameLastPrice) {
        labels[0].label = '售價＝原價 $' + (
          labels[0].price >= 1e7 ? labels[0].price.toExponential(0) : number.format(labels[0].price)
        );
        labels.pop();
      }
      labels.sort((a, b) => a.y - b.y);
      labels.forEach((label, i) => {
        const minY = i ? labels[i - 1].labelY + 18 : top + 7;
        label.labelY = Math.max(minY, Math.min(label.y, bottom - (labels.length - 1 - i) * 18));
        const labelX = right + 8;
        const text = svg('text', { class: 'end-label', x: labelX, y: label.labelY + 4 });
        text.textContent = label.label;
        drawing.append(svg('path', { class: 'label-leader', d: `M ${label.x + 5} ${label.y} H ${labelX - 6} L ${labelX - 3} ${label.labelY}` }), text);
      });
      select(dateIndex);
    }

    drawing.addEventListener('pointermove', (event) => {
      if (!scale) return;
      const cursor = event.clientX - drawing.getBoundingClientRect().left;
      let nearest = dateIndex;
      let distance = Infinity;
      dates.forEach((date, i) => {
        const gap = Math.abs(scale(millis(date) + day / 2) - cursor);
        if (gap < distance) {
          nearest = i;
          distance = gap;
        }
      });
      if (nearest !== dateIndex) select(nearest);
    });
    const observer = new ResizeObserver(draw);
    observer.observe(plot);
    draw();
    return () => observer.disconnect();
  }

  return { mount, legendKey };
})();
