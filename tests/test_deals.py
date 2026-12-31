from test_search import run_node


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
