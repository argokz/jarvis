"""Поиск по смыслу и ключевым словам в Obsidian-vault: Okapi BM25 с русской и английской морфологией.

В отличие от точного Grep, находит словоформы («фильтры осмоса» ↔ «фильтр для осмоса», «поездка в Алмату» ↔
«поездку Алматы»), повышает вес заголовков и названий файлов и возвращает лучшие фрагменты текста.
Индекс кэшируется по `(mtime_ns, size)` заметок и пересчитывается за миллисекунды только при правке файлов.
"""
from __future__ import annotations

import contextlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = frozenset({".obsidian", ".git", ".claude", ".trash"})
WORD_RE = re.compile(r"[a-zа-яё0-9]{2,}", re.IGNORECASE)

# Частые русские и английские окончания (срезаем от длинных к коротким, оставляя основу >= 3 букв)
RU_SUFFIXES = (
    "иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими", "ееся", "ать", "ять", "ить", "уть", "ешь",
    "ете", "ите", "ишь", "ают", "яют", "ила", "или", "ило", "ала", "али", "ало", "ова", "ева",
    "ов", "ев", "ей", "ам", "ям", "ах", "ях", "ом", "ем", "ой", "ий", "ый", "ая", "яя", "ое", "ее", "ые", "ие",
    "ую", "юю", "ью", "ия", "ии", "ию", "ас", "яс", "ла", "ли", "ло",
    "а", "я", "о", "е", "ы", "и", "у", "ю", "ь",
)
EN_SUFFIXES = ("ingly", "edly", "ings", "ing", "ies", "ied", "ers", "ed", "es", "er", "ly", "s")
STOP_WORDS = frozenset({
    "и", "в", "во", "на", "по", "из", "за", "от", "до", "для", "про", "при", "над", "под", "без", "через",
    "не", "ни", "но", "да", "или", "ли", "же", "бы", "то", "что", "как", "где", "когда", "кто", "это", "все",
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were",
})


def stem(word: str) -> str:
    """Лёгкая нормализация слова (RU + EN) без внешних словарей."""
    w = word.lower().replace("ё", "е")
    if len(w) <= 3:
        return w
    if "а" <= w[0] <= "я":
        for suf in RU_SUFFIXES:
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                return w[:-len(suf)]
        return w
    if "a" <= w[0] <= "z":
        for suf in EN_SUFFIXES:
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                if suf in ("ies", "ied"):
                    return w[:-3] + "y"
                return w[:-len(suf)]
    return w


def tokenize(text: str) -> list[str]:
    out = []
    for raw in WORD_RE.findall(text):
        low = raw.lower().replace("ё", "е")
        if low in STOP_WORDS:
            continue
        out.append(stem(low))
    return out


@dataclass(frozen=True)
class DocEntry:
    rel: str
    title: str
    text: str
    tf: Counter[str]
    length: int


@dataclass(frozen=True)
class Hit:
    path: str
    title: str
    score: float
    snippet: str


_CACHE: dict[Path, tuple[tuple[tuple[str, int, int], ...], list[DocEntry], Counter[str], float]] = {}


def _iter_notes(vault: Path) -> list[tuple[Path, str, int, int]]:
    items: list[tuple[Path, str, int, int]] = []
    if not vault.is_dir():
        return items
    for path in sorted(vault.rglob("*.md")):
        with contextlib.suppress(OSError, ValueError):
            rel_parts = path.relative_to(vault).parts
            if any(p in SKIP_DIRS or p.startswith(".") for p in rel_parts):
                continue
            if path.name.startswith("_"):
                continue
            st = path.stat()
            items.append((path, "/".join(rel_parts), st.st_mtime_ns, st.st_size))
    return items


def _extract_title(rel: str, text: str) -> str:
    for line in text.splitlines()[:25]:
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()[:120]
    return Path(rel).stem


def _index(vault: Path) -> tuple[list[DocEntry], Counter[str], float]:
    vault = vault.resolve()
    files = _iter_notes(vault)
    sig = tuple((rel, mtime, size) for _, rel, mtime, size in files)
    cached = _CACHE.get(vault)
    if cached is not None and cached[0] == sig:
        return cached[1], cached[2], cached[3]

    docs: list[DocEntry] = []
    df: Counter[str] = Counter()
    total_len = 0
    for path, rel, _, _ in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        title = _extract_title(rel, text)
        headings = " ".join(
            line.lstrip("#").strip() for line in text.splitlines() if line.lstrip().startswith("#")
        )
        # Заголовок, имя файла и подзаголовки весят втрое больше обычного текста
        boosted = f"{Path(rel).stem} {title} {headings} " * 3
        tokens = tokenize(boosted + text)
        if not tokens:
            continue
        tf = Counter(tokens)
        for term in tf:
            df[term] += 1
        total_len += len(tokens)
        docs.append(DocEntry(rel=rel, title=title, text=text, tf=tf, length=len(tokens)))

    avg_dl = (total_len / len(docs)) if docs else 1.0
    _CACHE[vault] = (sig, docs, df, avg_dl)
    return docs, df, avg_dl


def _best_snippet(text: str, q_terms: set[str], max_chars: int = 240) -> str:
    """Выбирает наиболее релевантный абзац или пару строк заметки."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and ln.strip() != "---"]
    if not lines:
        return ""
    best_idx, best_hits = 0, -1
    for i, ln in enumerate(lines):
        hits = len(set(tokenize(ln)) & q_terms)
        if hits > best_hits:
            best_hits, best_idx = hits, i
    window = " ".join(lines[best_idx: best_idx + 2])
    return (window[: max_chars - 1].rstrip() + "…") if len(window) > max_chars else window


def search_vault(vault: Path, query: str, limit: int = 8, folder: str = "") -> list[Hit]:
    """Ранжированный BM25-поиск по заметкам vault. Возвращает до limit лучших совпадений."""
    q_tokens = tokenize(query or "")
    if not q_tokens:
        return []
    docs, df, avg_dl = _index(vault)
    if not docs:
        return []
    prefix = folder.strip().strip("/") + "/" if folder.strip() else ""
    n_docs = len(docs)
    q_unique = list(dict.fromkeys(q_tokens))
    q_set = set(q_unique)

    k1, b = 1.5, 0.75
    scored: list[Hit] = []
    for doc in docs:
        if prefix and not doc.rel.startswith(prefix):
            continue
        score = 0.0
        for term in q_unique:
            freq = doc.tf.get(term, 0)
            if not freq:
                continue
            doc_freq = df.get(term, 0)
            idf = math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
            denom = freq + k1 * (1.0 - b + b * doc.length / avg_dl)
            score += idf * (freq * (k1 + 1.0)) / denom
        if score > 0:
            scored.append(Hit(
                path=doc.rel,
                title=doc.title,
                score=round(score, 3),
                snippet=_best_snippet(doc.text, q_set),
            ))

    scored.sort(key=lambda h: (-h.score, h.path))
    return scored[: max(1, min(limit, 30))]


def format_hits(hits: list[Hit]) -> str:
    if not hits:
        return "В заметках vault по этому запросу ничего не найдено."
    return "\n\n".join(
        f"{i}. {h.path} — «{h.title}» (вес {h.score:g})\n   {h.snippet}"
        for i, h in enumerate(hits, 1)
    )
