"""Сессия агента: цена хода и когда разговор начинается с чистого листа."""
import asyncio
import sqlite3
import time
from dataclasses import replace

from jarvis.agent import Brain, Reply
from jarvis.config import Settings
from jarvis.store import Store

OFF = dict(hass_url="", hass_token="", notion_token="", notion_parent="", github_token="", open_roots=(),
           pc_control=False, screen=False)


def make(tmp_path, totals, **kw):
    """Агент с подменённым ходом: каждый ход возвращает очередной итог сессии, как это делает Agent SDK."""
    s = replace(Settings(), vault=(tmp_path / "vault").resolve(), db=tmp_path / "j.db", **{**OFF, **kw})
    b, calls, left = Brain(s, Store(s.db)), [], list(totals)

    async def run(user_id, text, channel, resume, recap=""):
        calls.append({"resume": resume, "recap": recap})
        total = left.pop(0)
        if isinstance(total, Exception):
            raise total
        if isinstance(total, Reply):
            return total
        return Reply("ок", "new" if resume is None else resume, total)

    b._run = run
    return b, calls


def age(b: Brain, seconds: float) -> None:
    b.store.db.execute("UPDATE sessions SET updated_at = updated_at - ?", (seconds,))


def ask(b: Brain, text: str = "привет") -> Reply:
    return asyncio.run(b.ask("owner", text, "api"))


def test_turn_cost_is_the_difference_between_session_totals(tmp_path):
    b, calls = make(tmp_path, [0.03, 0.05, 0.057])
    assert [ask(b).cost_usd for _ in range(3)] == [0.03, 0.02, 0.007]
    assert [c["resume"] for c in calls] == [None, "new", "new"]
    assert b.store.session("owner")[2] == 0.057                       # в базе — итог сессии
    costs = [e["payload"] for e in b.store.recent() if e["kind"] == "assistant"]
    assert '"cost_usd": 0.007' in costs[0] and '"cost_usd": 0.02' in costs[1]


def test_total_smaller_than_before_is_taken_as_the_turn_cost(tmp_path):
    b, _ = make(tmp_path, [0.05, 0.01])  # итог не продолжился — считаем его ценой хода, а не уходим в минус
    assert [ask(b).cost_usd for _ in range(2)] == [0.05, 0.01]


def test_long_pause_starts_a_new_session_with_a_recap(tmp_path):
    b, calls = make(tmp_path, [0.03, 0.06, 0.03])
    ask(b, "запиши идею про теплицу")
    age(b, 10 * 60)
    ask(b, "и ещё одну")                                   # пауза меньше порога — сессия та же, справки нет
    assert calls[1] == {"resume": "new", "recap": ""}
    age(b, 31 * 60)
    r = ask(b, "что я записывал?")
    assert calls[2]["resume"] is None and r.cost_usd == 0.03   # новая сессия: цена не вычитается из старого итога
    assert calls[2]["recap"].splitlines() == ["Пользователь: запиши идею про теплицу", "Ты: ок",
                                               "Пользователь: и ещё одну", "Ты: ок"]


def test_recap_skips_old_talk_and_is_absent_after_explicit_new(tmp_path):
    b, calls = make(tmp_path, [0.03, 0.03, 0.03, 0.03])
    ask(b, "старое")
    b.store.db.execute("UPDATE journal SET ts = ts - 7 * 3600")
    age(b, 7 * 3600)
    ask(b, "новое")
    assert calls[1] == {"resume": None, "recap": ""}       # вчерашнее не пересказываем
    b.new_session("owner")
    ask(b, "с нуля")
    assert calls[2] == {"resume": None, "recap": ""}       # «новый разговор» — без справки о прошлом
    age(b, 31 * 60)
    ask(b, "x" * 1000 + "  \n хвост")
    assert all(len(line) <= 320 for line in calls[3]["recap"].splitlines())


def test_idle_reset_can_be_switched_off(tmp_path):
    b, calls = make(tmp_path, [0.03, 0.06], session_idle=0)
    ask(b); age(b, 86400); ask(b)
    assert calls[1]["resume"] == "new"


def test_lost_session_restarts_and_cost_is_not_subtracted(tmp_path):
    lost = "No conversation found with session ID: new"
    b, calls = make(tmp_path, [0.2, RuntimeError(lost), 0.03, Reply(f"Не получилось: {lost}", "new", 0, True), 0.04])
    ask(b)
    r = ask(b)
    assert [c["resume"] for c in calls] == [None, "new", None] and r.cost_usd == 0.03 and not r.is_error
    r = ask(b)                                             # Claude Code вернул ошибку результатом, а не исключением
    assert [c["resume"] for c in calls][3:] == ["new", None] and r.text == "ок" and not r.is_error


def test_other_failures_are_not_repeated(tmp_path):
    """Ход мог уже записать заметку или включить свет: повтор сделал бы это дважды и стоил бы вдвое."""
    b, calls = make(tmp_path, [0.2, RuntimeError("API Error: overloaded")])
    ask(b)
    r = ask(b)
    assert [c["resume"] for c in calls] == [None, "new"] and r.is_error and "overloaded" in r.text
    assert b.store.session("owner")[0] == "new"            # сессия цела — следующий ход её продолжит


def test_old_database_gets_the_cost_column(tmp_path):
    db = sqlite3.connect(tmp_path / "j.db")
    db.execute("CREATE TABLE sessions(user_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, updated_at REAL NOT NULL)")
    db.execute("INSERT INTO sessions VALUES('owner', 'abc', ?)", (time.time(),))
    db.commit(); db.close()
    s = Store(tmp_path / "j.db")
    assert s.session("owner")[0] == "abc" and s.session("owner")[2] == 0
    s.set_session("owner", "abc", 0.4)
    assert s.get_session("owner") == "abc" and s.session("owner")[2] == 0.4
    Store(tmp_path / "j.db")                               # повторное открытие не падает


def test_stuck_turn_is_stopped_and_frees_the_queue(tmp_path):
    """Зависший ход не держит голос, Telegram и чат: через предел он останавливается с понятным ответом."""
    b, _ = make(tmp_path, [], agent_turn_timeout=0.05)
    hang = asyncio.Event()

    async def run(*a):
        await hang.wait()

    b._run = run

    async def two():
        first = asyncio.create_task(b.ask("owner", "долгое"))
        await asyncio.sleep(0)
        assert b.busy("owner")
        return await first, b.busy("owner")

    r, still = asyncio.run(two())
    assert r.is_error and "остановил" in r.text and not still


def test_daily_cap_stops_the_agent_and_the_router(tmp_path):
    """Цикл, который часами гоняет модель, упирается в дневной потолок: ни агент, ни быстрая модель не идут."""
    from jarvis import pricing
    from jarvis.notify import Notifier
    from jarvis.router import VoiceRouter
    b, calls = make(tmp_path, [0.03], daily_budget_usd=0.5)
    b.store.log("owner", "api", "assistant", payload={"cost_usd": 0.3, "text": "вчера"}, ts=time.time() - 86400)
    b.store.log("owner", "voice", "assistant", payload={"cost_usd": 0.49, "text": "сегодня"})
    assert ask(b).text == "ок"                                      # 0.49 < 0.5 — ещё можно
    b.store.log("owner", "api", "assistant", payload={"cost_usd": 0.03, "text": "ок"})
    r = ask(b)
    assert r.is_error and "потолок" in r.text and len(calls) == 1   # модель не вызывалась
    router = VoiceRouter(b.s, b, b.store, Notifier(), client=object())  # клиент тронуть нельзя
    said = asyncio.run(_collect(router.respond("owner", "который час")))
    assert said.startswith("Дневной потолок расходов исчерпан")
    assert pricing.over_daily(b.store, 0) is None                    # 0 — без потолка


async def _collect(gen):
    return "".join([x async for x in gen])


def test_brain_cancel_stops_in_flight_turn_cleanly(tmp_path):
    b, _ = make(tmp_path, [])
    events = []
    b.stream = events.append
    started = asyncio.Event()

    async def slow(*a):
        started.set()
        await asyncio.sleep(10)

    b._run = slow

    async def scenario():
        assert b.cancel("owner") is False
        task = asyncio.create_task(b.ask("owner", "долгий запрос", "app"))
        await started.wait()
        assert b.cancel("owner") is True
        return await task

    reply = asyncio.run(scenario())
    assert reply.text == "Остановлено." and not reply.is_error
    assert [e["phase"] for e in events] == ["start", "done"]


def test_brain_run_streams_deltas_and_survives_result_error(tmp_path, monkeypatch):
    from claude_agent_sdk import ResultError, ResultMessage
    from claude_agent_sdk.types import StreamEvent

    import jarvis.agent as agent_mod

    s = replace(Settings(), vault=(tmp_path / "vault").resolve(), db=tmp_path / "j.db", **OFF)
    b = Brain(s, Store(s.db))
    events = []
    b.stream = events.append

    async def fake_query(prompt, options):
        [m async for m in prompt]
        assert options.include_partial_messages is True
        yield StreamEvent(uuid="1", session_id="s1", event={"type": "message_start"}, parent_tool_use_id=None)
        yield StreamEvent(
            uuid="2", session_id="s1",
            event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Привет!"}},
            parent_tool_use_id=None,
        )
        yield ResultMessage(
            subtype="error_max_budget_usd", duration_ms=10, duration_api_ms=10,
            is_error=True, num_turns=2, session_id="s1", total_cost_usd=0.12, result=None,
        )
        raise ResultError("budget exceeded", {"type": "result"}, exit_code=1)

    monkeypatch.setattr(agent_mod, "query", fake_query)
    r = asyncio.run(b.ask("owner", "проверка", "app"))
    assert r.is_error and r.cost_usd == 0.12
    assert any(e.get("phase") == "delta" and e.get("text") == "Привет!" for e in events)
    assert b.store.messages("owner") == [{"id": 1, "ts": b.store.messages("owner")[0]["ts"], "channel": "app", "role": "user", "text": "проверка"}]
