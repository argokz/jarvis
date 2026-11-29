"""Журнал ошибок приложения: окно, браузер и телефон присылают сюда свои сбои, чтобы их можно было разобрать.

Пишется в data/logs/client.jsonl (по строке JSON на ошибку) с ротацией: три файла по 2 МБ.
Принимает и без токена — ошибка входа тоже важна, — но с пределом частоты и размера, а поля обрезаются.
Токены и коды из текста вырезаются до записи.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger("jarvis.client")

MAX_BYTES = 2 * 1024 * 1024
KEEP = 3
PER_MINUTE = 30          # записей в минуту с одного адреса
FIELDS = {"level": 10, "where": 80, "message": 500, "name": 60, "stack": 3000, "url": 200, "ua": 200, "role": 20,
          "extra": 1000, "window": 20, "version": 40}
SECRET = re.compile(r"(token=|Bearer\s+|sk-ant-|gh[pousr]_|github_pat_)[^\s&\"'#]+", re.I)


def clean(entry: dict) -> dict:
    """Только известные поля, строки нужной длины, без токенов; адрес — без query (там бывает ?token=)."""
    out = {}
    for key, limit in FIELDS.items():
        value = entry.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, default=str)
        if key == "url":  # без query (там бывает ?token=), но с меткой окна вроде #avatar
            fragment = value.split("#", 1)[1][:20] if "#" in value else ""
            value = value.split("?", 1)[0].split("#", 1)[0] + (f"#{fragment}" if fragment else "")
        value = SECRET.sub(lambda m: m.group(1) + "***", value)
        out[key] = value[:limit]
    if out.get("level") not in ("error", "warn", "info"):
        out["level"] = "error"
    return out


class ClientLog:
    def __init__(self, path: Path, clock=time.time):
        self.path, self._clock = path, clock
        self._hits: dict[str, list[float]] = {}

    def allowed(self, source: str) -> bool:
        now = self._clock()
        recent = [t for t in self._hits.get(source, []) if now - t < 60]
        if len(recent) >= PER_MINUTE:
            self._hits[source] = recent
            return False
        recent.append(now)
        self._hits[source] = recent
        if len(self._hits) > 1000:  # адресов много — память не растёт без конца
            self._hits = {source: recent}
        return True

    def _rotate(self) -> None:
        try:
            if self.path.stat().st_size < MAX_BYTES:
                return
        except OSError:
            return
        for i in range(KEEP - 1, 0, -1):
            older = self.path.with_suffix(f".jsonl.{i}")
            newer = self.path.with_suffix(f".jsonl.{i - 1}") if i > 1 else self.path
            if newer.exists():
                os.replace(newer, older)

    def write(self, entry: dict, source: str, who: str) -> dict:
        record = {"ts": round(self._clock(), 3), "who": who, "from": source, **clean(entry)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._rotate()
        with open(self.path, "a", encoding="utf-8") as out:
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
        log.warning("приложение (%s, %s): %s — %s", who, record.get("where", "?"), record.get("name", ""),
                    record.get("message", ""))
        return record

    def recent(self, limit: int = 100) -> list[dict]:
        """Последние записи, новые первыми."""
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in reversed(lines[-limit:]):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out
