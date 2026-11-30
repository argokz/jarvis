"""Telegram — тонкий клиент: текст, голосовые, умные кнопки-пульты и меню быстрых действий."""
from __future__ import annotations

import io
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    BotCommand, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.chat_action import ChatActionSender

from . import registry, tgsmart
from .agent import Brain
from .config import Settings
from .speech import MAX_STT_SECONDS, SpeechError, SpeechKit

log = logging.getLogger("jarvis.telegram")
OWNER = "owner"  # один пользователь: все каналы ведут в одну сессию
LIMIT = 4000

TITLES = {
    "music": "🎵 Пульт музыки", "tv": "📺 Пульт телевизора", "home": "🏠 Устройства дома",
    "volume": "🔊 Громкость компьютера", "plans": "⏰ Таймеры и напоминания", "tabs": "📑 Вкладки браузера",
    "pc": "💻 Компьютер",
}


def chunks(text: str, limit: int = LIMIT):
    while text:
        if len(text) <= limit:
            yield text
            return
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        yield text[:cut]
        text = text[cut:].lstrip("\n")


def markup(kb: tgsmart.Keyboard) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in kb
    ])


def menu() -> ReplyKeyboardMarkup:
    i = tgsmart.MENU_ITEMS
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=x) for x in i[:3]], [KeyboardButton(text=x) for x in i[3:]]],
        resize_keyboard=True, is_persistent=True, input_field_placeholder="Напишите или выберите пульт…",
    )


def build(settings: Settings, brain: Brain, speech: SpeechKit, confirms=None, scheduler=None,
          scenarios=None, tunes=None, computer=None, tv=None, panel=None, workstation=None,
          store=None) -> tuple[Bot, Dispatcher]:
    bot = Bot(settings.telegram_token)
    dp = Dispatcher()
    remote = tgsmart.Remote(tunes=tunes, computer=computer, tv=tv, panel=panel, scheduler=scheduler,
                            workstation=workstation)
    store = store if store is not None else getattr(brain, "store", None)

    def allowed(m: Message) -> bool:
        return bool(m.from_user) and m.from_user.id in settings.telegram_allowed

    def last_id() -> int:
        try:
            rows = store.recent(1) if store is not None else []
        except Exception:
            return 0
        return rows[0]["id"] if rows else 0

    def tools_since(start: int) -> set[str]:
        if store is None:
            return set()
        try:
            rows = store.recent(80)
        except Exception:
            return set()
        return {str(r["name"] or "") for r in rows
                if r["id"] > start and r["kind"] == "tool" and str(r["channel"] or "").startswith("telegram")}

    async def panel_for(kind: str) -> tuple[str, tgsmart.Keyboard] | None:
        """Текст и клавиатура пульта; None — пульт тут недоступен."""
        if kind == "music":
            if tunes is None or not tunes.available:
                return None
            return TITLES[kind], tgsmart.music_kb()
        if kind == "tv":
            return (TITLES[kind], tgsmart.tv_kb()) if tv is not None else None
        if kind == "volume":
            return (TITLES[kind], tgsmart.volume_kb()) if computer is not None else None
        if kind == "pc":
            return (TITLES[kind], tgsmart.pc_kb()) if computer is not None else None
        if kind == "plans":
            return (TITLES[kind], tgsmart.plans_kb()) if scheduler is not None else None
        if kind == "home":
            try:
                items = await remote.load_home()
            except Exception as e:
                return f"🏠 Дом недоступен: {e}", []
            if not items:
                return None
            on = sum(1 for it in items if it.get("on"))
            return f"{TITLES[kind]} — включено {on} из {len(items)}", tgsmart.home_kb(items)
        if kind == "tabs":
            try:
                tabs = await remote.load_tabs()
            except Exception as e:
                return f"📑 Вкладки недоступны: {e}", []
            if not tabs:
                return "📑 Открытых вкладок не видно (подключите расширение jarvis-tabs).", [[("🔄 Обновить", "x:open:tabs")]]
            return f"{TITLES[kind]}: {len(tabs)} — нажмите, чтобы закрыть", tgsmart.tabs_kb(tabs)
        return None

    async def send_panel(m: Message, kind: str, quiet: bool = False) -> None:
        got = await panel_for(kind)
        if got is None:
            if not quiet:
                await m.answer("Этот пульт сейчас недоступен: функция не подключена.")
            return
        text, kb = got
        await m.answer(text, reply_markup=markup(kb) if kb else None)

    async def answer(m: Message, text: str) -> None:
        start = last_id()
        async with ChatActionSender.typing(bot=bot, chat_id=m.chat.id):
            # фраза сценария выполняется сразу, без модели
            scene = await scenarios.handle(OWNER, text, "telegram") if scenarios else None
            reply = scene if scene is not None else (await brain.ask(OWNER, text, channel="telegram")).text
        kinds = tgsmart.detect(text, reply, tools_since(start))
        parts = list(chunks(reply)) or ["…"]
        first = await panel_for(kinds[0]) if kinds else None
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            # первый уместный пульт — прямо под ответом, чтобы не плодить сообщения
            if last and first and first[1]:
                await m.answer(part, reply_markup=markup(first[1]))
            else:
                await m.answer(part)
        for kind in kinds[1:]:
            await send_panel(m, kind, quiet=True)

    # --- нажатия умных кнопок ------------------------------------------------------------------
    @dp.callback_query(F.data.startswith("x:"))
    async def on_smart(q: CallbackQuery):
        if not q.from_user or q.from_user.id not in settings.telegram_allowed:
            return await q.answer("Нет доступа")
        parts = (q.data or "").split(":", 2)
        group, arg = (parts[1], parts[2]) if len(parts) == 3 else ("", "")
        try:
            if group == "open":
                got = await panel_for(arg)
                if got is None:
                    return await q.answer("Недоступно")
                await q.answer()
                if q.message:
                    await q.message.edit_text(got[0], reply_markup=markup(got[1]) if got[1] else None)
                return
            if group == "m":
                said = await remote.music(arg)
            elif group == "v":
                said = await remote.volume(arg)
            elif group == "t":
                said = await remote.tv_key(arg)
            elif group == "ta":
                said = await remote.tv_app(arg)
            elif group == "h":
                said = await remote.home_toggle(int(arg)) if arg.isdigit() else "Неверная кнопка"
            elif group == "hu":
                said = await remote.home_undo()
            elif group == "s":
                said = await remote.plans(arg)
            elif group == "bc":
                said = await remote.close_tab(int(arg)) if arg.isdigit() else "Неверная кнопка"
            elif group == "pc":
                said = await remote.pc(arg)
            else:
                return await q.answer("Неизвестная кнопка")
        except Exception as e:  # кнопка не должна ронять бота
            log.warning("кнопка %s: %r", q.data, e)
            return await q.answer(f"⚠️ {str(e)[:180]}", show_alert=True)
        said = str(said or "Готово.")
        # короткий ответ — всплывашкой; длинный (список, статус) — в сообщение под кнопками
        await q.answer(said[:190])
        if q.message is None:
            return
        if group in ("h", "bc"):  # переключили устройство / закрыли вкладку — обновить подписи кнопок
            kind = "home" if group == "h" else "tabs"
            kb = tgsmart.home_kb(remote.home_cache) if kind == "home" else tgsmart.tabs_kb(remote.tabs_cache)
            title = (q.message.text or TITLES[kind]).split("\n\n")[0]
            await q.message.edit_text(f"{title}\n\n{said[:3500]}", reply_markup=markup(kb))
        elif len(said) > 120 or group in ("s", "pc") or arg == "status":
            await q.message.answer(said[:LIMIT])
        else:
            title = (q.message.text or "").split("\n\n")[0][:500] or "Готово"
            with_status = f"{title}\n\n{said}"
            if with_status != q.message.text:
                await q.message.edit_text(with_status, reply_markup=q.message.reply_markup)

    @dp.callback_query(F.data.startswith("cf:"))
    async def on_confirm(q: CallbackQuery):
        if not q.from_user or q.from_user.id not in settings.telegram_allowed or confirms is None:
            return await q.answer("Нет доступа")
        _, cid, verdict = q.data.split(":", 2)
        item = confirms.get(cid)
        if item is not None and not item.allows("telegram"):  # отвечать можно только в приложении
            return await q.answer("Подтвердите в приложении")
        ok = confirms.resolve(cid, verdict == "y", by="telegram")
        await q.answer("Принято" if ok else "Уже неактуально")
        if q.message:
            mark = ("✅ Подтверждено" if verdict == "y" else "❌ Отклонено") if ok else "⌛ Неактуально"
            await q.message.edit_text(f"{q.message.text}\n\n{mark}")

    @dp.callback_query(F.data.startswith("al:"))
    async def on_alert(q: CallbackQuery):
        if not q.from_user or q.from_user.id not in settings.telegram_allowed or scheduler is None:
            return await q.answer("Нет доступа")
        _, raw_id, verdict = q.data.split(":", 2)
        if not raw_id.isdigit():
            return await q.answer("Уже неактуально")
        if verdict == "s":
            ok, mark = await scheduler.stop(int(raw_id), by="telegram"), "⏹ Выключено"
        else:
            ok, mark = await scheduler.snooze(int(raw_id), by="telegram"), "⏰ Отложено на 10 минут"
        await q.answer("Принято" if ok else "Уже неактуально")
        if q.message:
            await q.message.edit_text(f"{q.message.text}\n\n{mark if ok else '⌛ Уже неактуально'}")

    @dp.message(~F.func(allowed))
    async def stranger(m: Message):
        uid = m.from_user.id if m.from_user else "?"
        log.warning("отказ: telegram id %s", uid)
        await m.answer(f"Нет доступа. Ваш Telegram ID: {uid} — добавьте его в TELEGRAM_ALLOWED_IDS.")

    @dp.message(Command("start", "help", "menu"))
    async def start(m: Message):
        await m.answer(
            f"{settings.assistant_name} на связи. Пишите или присылайте голосовые — под ответами появятся "
            "подходящие кнопки (музыка, телевизор, дом…).\n\n"
            "Кнопки внизу — быстрые пульты без ожидания модели.\n"
            "/music /tv /home /pc /plans /tabs — те же пульты командами\n"
            "/projects — реестр проектов\n/scenarios — сценарии\n/new — начать разговор заново",
            reply_markup=menu(),
        )
        with_cmds = [
            BotCommand(command="menu", description="Меню и пульты"),
            BotCommand(command="music", description="Пульт музыки"),
            BotCommand(command="tv", description="Пульт телевизора"),
            BotCommand(command="home", description="Устройства дома"),
            BotCommand(command="pc", description="Компьютер"),
            BotCommand(command="plans", description="Таймеры и напоминания"),
            BotCommand(command="tabs", description="Вкладки браузера"),
            BotCommand(command="new", description="Новый разговор"),
        ]
        try:
            await bot.set_my_commands(with_cmds)
        except Exception:
            log.debug("команды бота не обновлены", exc_info=True)

    for cmd, kind in (("music", "music"), ("tv", "tv"), ("home", "home"), ("pc", "pc"), ("plans", "plans"),
                      ("tabs", "tabs")):
        def make(k: str):
            async def handler(m: Message):
                await send_panel(m, k)
            return handler
        dp.message(Command(cmd))(make(kind))

    MENU_KINDS = {
        tgsmart.MENU_MUSIC: "music", tgsmart.MENU_TV: "tv", tgsmart.MENU_HOME: "home",
        tgsmart.MENU_PC: "pc", tgsmart.MENU_PLANS: "plans", tgsmart.MENU_TABS: "tabs",
    }

    @dp.message(F.text.in_(set(MENU_KINDS)))
    async def menu_button(m: Message):
        await send_panel(m, MENU_KINDS[m.text])

    @dp.message(Command("new"))
    async def new(m: Message):
        brain.new_session(OWNER)
        await m.answer("Начал новый разговор. Память в vault сохранена.")

    @dp.message(Command("projects"))
    async def projects(m: Message):  # без модели: прямо из реестра
        await m.answer(registry.summary(registry.load_projects(settings.vault)))

    @dp.message(Command("scenarios"))
    async def scenario_list(m: Message):  # без модели: прямо из заметок
        for part in chunks(scenarios.listing() if scenarios else "Сценарии не подключены."):
            await m.answer(part)

    @dp.message(F.voice)
    async def voice(m: Message):
        if not speech.enabled:
            return await m.answer("Голосовые не настроены: задайте YANDEX_SPEECHKIT_API_KEY.")
        if m.voice.duration > MAX_STT_SECONDS:
            return await m.answer(f"Пока понимаю голосовые до {MAX_STT_SECONDS} секунд.")
        buf = io.BytesIO()
        await bot.download(m.voice, destination=buf)
        try:
            text = await speech.recognize(buf.getvalue(), fmt="oggopus")
        except SpeechError as e:
            return await m.answer(str(e))
        if not text:
            return await m.answer("Не расслышал, повторите.")
        await m.answer(f"🎙 {text}")
        await answer(m, text)

    @dp.message(F.text)
    async def text(m: Message):
        await answer(m, m.text)

    return bot, dp
