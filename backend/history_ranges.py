"""Local-calendar bounds shared by dashboard history endpoints."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass


@dataclass(frozen=True)
class HistoryWindow:
    start: dt.datetime
    stop: dt.datetime
    bucket: str

    def metadata(self) -> dict:
        return {
            "from": self.start.date().isoformat(),
            "to": (self.stop - dt.timedelta(microseconds=1)).date().isoformat(),
            "bucket": self.bucket,
        }

    def keys(self) -> list[str]:
        t = self.start
        keys = []
        while t < self.stop:
            if self.bucket == "hour":
                keys.append(t.strftime("%Y-%m-%d %H:00"))
                t += dt.timedelta(hours=1)
            elif self.bucket == "month":
                keys.append(t.strftime("%Y-%m"))
                t = (t.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
            else:
                keys.append(t.date().isoformat())
                t += dt.timedelta(days=1)
        return keys


def history_window(period: str, start: str = "", end: str = "", *, now: dt.datetime | None = None) -> HistoryWindow:
    now = now or dt.datetime.now()
    today = now.date()
    if period == "24h":
        hour = now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
        return HistoryWindow(hour - dt.timedelta(hours=23), hour + dt.timedelta(hours=1), "hour")
    if period == "custom":
        first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
        if last < first or last > today or (last - first).days > 365:
            raise ValueError("日期需在过去一年长度内，且结束日期不能晚于今天")
    else:
        days = {"today": 1, "7d": 7, "14d": 14, "30d": 30, "90d": 90, "1y": 365}.get(period)
        if days is None:
            raise ValueError("无效的历史时段")
        first, last = today - dt.timedelta(days=days - 1), today
    bucket = "hour" if first == last else "month" if (last - first).days >= 92 else "day"
    return HistoryWindow(dt.datetime.combine(first, dt.time.min), dt.datetime.combine(last + dt.timedelta(days=1), dt.time.min), bucket)
