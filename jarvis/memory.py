"""Вечерняя выжимка дня в `40_Journal/YYYY-MM-DD.md`: разговорные темы, действия в доме, сценарии и траты.

Работает идемпотентно (при повторном вызове за тот же день обновляет раздел `## Итоги дня`) и может
вызываться как вручную (`POST /memory/digest`), так и по расписанию (`JARVIS_DAILY_DIGEST_AT`, например `22:30`).
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from .store import COST, Store, _text

TIME_RE = re.compile(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*$")
SECTION_RE = re.compile(r"(?ms)^## Итоги дня.*?(?=^## |\Z)")


class DailyDigest:
    def __init__(self, vault: Path, store: Store, at_fn=lambda: "", clock=time.time):
        self.vault = vault
        self.store = store
        self.at_fn = at_fn
        self.clock = clock
        self._last_date = ""

    def build_and_save(self, now_ts: float | None = None) -> dict:
        """Собирает статистику и темы за текущие сутки и записывает раздел `## Итоги дня` в журнал."""
        ts = self.clock() if now_ts is None else now_ts
        dt = datetime.fromtimestamp(ts)
        day_start = dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        day_str = f"{dt:%Y-%m-%d}"

        turns = 0
        spent = 0.0
        channels: Counter[str] = Counter()
        tools: Counter[str] = Counter()
        topics: list[str] = []
        alerts: list[str] = []

        rows = self.store.db.execute(
            "SELECT channel, kind, name, payload FROM journal WHERE ts>=? ORDER BY id ASC",
            (day_start,),
        ).fetchall()

        for channel, kind, name, payload in rows:
            raw = payload or ""
            ch = (channel or "").removesuffix("-agent")
            if kind == "user" and not (channel or "").endswith("-agent"):
                turns += 1
                if ch:
                    channels[ch] += 1
                clean_q = " ".join(_text(raw).split())
                if clean_q and len(clean_q) > 2:
                    topics.append(clean_q[:120] + ("…" if len(clean_q) > 120 else ""))
            elif kind in ("assistant", "prewarm") and "cost_usd" in raw:
                if found := COST.search(raw):
                    spent += float(found[1])
            elif kind == "tool" and name:
                short = str(name).removeprefix("mcp__jarvis__").removeprefix("mcp__home__")
                tools[short] += 1
            elif kind == "alert":
                try:
                    data = json.loads(raw)
                    msg = str(data.get("message") or data.get("text") or name or "")
                except ValueError:
                    msg = raw[:120]
                if msg:
                    alerts.append(" ".join(msg.split())[:120])

        lines = [f"## Итоги дня ({dt:%H:%M})", ""]
        ch_txt = ", ".join(f"{k}: {v}" for k, v in channels.most_common()) or "без обращений"
        lines.append(f"- **Обращений:** {turns} ({ch_txt}); расход моделей: ${spent:.4f}")
        if tools:
            top_tools = ", ".join(f"`{k}` ×{v}" if v > 1 else f"`{k}`" for k, v in tools.most_common(8))
            lines.append(f"- **Инструменты и дом:** {top_tools}")
        if alerts:
            lines.append(f"- **Срабатывания ({len(alerts)}):** " + "; ".join(alerts[-5:]))
        if topics:
            lines.append("- **Ключевые запросы дня:**")
            for t in topics[-6:]:
                lines.append(f"  - {t}")
        section = "\n".join(lines) + "\n"

        target = self.vault / "40_Journal" / f"{day_str}.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        existing = target.read_text(encoding="utf-8") if target.exists() else f"# {day_str}\n\n"
        if SECTION_RE.search(existing):
            updated = SECTION_RE.sub(section, existing)
        else:
            sep = "" if existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "\n\n")
            updated = existing + sep + section
        target.write_text(updated, encoding="utf-8")
        self._last_date = day_str
        return {
            "ok": True,
            "file": f"40_Journal/{day_str}.md",
            "turns": turns,
            "spent_usd": round(spent, 4),
            "summary": section.strip(),
        }

    async def tick(self) -> dict | None:
        """Хук планировщика: раз в сутки после наступления JARVIS_DAILY_DIGEST_AT сохраняет выжимку."""
        spec = str(self.at_fn() or "").strip()
        m = TIME_RE.match(spec)
        if not m:
            return None
        now = self.clock()
        dt = datetime.fromtimestamp(now)
        day_str = f"{dt:%Y-%m-%d}"
        if self._last_date == day_str:
            return None
        target_min = int(m[1]) * 60 + int(m[2])
        cur_min = dt.hour * 60 + dt.minute
        if target_min <= cur_min <= target_min + 15:
            return self.build_and_save(now)
        return None
