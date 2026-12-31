/* 比較清單（存在使用者自己的瀏覽器）和單價比較。不讀寫頁面，也不連網。 */
window.CompareTools = (() => {
  'use strict';
  const limit = 4;
  const key = 'costco-compare';
  const codePattern = /^[0-9A-Za-z][0-9A-Za-z_-]{0,63}(?![\s\S])/u;

  function clean(value) {
    if (!Array.isArray(value)) return [];
    const codes = value.filter((code) => typeof code === 'string' && codePattern.test(code));
    return [...new Set(codes)].slice(0, limit);
  }

  // getStorage 是函式：有些瀏覽器設定連讀取 localStorage 這個屬性都會出錯
  function savedList(getStorage) {
    function read() {
      let text;
      try {
        const storage = getStorage();
        storage.setItem(key + '-test', '1');
        storage.removeItem(key + '-test');
        text = storage.getItem(key);
      } catch {
        return null;
      }
      try {
        return clean(JSON.parse(text));
      } catch {
        return [];
      }
    }

    function write(codes) {
      try {
        getStorage().setItem(key, JSON.stringify(clean(codes)));
        return true;
      } catch {
        return false;
      }
    }

    return { read, write };
  }

  // 好市多的標示是進位後的數字，實際落在 value - slack 到 value 之間；範圍重疊就分不出高低
  function lowest(items) {
    const ceiling = Math.min(...items.map(({ unit }) => unit.value));
    // 畫面上 10 元以下顯示三位小數、以上兩位；看不出差別的當成一樣
    const epsilon = ceiling < 10 ? 0.0005 : 0.005;
    const possible = items.filter(({ unit }) => (unit.slack
      ? unit.value - unit.slack < ceiling - epsilon || unit.value <= ceiling + epsilon
      : unit.value <= ceiling + epsilon));
    return possible.length === 1 || possible.every(({ unit }) => !unit.slack) ? possible : [];
  }

  function unitSummary(items) {
    const usable = items.filter(({ unit, status, expired }) => unit && !unit.odd && status !== '已下架' && !expired);
    const groups = new Map();
    for (const item of usable) groups.set(item.unit.per, [...(groups.get(item.unit.per) || []), item]);
    const best = [];
    const notes = [];
    const compared = [...groups].filter(([, group]) => group.length > 1);
    if (groups.size > 1) {
      notes.push('單位不同（' + [...groups.keys()].join('、') + '）' + (compared.length
        ? '不能互相比較，只在相同單位之間標出最低。' : '，無法比較單價。'));
    } else if (items.length > 1 && usable.length < 2) {
      notes.push('能比較單價的商品不到兩項。');
    }
    for (const [per, group] of compared) {
      const winners = lowest(group);
      best.push(...winners.map(({ code }) => code));
      if (!winners.length) notes.push('每' + per + '的單價太接近，好市多的標示有進位，分不出哪個最低。');
      if (!/^(?:100公克|100毫升|張|片|抽)$/u.test(per)) notes.push('每' + per + '的內容量可能不同，請一起看商品規格。');
    }
    return { best, message: notes.join('') };
  }

  return { limit, key, savedList, unitSummary };
})();
