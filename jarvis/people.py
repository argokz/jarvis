"""Кого узнавать на камерах: Мама, Папа, кот Лаки, кот Смоки — по 3–5 фото, которые владелец добавил в приложении.

Сначала локальный детектор (vision.py) находит в кадре человека, кошку, собаку — бесплатно. Только тогда дешёвая
модель сравнивает вырезанные фигуры с фото того же вида и говорит, кто это. Фото лежат в data/people (600),
наружу — только по ключу на 15 минут. Лица семьи — с их согласия; удалить человека — удалить и фото.
"""
from __future__ import annotations

import base64
import contextlib
import json
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

KINDS = {"person": "человек", "cat": "кошка", "dog": "собака"}
MAX_PHOTOS = 6
REFS_PER_NAME = 2                    # в запрос — по 2 фото на каждого: дёшево и хватает


@dataclass
class Person:
    id: str
    name: str
    kind: str = "person"
    notify: bool = True              # уведомлять, когда появился
    photos: list[str] = field(default_factory=list)

    def public(self) -> dict:
        return asdict(self)


def decode_image(data: str) -> bytes:
    """«data:image/jpeg;base64,…» или чистый base64 → байты JPEG/PNG; иначе ошибка."""
    raw = base64.b64decode(data.split(",", 1)[-1], validate=False)
    if not (raw.startswith(b"\xff\xd8") or raw.startswith(b"\x89PNG")):
        raise ValueError("нужна фотография JPEG или PNG")
    if len(raw) > 8_000_000:
        raise ValueError("фото больше 8 МБ")
    return raw


def shrink(raw: bytes, side: int = 512) -> bytes:
    """Фото → JPEG не больше side по длинной стороне (меньше места и дешевле для модели)."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("не получилось открыть фото")
    k = side / max(img.shape[:2])
    if k < 1:
        img = cv2.resize(img, (int(img.shape[1] * k), int(img.shape[0] * k)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise ValueError("не получилось сохранить фото")
    return buf.tobytes()


class People:
    def __init__(self, root: Path):
        self.root = root
        self.items: dict[str, Person] = {}
        with contextlib.suppress(OSError, ValueError, TypeError):
            for d in json.loads((root / "index.json").read_text()):
                p = Person(**d)
                self.items[p.id] = p

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        tmp = self.root / "index.tmp"
        tmp.write_text(json.dumps([p.public() for p in self.items.values()], ensure_ascii=False))
        tmp.chmod(0o600)
        tmp.replace(self.root / "index.json")

    def listing(self) -> list[dict]:
        return [p.public() for p in self.items.values()]

    def add(self, name: str, kind: str, notify: bool = True) -> Person:
        name = " ".join(str(name).split())[:30]
        if not name:
            raise ValueError("как зовут: «Мама», «Лаки»")
        if kind not in KINDS:
            raise ValueError("кто это: человек, кошка или собака")
        if any(p.name.lower() == name.lower() for p in self.items.values()):
            raise ValueError(f"«{name}» уже есть")
        p = Person(f"p{secrets.token_hex(4)}", name, kind, notify)
        self.items[p.id] = p
        self._save()
        return p

    def update(self, pid: str, **changes) -> Person:
        p = self.items[pid]
        if "notify" in changes:
            p.notify = bool(changes["notify"])
        if changes.get("name"):
            p.name = " ".join(str(changes["name"]).split())[:30]
        self._save()
        return p

    def remove(self, pid: str) -> bool:
        p = self.items.pop(pid, None)
        if not p:
            return False
        for f in p.photos:
            (self.root / pid / f).unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            (self.root / pid).rmdir()
        self._save()
        return True

    def add_photo(self, pid: str, raw: bytes) -> Person:
        p = self.items[pid]
        if len(p.photos) >= MAX_PHOTOS:
            raise ValueError(f"не больше {MAX_PHOTOS} фото — удалите лишнее")
        d = self.root / pid
        d.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time())}-{secrets.token_hex(2)}.jpg"
        (d / name).write_bytes(shrink(raw))
        (d / name).chmod(0o600)
        p.photos.append(name)
        self._save()
        return p

    def remove_photo(self, pid: str, name: str) -> Person:
        p = self.items[pid]
        if name in p.photos:
            p.photos.remove(name)
            (self.root / pid / name).unlink(missing_ok=True)
            self._save()
        return p

    def photo(self, pid: str, name: str) -> Path | None:
        p = self.items.get(pid)
        if not p or name not in p.photos or not re.fullmatch(r"\d+-[0-9a-f]{4}\.jpg", name):
            return None
        f = self.root / pid / name
        return f if f.is_file() else None

    def refs(self, kind: str) -> list[tuple[Person, list[bytes]]]:
        out = []
        for p in self.items.values():
            if p.kind == kind and p.photos:
                imgs = []
                for f in p.photos[:REFS_PER_NAME]:
                    with contextlib.suppress(OSError):
                        imgs.append((self.root / p.id / f).read_bytes())
                if imgs:
                    out.append((p, imgs))
        return out


PROMPT = (
    "Это кадры с домашней камеры. Выше — эталонные фото знакомых: подпись — имя. Ниже — фрагменты кадра "
    "с найденными {kinds}. Для каждого фрагмента скажи, кто это из знакомых, только если уверен (лицо, окрас, "
    "приметы совпадают); иначе — null. Ответь строго JSON-списком без пояснений: "
    '[{{"n": 1, "who": "Имя или null"}}, …]'
)


async def identify(people: People, crops: list[tuple[str, bytes]], ask) -> list[str | None]:
    """crops — [(вид, JPEG)]; ask(content) → текст. Возвращает имя или None для каждого фрагмента."""
    kinds = {k for k, _ in crops if people.refs(k)}
    if not kinds:
        return [None] * len(crops)
    content: list[dict] = []
    for kind in sorted(kinds):
        for p, imgs in people.refs(kind):
            for img in imgs:
                content += [{"type": "text", "text": f"Эталон: {p.name} ({KINDS[kind]})"}, _img(img)]
    for n, (kind, jpg) in enumerate(crops, 1):
        content += [{"type": "text", "text": f"Фрагмент {n} ({KINDS.get(kind, kind)})"}, _img(jpg)]
    content.append({"type": "text", "text": PROMPT.format(kinds=", ".join(KINDS[k] for k in sorted(kinds)))})
    text = await ask(content)
    names = {p.name.lower(): p.name for p in people.items.values()}
    out: list[str | None] = [None] * len(crops)
    with contextlib.suppress(ValueError, TypeError, AttributeError):
        m = re.search(r"\[.*\]", text, re.S)
        for item in json.loads(m.group(0) if m else "[]"):
            n, who = int(item.get("n", 0)), item.get("who")
            if 1 <= n <= len(crops) and isinstance(who, str) and who.lower() in names:
                out[n - 1] = names[who.lower()]
    return out


def _img(jpg: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(jpg).decode()}}
