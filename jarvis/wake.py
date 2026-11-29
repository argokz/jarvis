"""Слова активации по распознанному тексту: «Джарвис, включи свет».

Клиент присылает каждую услышанную фразу, ядро распознаёт её своим STT и отвечает, только если в
ней есть обращение. Фразы задаются в `JARVIS_WAKE_WORDS` — обучать модель под новое слово не нужно.
"""
from __future__ import annotations

import re

DEFAULT = ("джарвис",)
# Слова перед обращением, которые в команду не входят: «эй, Джарвис», «слушай, Джарвис».
FILLER = frozenset({"эй", "хей", "ок", "окей", "слушай", "послушай", "привет", "ну", "а", "и", "hey", "ok", "okay"})
MAX_BEFORE = 2  # «скажи, Джарвис, который час» — обращение; имя в середине длинной чужой фразы — нет
# «Включи кондиционер на двадцать два градуса, Джарвис» — обращение; длинная фраза из телевизора или
# разговора, которая лишь кончается на имя («…и тогда Джарвис»), — нет.
MAX_AT_END = 7
_TRIM = " \t\n,.!?…:;—–-«»\"'"


def distance(a: str, b: str) -> int:
    """Расстояние Левенштейна: сколько букв заменить, вставить или убрать."""
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


_LATIN = {"a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж",
          "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т",
          "u": "у", "v": "в", "w": "в", "x": "кс", "y": "и", "z": "з"}
_DEVOICE = {"б": "п", "в": "ф", "г": "к", "д": "т", "ж": "ш", "з": "с"}


def norm(word: str) -> str:
    """Слово так, как оно звучит: распознавание пишет «Клод» как «Клот», «Клотт», «Clod» и даже «Кloт»."""
    w = "".join(_LATIN.get(c, c) for c in word.lower().replace("ё", "е"))
    w = re.sub(r"(.)\1+", r"\1", w)                      # «клотт» → «клот»
    return w[:-1] + _DEVOICE.get(w[-1], w[-1]) if w else w  # на конце слова звонкая звучит глухо


def close(word: str, target: str) -> bool:
    """Длинное имя сравнивается с допуском («Жарвис», «Джервис»), короткое — только по звучанию.

    У слова короче пяти букв в одной букве от него слишком много обычных слов: «клод» — «код», «кот».
    """
    a, b = norm(word), norm(target)
    return distance(a, b) <= (0 if len(b) < 5 else 1 if len(b) < 7 else 2)


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower().replace("ё", "е"))


def parse(raw: str) -> list[str]:
    return [p.strip() for p in raw.replace(";", ",").split(",") if words(p)]


# «Клод, хватит» во время ответа: остановить и замолчать, нового вопроса нет
STOP = frozenset({"хватит", "стоп", "замолчи", "замолчите", "помолчи", "тихо", "тише", "достаточно", "остановись",
                  "перестань", "прекрати", "отмена", "отбой", "stop"})


def is_stop(command: str) -> bool:
    """Команда — «хватит»: по первому слову (за ним в записи может идти эхо ответа)."""
    first = words(command)[:1]
    return bool(first) and first[0] in STOP


class WakeWords:
    def __init__(self, phrases=DEFAULT):
        self.phrases = [p.strip() for p in phrases if words(p)]
        self._tokens = [words(p) for p in self.phrases]

    def match(self, text: str) -> str | None:
        """None — к ассистенту не обращались; "" — только позвали; иначе — команда без обращения."""
        found = [(m.group().lower().replace("ё", "е"), m.start(), m.end()) for m in re.finditer(r"\w+", text)]
        for i in range(len(found)):
            for phrase in self._tokens:
                part = found[i:i + len(phrase)]
                if len(part) != len(phrase) or not all(close(w[0], p) for w, p in zip(part, phrase)):
                    continue
                before = [w for w in found[:i] if w[0] not in FILLER]
                head = text[before[0][1]:found[i][1]].strip(_TRIM) if before else ""
                tail = text[part[-1][2]:].lstrip(_TRIM).rstrip()
                if not re.search(r"\w", tail):
                    # «включи свет, Джарвис» или просто «Джарвис»
                    return head if len(before) <= MAX_AT_END else None
                if len(before) <= MAX_BEFORE:
                    return f"{head} {tail}".strip()
        return None

    def _hits(self, found: list) -> list[tuple[int, int]]:
        """(с какого слова, сколько слов) — все места, где звучит обращение."""
        return [(i, len(phrase)) for i in range(len(found)) for phrase in self._tokens
                if len(found[i:i + len(phrase)]) == len(phrase)
                and all(close(w[0], p) for w, p in zip(found[i:i + len(phrase)], phrase))]

    def mentions(self, text: str) -> bool:
        """Есть ли имя где угодно в тексте."""
        return bool(self._hits([(m.group().lower().replace("ё", "е"), m.start(), m.end())
                                for m in re.finditer(r"\w+", text)]))

    def barge(self, heard: str, said: str) -> str | None:
        """Фраза, записанная, пока звучал ответ: в ней и эхо ответа, и, может быть, обращение.

        None — не обращались (или имя есть в самом ответе: его эхо от обращения не отличить);
        иначе — то, что сказано после последнего имени («» — только позвали).
        """
        if self.mentions(said):
            return None
        found = [(m.group().lower().replace("ё", "е"), m.start(), m.end()) for m in re.finditer(r"\w+", heard)]
        hits = self._hits(found)
        if not hits:
            return None
        i, n = hits[-1]
        return heard[found[i + n - 1][2]:].lstrip(_TRIM).rstrip()

