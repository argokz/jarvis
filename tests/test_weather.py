"""Погода (Open-Meteo) и сводка дня: тексты, кэш, ошибки, инструмент у роутера и агента, шаг сценария."""
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace as NS

import httpx
import pytest

from jarvis import scenarios, weather
from jarvis.agent import integrations_hint, weather_tools
from jarvis.config import Settings
from jarvis.notify import Notifier
from jarvis.router import VoiceRouter
from jarvis.scenarios import ScenarioError, Scenarios, parse_step
from jarvis.schedule import Scheduler
from jarvis.store import Store
from jarvis.weather import Weather, WeatherError, degrees, wind

FORECAST = {
    "current": {"temperature_2m": -3.4, "apparent_temperature": -8.6, "weather_code": 3, "wind_speed_10m": 4.2},
    "daily": {
        "time": ["2026-11-18", "2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24"],
        "weather_code": [73, 0, 61, 3, 3, 3, 3],
        "temperature_2m_max": [-0.6, 2.0, 4.4, 1, 1, 1, 1],
        "temperature_2m_min": [-7.2, 1.6, -1.0, 1, 1, 1, 1],
        "precipitation_probability_max": [80, 10, 20, 0, 0, 0, 0],
        "wind_speed_10m_max": [6.0, 3.0, 11.4, 1, 1, 1, 1],
    },
}


def fake(geo=None, forecast=FORECAST, fail=False):
    calls = []

    def handle(request: httpx.Request):
        calls.append(request)
        if fail:
            return httpx.Response(503)
        if "geocoding" in request.url.host:
            return httpx.Response(200, json=geo if geo is not None else
                                  {"results": [{"name": "Алматы", "latitude": 43.25, "longitude": 76.92}]})
        return httpx.Response(200, json=forecast)

    return httpx.AsyncClient(transport=httpx.MockTransport(handle)), calls


def test_numbers_are_written_so_speech_reads_them():
    assert degrees(-3.4) == "−3°" and degrees(0.4) == "0°" and degrees(2.6) == "3°"
    assert wind(1) == "1 метр в секунду" and wind(4.2) == "4 метра в секунду" and wind(11.4) == "11 метров в секунду"


async def test_report_for_today_tomorrow_and_a_weekday():
    client, calls = fake()
    w = Weather("Алматы", client=client)
    today = await w.report(0)
    assert today == ("Алматы: сейчас −3°, ощущается как −9°, пасмурно, ветер 4 метра в секунду. "
                     "Сегодня от −7° до −1°, снег, вероятность осадков 80%.")
    # завтра ясно: про осадки не говорим; одинаковые min и max — «около»
    assert await w.report(1) == "Алматы: завтра около 2°, ясно."
    # дождь с малой вероятностью не упоминается, сильный ветер — да
    assert await w.report(2) == "Алматы: послезавтра от −1° до 4°, небольшой дождь, ветер до 11 метров в секунду."
    assert (await w.report(3)).startswith("Алматы: в субботу")
    # город ищется один раз, прогноз кэшируется
    assert [c.url.host for c in calls] == ["geocoding-api.open-meteo.com", "api.open-meteo.com"]
    params = calls[1].url.params
    assert params["latitude"] == "43.25" and params["wind_speed_unit"] == "ms" and params["timezone"] == "auto"


async def test_cache_expires_and_coordinates_skip_the_geocoder():
    now = [1000.0]
    client, calls = fake()
    w = Weather("43.24, 76.89 Дом", client=client, clock=lambda: now[0])
    assert (await w.report()).startswith("Дом: сейчас")
    await w.report(1)
    now[0] += weather.TTL + 1
    await w.report()
    assert [c.url.host for c in calls] == ["api.open-meteo.com", "api.open-meteo.com"]
    client, _ = fake()
    assert (await Weather("43.24,76.89", client=client).report()).startswith("Сейчас −3°")  # без названия — без подписи


async def test_errors_are_readable():
    assert not Weather("").available
    with pytest.raises(WeatherError, match="город не задан"):
        await Weather("").report()
    client, _ = fake(geo={"results": []})
    with pytest.raises(WeatherError, match="не нашёл город «Нигдебург»"):
        await Weather("Нигдебург", client=client).report()
    client, _ = fake(fail=True)
    with pytest.raises(WeatherError, match="сервис погоды не ответил"):
        await Weather("Алматы", client=client).report()
    client, _ = fake()
    with pytest.raises(WeatherError, match="day"):
        await Weather("Алматы", client=client).call({"day": "завтра"})


async def test_brief_is_short():
    client, _ = fake()
    assert await Weather("Алматы", client=client).brief() == (
        "За окном −3°, пасмурно. Днём от −7° до −1°, снег, вероятность осадков 80%.")


# --- роутер и агент --------------------------------------------------------------------------------

class Stream:
    def __init__(self, texts, final):
        self.texts, self.final = texts, final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        async def gen():
            for t in self.texts:
                yield NS(type="text", text=t)
        return gen()

    async def get_final_message(self):
        return self.final


class Client:
    def __init__(self, *rounds):
        self.rounds, self.calls = list(rounds), []
        self.messages = NS(stream=self._stream)

    def _stream(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})
        texts, stop, content = self.rounds.pop(0)
        return Stream(texts, NS(stop_reason=stop, content=content))


class Brain:
    def journal_note(self, line):
        pass


def router(tmp_path, client, sky):
    s = replace(Settings(), vault=(tmp_path / "vault").resolve(), hass_url="", hass_token="", notion_token="",
                open_roots=())
    (tmp_path / "vault" / "10_Projects").mkdir(parents=True, exist_ok=True)
    return VoiceRouter(s, Brain(), Store(tmp_path / "j.db"), Notifier(), client=client, sky=sky)


async def test_router_answers_weather_itself(tmp_path):
    http, _ = fake()
    use = NS(type="tool_use", id="tu_1", name="weather", input={"day": 1})
    client = Client(([], "tool_use", [use]), (["Завтра около двух градусов, ясно."], "end_turn", []))
    r = router(tmp_path, client, Weather("Алматы", client=http))
    said = "".join([x async for x in r.respond("owner", "какая погода завтра")])
    assert said == "Завтра около двух градусов, ясно."
    first = client.calls[0]
    assert [t["name"] for t in first["tools"]] == ["delegate", "weather"] and "weather" in first["system"][0]["text"]
    result = client.calls[1]["messages"][-1]["content"][0]
    assert result["content"] == "Алматы: завтра около 2°, ясно." and "is_error" not in result


async def test_router_reports_weather_failure_and_keeps_the_tool_without_a_city(tmp_path):
    http, _ = fake(fail=True)
    use = NS(type="tool_use", id="tu_1", name="weather", input={})
    client = Client(([], "tool_use", [use]), (["Не получилось узнать погоду."], "end_turn", []))
    r = router(tmp_path, client, Weather("Алматы", client=http))
    assert "".join([x async for x in r.respond("owner", "погода")]) == "Не получилось узнать погоду."
    result = client.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and result["content"].startswith("Погода недоступна:")
    # своего города нет — погода по названному городу всё равно у быстрой модели, а не у агента
    http, _ = fake()
    use = NS(type="tool_use", id="tu_2", name="weather", input={"day": 1, "place": "Караганда"})
    client = Client(([], "tool_use", [use]), (["Завтра около двух."], "end_turn", []))
    r = router(tmp_path, client, Weather("", client=http))
    "".join([x async for x in r.respond("owner", "погода в Караганде завтра")])
    assert [t["name"] for t in client.calls[0]["tools"]] == ["delegate", "weather"]
    assert client.calls[1]["messages"][-1]["content"][0]["content"] == "Алматы: завтра около 2°, ясно."
    client = Client((["Привет."], "end_turn", []))
    r = router(tmp_path, client, None)
    "".join([x async for x in r.respond("owner", "привет")])
    assert [t["name"] for t in client.calls[0]["tools"]] == ["delegate"]


async def test_agent_gets_the_same_weather_tool():
    http, _ = fake()
    tool, = weather_tools(Weather("Алматы", client=http))
    assert tool.name == "weather"
    ok = await tool.handler({"day": 1})
    assert ok == {"content": [{"type": "text", "text": "Алматы: завтра около 2°, ясно."}]}
    bad = await weather_tools(Weather(""))[0].handler({})
    assert bad["is_error"] is True and "город не задан" in bad["content"][0]["text"]
    assert "weather" in integrations_hint(Settings(), sky=True) and "weather" not in integrations_hint(Settings())


# --- сводка дня в сценарии ---------------------------------------------------------------------------

class Recorder(Notifier):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def send(self, text, title="Jarvis", **kw):
        self.sent.append((title, text))


def scenes(tmp_path, sky, now):
    store = Store(tmp_path / "j.db")
    (tmp_path / "vault" / scenarios.DIR).mkdir(parents=True)
    sched = Scheduler(store, clock=lambda: now)
    notifier = Recorder()
    return Scenarios(tmp_path / "vault", store, scheduler=sched, notifier=notifier, clock=lambda: now, sky=sky), sched, notifier


def test_brief_step_is_parsed():
    assert parse_step({"brief": True}).args == {"send": False}
    step = parse_step({"brief": {"send": True}})
    assert step.args == {"send": True} and step.text == "сводка дня и сообщение"
    for bad in ({"brief": "да"}, {"brief": {"send": "yes"}}, {"brief": {"to": "x"}}):
        with pytest.raises(ScenarioError, match="brief"):
            parse_step(bad)


async def test_brief_says_date_weather_and_todays_plans(tmp_path):
    now = datetime(2026, 11, 18, 7, 30).timestamp()  # среда
    http, _ = fake()
    s, sched, notifier = scenes(tmp_path, Weather("Алматы", client=http), now)
    sched.add("reminder", datetime(2026, 11, 18, 18, 30).timestamp(), "позвонить маме")
    sched.add("alarm", datetime(2026, 11, 18, 9, 0).timestamp())
    sched.add("reminder", datetime(2026, 11, 19, 9, 0).timestamp(), "завтрашнее")   # не сегодня
    sched.add("timer", now + 600, span=600)                                          # таймеры не в сводке
    sc = scenarios.parse("Утро", {"schedule": "07:30", "steps": [{"brief": {"send": True}}]})
    said = await s.execute(sc, "schedule")
    assert said == ("Доброе утро. Сегодня среда, 18 ноября. За окном −3°, пасмурно. Днём от −7° до −1°, снег, "
                    "вероятность осадков 80%. На сегодня: в 9 часов — будильник; в 18 часов 30 минут — позвонить маме.")
    assert notifier.sent == [("Сводка дня", said)]


async def test_brief_without_weather_or_plans(tmp_path):
    now = datetime(2026, 11, 18, 19, 0).timestamp()
    http, _ = fake(fail=True)
    s, _, notifier = scenes(tmp_path, Weather("Алматы", client=http), now)
    said = await s.brief()
    assert said == "Добрый вечер. Сегодня среда, 18 ноября. Погоду узнать не удалось. Напоминаний на сегодня нет."
    s.sky = None
    assert "Погод" not in await s.brief()
    assert notifier.sent == []
