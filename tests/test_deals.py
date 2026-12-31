from test_search import run_node


def test_return_to_tab_after_taipei_midnight():
    assert run_node("deals.js", """(() => {
      const events = new EventTarget();
      globalThis.document = events;
      window.addEventListener = events.addEventListener.bind(events);
      let reloads = 0;
      globalThis.location = { reload() { reloads++; } };
      const today = Deals.calendar().today;
      Deals.watchDate(today);
      events.dispatchEvent(new Event('pageshow'));
      const same = reloads;
      Deals.watchDate('2000-01-01');
      document.hidden = true;
      events.dispatchEvent(new Event('visibilitychange'));
      const hidden = reloads;
      document.hidden = false;
      events.dispatchEvent(new Event('visibilitychange'));
      const visible = reloads;
      reloads = 0;
      events.dispatchEvent(new Event('pageshow'));
      return [same, hidden, visible, reloads];
    })()""") == [0, 0, 1, 1]


def test_taipei_midnight_and_rolling_window():
    assert run_node("deals.js", """data.map(time => {
      const day = Deals.calendar(new Date(time));
      const rows = ['2026-12-30', '2026-12-31', '2027-01-03', '2027-01-04', null]
        .map(end => day.prepare({end, price: 50, base: 100}));
      return [day.today, day.label(rows[1].end), rows.filter(day.ending).map(p => p.end),
              rows.map(p => p.base), rows[0].price];
    })""", ["2026-12-30T15:59:59Z", "2026-12-30T16:00:00Z"]) == [
        ["2026-12-30", "12/31 截止", ["2026-12-30", "2026-12-31"], [100] * 5, 50],
        ["2026-12-31", "今天截止", ["2026-12-31", "2027-01-03"], [None, 100, 100, 100, 100], 50],
    ]
