from __future__ import annotations

import time
from datetime import datetime
from typing import Callable


def run_daily(
    task: Callable[[], None],
    at_time: str = "09:00",
    stop_after_run: bool = False,
    poll_seconds: int = 15,
) -> None:
    hour, minute = _parse_time(at_time)
    last_run_day = None

    while True:
        now = datetime.now()
        if now.hour == hour and now.minute == minute and last_run_day != now.date():
            task()
            last_run_day = now.date()
            if stop_after_run:
                return
        time.sleep(poll_seconds)


def _parse_time(time_str: str) -> tuple[int, int]:
    parts = time_str.split(":", 1)
    if len(parts) != 2:
        raise ValueError("time must be HH:MM")
    hour = int(parts[0])
    minute = int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("time must be HH:MM in 24-hour format")
    return hour, minute
