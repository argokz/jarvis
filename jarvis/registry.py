"""Реестр проектов: одна заметка с YAML-frontmatter в 10_Projects = один проект."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import frontmatter

TEMPLATE = Path(__file__).parent / "vault_template"
PROJECTS = "10_Projects"
# Кэш разобранных заметок по файлам: реестр читается на каждом ходе голоса, агента и экрана «Функции».
# Свежую запись (младше 50 мс) дополнительно сверяем по байтам: на Linux шаг mtime у tmpfs/ext4 — 1–4 мс.
_FILE_CACHE: dict[Path, tuple[int, int, bytes | None, dict]] = {}
_RECENT_NS = 50_000_000


def ensure_vault(vault: Path) -> None:
    """Создаёт структуру vault и недостающие служебные файлы. Существующее не трогает."""
    for src in TEMPLATE.rglob("*"):
        dst = vault / src.relative_to(TEMPLATE)
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        elif not dst.exists() and src.name != ".gitkeep":
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst)


def _parse_project(path: Path, raw: bytes) -> dict:
    try:
        post = frontmatter.loads(raw.decode("utf-8"))
    except Exception as e:  # битый YAML не должен ронять ядро
        return {"id": path.stem, "status": "error", "error": f"frontmatter: {e}",
                "_file": f"{PROJECTS}/{path.name}", "_open_tasks": 0}
    meta = {k: (v if isinstance(v, (str, int, float, bool, list, dict)) else str(v)) for k, v in post.metadata.items()}
    meta.setdefault("id", path.stem)
    meta.setdefault("status", "active")
    meta["_file"] = f"{PROJECTS}/{path.name}"
    meta["_open_tasks"] = sum(1 for line in post.content.splitlines() if line.lstrip().startswith("- [ ]"))
    return meta


def load_projects(vault: Path) -> list[dict]:
    """Читает frontmatter всех проектов. Файлы с именем на «_» — шаблоны, пропускаются."""
    out = []
    now_ns = time.time_ns()
    seen: set[Path] = set()
    for path in sorted((vault / PROJECTS).glob("*.md")):
        if path.name.startswith("_"):
            continue
        key = path.resolve()
        seen.add(key)
        try:
            st = path.stat()
        except OSError:
            continue
        cached = _FILE_CACHE.get(key)
        recent = now_ns - st.st_mtime_ns < _RECENT_NS
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size and not recent:
            out.append(dict(cached[3]))
            continue
        try:
            raw = path.read_bytes()
        except OSError as e:
            out.append({"id": path.stem, "status": "error", "error": f"frontmatter: {e}",
                        "_file": f"{PROJECTS}/{path.name}", "_open_tasks": 0})
            continue
        if cached and cached[2] == raw:
            _FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, raw if recent else None, cached[3])
            out.append(dict(cached[3]))
            continue
        meta = _parse_project(path, raw)
        _FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, raw if recent else None, meta)
        out.append(dict(meta))
    if len(_FILE_CACHE) > 256:
        for k in list(_FILE_CACHE):
            if k not in seen:
                _FILE_CACHE.pop(k, None)
    return out


def summary(projects: list[dict]) -> str:
    """Компактная сводка для системного промпта (стабильна, пока не меняются заметки)."""
    if not projects:
        return "Проектов в реестре пока нет."
    lines = []
    for p in projects:
        stack = ", ".join(p.get("stack") or []) or "—"
        flags = " [SENSITIVE]" if p.get("sensitive") else ""
        lines.append(
            f"- {p['id']}{flags}: status={p['status']}; stack={stack}; "
            f"открытых задач={p.get('_open_tasks', 0)}; last_touched={p.get('last_touched', '—')}; файл={p['_file']}"
        )
    return "\n".join(lines)


def details(projects: list[dict], flt: str = "") -> str:
    flt = flt.strip().lower()
    hit = [p for p in projects if not flt or flt in str(p["id"]).lower() or flt == str(p["status"]).lower()]
    if not hit:
        return f"Ничего не найдено по фильтру «{flt}»."
    return "\n\n".join("\n".join(f"{k}: {v}" for k, v in p.items()) for p in hit)
