/* 首頁和比價頁共用的商品搜尋。只做文字比對，不讀寫頁面。 */
window.ProductSearch = (() => {
  'use strict';
  const han = /\p{Script=Han}/u;
  const runs = /\p{Script=Han}+|[^\p{Script=Han}]+/gu;

  const normalize = (text) => text.normalize('NFKC').toLowerCase().trim();
  const squeeze = (text) => text.replace(/\s+/gu, '');
  // 只去掉中文旁邊的空格；英數之間的留著，「5 0 款」才不會變成 50款
  const glue = (text) => text.replace(/(?<=\p{Script=Han})\s+|\s+(?=\p{Script=Han})/gu, '');

  function prepare(product) {
    const codeKey = normalize(product.code);
    const nameKey = normalize(product.name);
    const englishKey = normalize(product.english || '');
    return {
      ...product, codeKey, nameKey, englishKey, glued: glue(nameKey),
      letters: squeeze(nameKey) + ' ' + squeeze(englishKey),
      search: [codeKey, nameKey, englishKey].join(' '),
    };
  }

  // 不管空格的比對：中文直接比；英文全部接起來容易湊出不相干的字，所以至少要五個字母
  function containsJoined(product, word) {
    if (han.test(word)) return wholeWord(product.glued, word);
    return /^[a-z]{5,}$/u.test(word) && product.letters.includes(word);
  }

  const contains = (product, word) => product.search.includes(word) || containsJoined(product, word);

  // 英數要是完整的單字：TV 不算在 KTV 裡，LED 不算在 sealed 裡
  function wholeWord(text, word) {
    const alnum = /[a-z0-9]/u;
    for (let at = text.indexOf(word); at !== -1; at = text.indexOf(word, at + 1)) {
      const before = alnum.test(word[0]) && alnum.test(text[at - 1] || '');
      const after = alnum.test(word.at(-1)) && alnum.test(text[at + word.length] || '');
      if (!before && !after) return true;
    }
    return false;
  }

  // 連在一起的中文最少要拆成幾段才能全部找到；每段至少兩個字，拆不出來就是 Infinity
  function pieces(product, run) {
    const best = new Array(run.length + 1).fill(Infinity);
    best[0] = 0;
    for (let start = 0; start < run.length; start += 1) {
      if (best[start] === Infinity) continue;
      for (let end = start + 2; end <= run.length; end += 1) {
        if (!product.search.includes(run.slice(start, end))) break;
        best[end] = Math.min(best[end], best[start] + 1);
      }
    }
    return best[run.length];
  }

  function split(product, word) {
    let total = 0;
    for (const run of word.match(runs)) {
      if (han.test(run)) total += contains(product, run) ? 1 : pieces(product, run);
      else total += wholeWord(product.search, run) ? 1 : Infinity;
      if (total === Infinity) break;
    }
    return total;
  }

  // 數字越小越符合：0 品號或品名相同（不管空格）、1 品名含有整個搜尋詞、2 每個詞都找得到、3 以上要拆開才找得到
  function rank(product, query, words) {
    const joined = glue(query);
    if ([product.codeKey, product.glued, product.englishKey].includes(joined)) return 0;
    if (wholeWord(product.nameKey, query) || containsJoined(product, joined)) return 1;
    let extra = 0;
    for (const word of words) {
      if (contains(product, word)) continue;
      extra += split(product, word);
      if (extra === Infinity) return Infinity;
    }
    return 2 + extra;
  }

  function find(products, text) {
    const query = normalize(text);
    // 頓號和逗號當成空格；1,000 裡的逗號要留著
    const words = query.split(/\s+|、|,(?!\d)/u).filter(Boolean);
    if (!words.length) return [];
    return products.map((product) => [rank(product, query, words), product])
      .filter(([score]) => score < Infinity)
      .sort((a, b) => a[0] - b[0])
      .map(([, product]) => product);
  }

  return { prepare, find };
})();
