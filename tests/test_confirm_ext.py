"""Расширение подтверждений: ссылка на объект, круг отвечающих и id сразу после регистрации."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from jarvis.confirm import Confirmations
from jarvis.events import EventBus
from jarvis.notify import Notifier
from jarvis.store import Store


class Recorder(Notifier):
    """Старая подпись confirm(): так её подменяют в других тестах — вызов без buttons обязан работать."""

    def __init__(self, log):
        super().__init__()
        self.log, self.calls = log, []

    async def confirm(self, cid, title, details, **kw):
        self.log.append(("notify", cid))
        self.calls.append((cid, title, kw))


class OldRecorder(Notifier):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def confirm(self, cid, title, details):
        self.calls.append(cid)


@pytest.fixture
def made(tmp_path):
    log = []
    bus, note = EventBus(), Recorder(log)
    return Confirmations(bus, note, Store(tmp_path / "j.db")), bus, note, log


async def started(c, **kw):
    task = asyncio.create_task(c.ask("Отправить коммит?", "3 файла", timeout=5, channel="code-agent", **kw))
    await asyncio.sleep(0.01)
    return task


async def test_on_created_gets_the_id_before_notify(made):
    c, _, note, log = made
    task = await started(c, on_created=lambda cid: log.append(("created", cid, cid in c.items)))
    cid = c.pending()[0]["id"]
    assert log == [("created", cid, True), ("notify", cid)]
    assert c.resolve(cid, True, by="app") and await task is True


async def test_link_and_approvers_are_public_only_when_set(made):
    c, bus, _, _ = made
    q = bus.subscribe()
    plain = await started(c)
    ev = await q.get()
    assert "link" not in ev and "approvers" not in ev
    assert "link" not in c.pending()[0] and "approvers" not in c.pending()[0]

    linked = await started(c, link={"run": "r1"}, approvers={"app"})
    ev = await q.get()
    assert ev["link"] == {"run": "r1"} and ev["approvers"] == ["app"]
    item = c.get(ev["id"])
    assert item.approvers == frozenset({"app"}) and item.public()["link"] == {"run": "r1"}
    assert c.get("nope") is None
    for t in (plain, linked):
        t.cancel()
    await asyncio.gather(plain, linked, return_exceptions=True)


async def test_telegram_cannot_answer_an_app_only_question(made):
    c, _, note, _ = made
    task = await started(c, approvers={"app"})
    cid = c.pending()[0]["id"]
    assert c.resolve(cid, True, by="telegram") is False
    assert not task.done() and c.get(cid) is not None             # вопрос всё ещё ждёт ответа
    assert note.calls[0][2] == {"buttons": False}                 # кнопок в Telegram не было
    assert c.resolve(cid, True, by="app") is True and await task is True


async def test_telegram_buttons_when_telegram_may_answer(made):
    c, _, note, _ = made
    task = await started(c, approvers={"app", "telegram"})
    cid = c.pending()[0]["id"]
    assert note.calls[0][2] == {}                                  # обычный вызов, с кнопками
    assert c.resolve(cid, False, by="telegram") is True and await task is False


async def test_old_callers_and_old_notifiers_still_work(tmp_path):
    note = OldRecorder()
    c = Confirmations(EventBus(), note, Store(tmp_path / "j.db"))
    task = asyncio.create_task(c.ask("Перезаписать?", "детали", 5, "voice"))
    await asyncio.sleep(0.01)
    cid = c.pending()[0]["id"]
    assert note.calls == [cid]
    assert c.resolve(cid, True, by="telegram") is True and await task is True
    assert await c.ask("Долго?", timeout=0.05) is False


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, reply_markup=None):
        self.sent.append((chat, text, reply_markup))


async def test_notifier_without_buttons_sends_plain_text():
    n, bot = Notifier(), FakeBot()
    n.use_telegram(bot, [42])
    await n.confirm("ID1", "Отправить в GitHub?", "ветка jarvis/x", buttons=False)
    await n.confirm("ID2", "Перезаписать?", "")
    (_, text, markup), (_, _, buttons) = bot.sent
    assert markup is None and "Ответ — в приложении Jarvis." in text and "ветка jarvis/x" in text
    assert buttons is not None and "cf:ID2:y" in str(buttons)


class Query:
    def __init__(self, data, uid=7):
        self.data, self.from_user, self.message, self.answers = data, NS(id=uid), None, []

    async def answer(self, text):
        self.answers.append(text)


def on_confirm(confirms):
    from jarvis.telegram_bot import build

    settings = NS(telegram_token="123456:TEST", telegram_allowed=frozenset({7}))
    _, dp = build(settings, brain=None, speech=None, confirms=confirms)
    return next(h.callback for h in dp.callback_query.handlers if h.callback.__name__ == "on_confirm")


async def test_telegram_tap_on_app_only_question_says_use_the_app(made):
    c, _, _, _ = made
    handler = on_confirm(c)
    task = await started(c, approvers={"app"})
    cid = c.pending()[0]["id"]
    q = Query(f"cf:{cid}:y")
    await handler(q)
    assert q.answers == ["Подтвердите в приложении"] and not task.done()
    q = Query("cf:gone:y")
    await handler(q)
    assert q.answers == ["Уже неактуально"]
    assert c.resolve(cid, False, by="app") and await task is False
