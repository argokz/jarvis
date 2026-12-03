"""Android-устройства по ADB: настройки, разбор экрана, координаты, команды."""
import asyncio
import base64

import pytest

from jarvis import android
from jarvis.android import Android, AndroidError, parse_devices, parse_ui, text_arg

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (1840).to_bytes(4, "big") + (2800).to_bytes(4, "big") + b"rest"
UI = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node text="" class="android.widget.FrameLayout" clickable="false" bounds="[0,0][1840,2800]">
  <node text="YouTube" content-desc="" class="android.widget.TextView" clickable="true" bounds="[100,200][300,400]" />
  <node text="" content-desc="Поиск" class="android.widget.ImageButton" clickable="true" bounds="[1600,100][1800,300]" />
  <node text="" resource-id="com.app:id/wifi_switch" class="android.widget.Switch" checkable="true" checked="true"
        clickable="true" bounds="[10,10][50,50]" />
  <node text="" class="android.view.View" clickable="false" bounds="[0,0][10,10]" />
  <node text="Имя" class="android.widget.EditText" clickable="true" bounds="[0,1000][1840,1100]" />
</node></hierarchy>"""


class FakeAdb:
    """Записывает команды и отвечает как устройство."""

    def __init__(self):
        self.calls: list[tuple] = []

    async def __call__(self, *args, timeout=0, data=None):
        self.calls.append(args)
        if args[:2] == ("adb", "connect"):
            return 0, b"connected to " + args[2].encode()
        if args[0] == "ffmpeg":
            assert data == PNG
            return 0, b"\xff\xd8jpeg"
        cmd = args[3:]
        if cmd == ("exec-out", "screencap", "-p"):
            return 0, PNG
        if cmd and cmd[0] == "shell":
            line = cmd[1]
            if line.startswith("uiautomator"):
                return 0, ("UI hierchary dumped to: /sdcard/x\n" + UI).encode()
            if "mCurrentFocus" in line and "battery" not in line:
                return 0, b"  mCurrentFocus=Window{5a u0 com.google.android.youtube/com.google.Main}\n"
            if line.startswith("cmd package query-activities"):
                return 0, b"com.google.android.youtube/.Main\ncom.android.settings/.Settings\nru.yandex.music/.Main\n"
            return 0, b""
        return 0, b""


def run(coro):
    return asyncio.run(coro)


def test_devices_from_settings():
    assert parse_devices("Планшет=100.1.2.3:5555; Телефон = 192.168.0.7\n ; =x; y=") == {
        "Планшет": "100.1.2.3:5555", "Телефон": "192.168.0.7:5555"}
    assert not Android("").enabled
    with pytest.raises(AndroidError, match="не настроены"):
        Android("").pick()


def test_ui_elements_get_labels_kinds_and_scaled_centers():
    items = parse_ui(UI, scale=0.5)
    assert [(e.label, e.kind, e.x, e.y) for e in items] == [
        ("YouTube", "кнопка", 100, 150),
        ("Поиск", "кнопка", 850, 100),
        ("wifi switch", "переключатель, вкл", 15, 15),
        ("Имя", "поле", 460, 525),
    ]
    assert parse_ui("не xml") == []


def test_screen_is_scaled_jpeg_with_elements_and_taps_map_back_to_the_screen():
    fake = FakeAdb()
    droid = Android("Планшет=1.2.3.4:5555", runner=fake)
    res = run(droid.screen({"device": "планшет"}))
    image, text = res["content"]
    assert image["mimeType"] == "image/jpeg" and base64.b64decode(image["data"]) == b"\xff\xd8jpeg"
    assert "снимок 841×1280" in text["text"] and "com.google.android.youtube" in text["text"]
    assert "- YouTube [кнопка] @91,137" in text["text"]
    ffmpeg = next(c for c in fake.calls if c[0] == "ffmpeg")
    assert "scale=842:1280" in ffmpeg
    # координаты снимка → экран
    assert run(droid.control({"action": "tap", "x": 91, "y": 137})) == "Нажал 199,300 на «Планшет»."
    assert fake.calls[-1][-1] == "input tap 199 300"


def test_tap_without_a_screenshot_takes_one_first_to_know_the_scale():
    fake = FakeAdb()
    droid = Android("Планшет=1.2.3.4", runner=fake)
    run(droid.control({"action": "tap", "x": 640, "y": 640}))
    assert any(c[3:] == ("exec-out", "screencap", "-p") for c in fake.calls)
    assert fake.calls[-1][-1] == "input tap 1400 1400"


def test_keys_text_open_and_swipe():
    fake = FakeAdb()
    droid = Android("Планшет=1.2.3.4", runner=fake)
    assert run(droid.control({"action": "key", "key": "home"})) == "Нажал home."
    assert fake.calls[-1][-1] == "input keyevent KEYCODE_HOME"
    with pytest.raises(AndroidError, match="нет кнопки"):
        run(droid.control({"action": "key", "key": "self_destruct"}))
    run(droid.control({"action": "text", "text": "hello world 50%"}))
    assert fake.calls[-1][-1] == "input text 'hello%sworld%s50\\%'"
    with pytest.raises(AndroidError, match="латиниц"):
        run(droid.control({"action": "text", "text": "привет"}))
    assert run(droid.control({"action": "open", "app": "YouTube"})) == "Открыл com.google.android.youtube на «Планшет»."
    assert "monkey -p com.google.android.youtube" in fake.calls[-1][-1]
    with pytest.raises(AndroidError, match="не нашёл"):
        run(droid.control({"action": "open", "app": "нет такого"}))
    droid.devices["Планшет"].scale = 0.5
    run(droid.control({"action": "swipe", "x": 10, "y": 20, "x2": 10, "y2": 220, "ms": 99999}))
    assert fake.calls[-1][-1] == "input swipe 20 40 20 440 5000"


def test_shell_injection_in_text_is_quoted():
    assert text_arg("a;rm -rf /") == "'a;rm%s-rf%s/'"


def test_connection_problems_are_explained():
    async def refused(*args, timeout=0, data=None):
        return 1, b"failed to connect to 1.2.3.4:5555"
    with pytest.raises(AndroidError, match="отладку по сети"):
        run(Android("Планшет=1.2.3.4", runner=refused).control({"action": "key", "key": "home"}))

    async def unauthorized(*args, timeout=0, data=None):
        if args[1] == "connect":
            return 0, b"connected to 1.2.3.4:5555"
        return 1, b"error: device unauthorized."
    with pytest.raises(AndroidError, match="не разрешило"):
        run(Android("Планшет=1.2.3.4", runner=unauthorized).control({"action": "key", "key": "home"}))


def test_agent_gets_android_tools_only_when_configured(monkeypatch):
    from jarvis.agent import android_tools
    names = [t.name for t in android_tools(Android("Планшет=1.2.3.4"))]
    assert names == ["android_screen", "android_control"]
    assert android.KEYS["back"] == "KEYCODE_BACK"
