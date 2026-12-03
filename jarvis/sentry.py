"""Сторож: кто появился на камерах — и сказать владельцу.

Поводы посмотреть: событие движения с кадром (recorder.on_event) и срабатывание датчика присутствия Home
Assistant (камеры, привязанные к нему, делают кадр сразу). Дальше — локальный детектор (люди, животные,
транспорт), узнавание по фото (Мама, кот Лаки) и уведомление: только о людях и животных, одно и то же —
не чаще раза в 10 минут. Подписи («человек», «Мама») сохраняются у события — их видно в записях.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from pathlib import Path

from . import people as people_mod
from . import vision as vision_mod
from .recorder import Event

log = logging.getLogger(__name__)

STATIC_IOU = 0.6            # та же рамка — тот же предмет
STATIC_SEEN = 3             # столько раз на том же месте за сутки — стоит (машина у ворот), а не проезжает
STATIC_KEEP = 300
STRANGERS_KEEP = 400        # снимков незнакомцев храним — они не удаляются вместе со старыми записями
REPEAT_SEC = 600.0           # одно и то же («Мама на Улице») — не чаще
MAX_CROPS = 4


class Sentry:
    def __init__(self, vision: vision_mod.Vision, people: people_mod.People, recorder, cams, ask, send, publish,
                 state_file: Path, clock=time.time):
        self.vision, self.people, self.rec, self.cams = vision, people, recorder, cams
        self.ask, self.send, self.publish = ask, send, publish
        self.state_file = state_file
        self._clock = clock
        self._last: dict[tuple[str, str], float] = {}
        saved = {}
        with contextlib.suppress(OSError, ValueError):
            saved = json.loads(state_file.read_text())
        self.notify_unknown = bool(saved.get("notify_unknown", True))     # незнакомый человек
        self.notify_animals = bool(saved.get("notify_animals", True))     # кошка/собака без имени
        self.presence: dict[str, list[str]] = {k: list(v) for k, v in saved.get("presence", {}).items()
                                               if isinstance(v, list)}    # датчик → камеры
        self._presence_state: dict[str, str] = {}
        self._seen: dict[str, list[tuple[str, tuple, float]]] = {}       # камера → (вид, рамка, когда)
        self.strangers_dir = state_file.parent / "recordings" / "strangers"

    def settings(self) -> dict:
        return {"notify_unknown": self.notify_unknown, "notify_animals": self.notify_animals,
                "presence": self.presence, "available": self.vision.available}

    def configure(self, data: dict) -> dict:
        if "notify_unknown" in data:
            self.notify_unknown = bool(data["notify_unknown"])
        if "notify_animals" in data:
            self.notify_animals = bool(data["notify_animals"])
        if isinstance(data.get("presence"), dict):
            self.presence = {str(k): [str(c) for c in v][:8] for k, v in data["presence"].items()
                             if str(k).startswith("binary_sensor.") and isinstance(v, list) and v}
        with contextlib.suppress(OSError):
            self.state_file.write_text(json.dumps({"notify_unknown": self.notify_unknown,
                                                   "notify_animals": self.notify_animals,
                                                   "presence": self.presence}, ensure_ascii=False))
        return self.settings()

    # --- поводы посмотреть ----------------------------------------------------------------------------
    async def on_event(self, rec, ev) -> None:
        """Событие движения: кадр уже сохранён."""
        p = rec.dir / "events" / f"{ev.id}.jpg"
        with contextlib.suppress(OSError):
            await self.check(rec, ev, p.read_bytes())

    def on_state(self, entity_id: str, new_state: dict | None) -> None:
        """Любое изменение состояния в Home Assistant: датчик присутствия «появился кто-то» → кадр с камер."""
        if entity_id not in self.presence:
            return
        state = (new_state or {}).get("state", "")
        was = self._presence_state.get(entity_id)
        self._presence_state[entity_id] = state
        if state == "on" and was != "on":
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(self.presence_fired(entity_id))

    async def presence_fired(self, entity_id: str) -> None:
        for cid in self.presence.get(entity_id, []):
            try:
                src, jpg = await self.cams.snapshot(cid, who="датчик присутствия", timeout=10)
            except Exception as e:                  # камера выключена или не в сети — не беда
                log.info("датчик %s: кадр с %s не получен (%s)", entity_id, cid, e)
                continue
            rec = self.rec.cams.get(cid)
            if rec is None:                          # камера не пишется — событие без записи не сохраняем
                await self.check(None, None, jpg, camera_name=src.name, camera_id=cid)
                continue
            now = self._clock()
            ev = Event(f"{int(now)}-{secrets.token_hex(2)}", cid, now, now, 0.0, reason="датчик присутствия")
            with contextlib.suppress(OSError):
                (rec.dir / "events" / f"{ev.id}.jpg").write_bytes(jpg)
                ev.thumb = True
            rec.events.append(ev)
            self.rec._append(rec, ev)
            await self.check(rec, ev, jpg)

    async def scan(self, rec, ev, jpg: bytes) -> bool:
        """Ещё кадр идущего события: нашёлся человек или зверь — это и есть кадр события."""
        if not self.vision.available:
            return False
        found = [f for f in await self.vision.detect(jpg) if f.kind in vision_mod.LIVING]
        if not found:
            return False
        with contextlib.suppress(OSError):
            (rec.dir / "events" / f"{ev.id}.jpg").write_bytes(jpg)
            ev.thumb = True
        await self.check(rec, ev, jpg)
        return True

    # --- стоящее в кадре -------------------------------------------------------------------------------
    @staticmethod
    def _iou(a: tuple, b: tuple) -> float:
        ax, ay, aw, ah = a
        bx, by, bw, bh = b
        ix, iy = max(0, min(ax + aw, bx + bw) - max(ax, bx)), max(0, min(ay + ah, by + bh) - max(ay, by))
        inter = ix * iy
        union = aw * ah + bw * bh - inter
        return inter / union if union else 0.0

    def _moving(self, cid: str, found: list) -> list:
        """Без того, что стоит на месте: машина у ворот видна в каждом кадре — это не событие.
        Люди и звери не отсеиваются никогда."""
        now = self._clock()
        seen = [s for s in self._seen.get(cid, []) if now - s[2] < 86400]
        out = []
        for f in found:
            if f.kind not in vision_mod.LIVING:
                same = sum(1 for k, box, _ in seen if k == f.kind and self._iou(box, f.box) >= STATIC_IOU)
                seen.append((f.kind, f.box, now))
                if same >= STATIC_SEEN:
                    continue
            out.append(f)
        self._seen[cid] = seen[-STATIC_KEEP:]
        return out

    def _keep_stranger(self, cid: str, ev, jpg: bytes) -> None:
        """Незнакомый человек: кадр — в отдельную папку, она не чистится вместе с записями."""
        with contextlib.suppress(OSError):
            self.strangers_dir.mkdir(parents=True, exist_ok=True)
            eid = ev.id if ev is not None else f"{int(self._clock())}-{secrets.token_hex(2)}"
            (self.strangers_dir / f"{eid}_{cid}.jpg").write_bytes(jpg)
            files = sorted(self.strangers_dir.glob("*.jpg"))
            for old in files[:-STRANGERS_KEEP]:
                old.unlink(missing_ok=True)

    def strangers(self, since: float = 0) -> list[dict]:
        out = []
        for p in sorted(self.strangers_dir.glob("*.jpg"), reverse=True):
            eid, _, cid = p.stem.partition("_")
            with contextlib.suppress(OSError):
                ts = p.stat().st_mtime
                if ts >= since:
                    out.append({"id": eid, "camera": cid, "ts": ts, "file": p.name})
        return out

    def stranger_file(self, name: str) -> Path | None:
        p = self.strangers_dir / Path(name).name
        return p if p.suffix == ".jpg" and p.is_file() else None

    # --- кто там --------------------------------------------------------------------------------------
    async def check(self, rec, ev, jpg: bytes, camera_name: str = "", camera_id: str = "") -> list[str]:
        if not self.vision.available:
            return []
        found = self._moving(rec.id if rec else camera_id, await self.vision.detect(jpg))
        if not found:
            if ev is not None and ev.labels:           # стоящие машины из подписи — прочь
                ev.labels = []
                self.rec._append(rec, ev)
            return []
        living = [f for f in found if f.kind in vision_mod.LIVING][:MAX_CROPS]
        names: list[str | None] = [None] * len(living)
        if living and any(self.people.refs(f.kind) for f in living):
            crops = [(f.kind, await asyncio.to_thread(vision_mod.crop, jpg, f.box)) for f in living]
            try:
                names = await people_mod.identify(self.people, crops, self.ask)
            except Exception as e:
                log.warning("узнавание: %s", e)
        who = [n for n in names if n]
        labels = vision_mod.summary(found)
        name, cid = (rec.name, rec.id) if rec else (camera_name, camera_id)
        if ev is not None:
            ev.labels, ev.who = labels, who
            self.rec._append(rec, ev)
        if any(f.kind == "person" and not n for f, n in zip(living, names)):
            self._keep_stranger(cid, ev, jpg)
        mentions = self._mentions(living, names)
        self.publish({"type": "camera_detect", "camera": cid, "name": name, "labels": labels, "who": who,
                      "event": ev.public() if ev is not None else None})
        fresh = [m for m in mentions if self._clock() - self._last.get((cid, m), 0) >= REPEAT_SEC]
        for m in mentions:
            self._last[(cid, m)] = self._clock()
        if fresh:
            with contextlib.suppress(Exception):
                await self.send(f"📹 {name}: {', '.join(fresh)}")
        return mentions

    def _mentions(self, living: list, names: list[str | None]) -> list[str]:
        """О ком сказать: знакомые (если про них уведомлять), незнакомые люди, безымянные животные."""
        by_name = {p.name: p for p in self.people.items.values()}
        out: list[str] = []
        for f, n in zip(living, names):
            if n:
                if by_name.get(n) and by_name[n].notify:
                    out.append(n if by_name[n].kind == "person" else f"{people_mod.KINDS[by_name[n].kind]} {n}")
            elif f.kind == "person":
                if self.notify_unknown:
                    out.append("незнакомый человек")
            elif self.notify_animals:
                out.append(f.label)
        return list(dict.fromkeys(out))
