window.Deals = (() => {
  'use strict';
  function calendar(now = new Date()) {
    const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Taipei' }).format(now);
    const limit = new Date(today + 'T00:00:00Z');
    limit.setUTCDate(limit.getUTCDate() + 3);
    const through = limit.toISOString().slice(0, 10);
    const short = date => Number(date.slice(5, 7)) + '/' + Number(date.slice(8));
    const expired = end => Boolean(end && end < today);
    function label(end) {
      if (expired(end)) return '優惠已結束';
      return end === today ? '今天截止' : short(end) + ' 截止';
    }
    function prepare(row) {
      return expired(row.end) ? { ...row, base: null, expired: true } : row;
    }
    const ending = row => row.end >= today && row.end <= through;
    return { today, through, short, expired, label, prepare, ending };
  }
  function watchDate(today) {
    function checkDate() {
      if (!document.hidden && calendar().today !== today) location.reload();
    }
    document.addEventListener('visibilitychange', checkDate);
    window.addEventListener('pageshow', checkDate);
  }
  return { calendar, watchDate };
})();
