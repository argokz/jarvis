"""Печать из чата и из интернета: вложения сохраняются на ПК, страница по ссылке — в PDF, файл — как есть."""
import asyncio
import base64

import httpx
import pytest

from jarvis.agent import prepare_attachments, save_attachments
from jarvis.printing import PrintError, Printer


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def test_chat_files_are_saved_with_a_time_and_never_overwrite(tmp_path):
    items = [{"name": "счёт.pdf", "mime": "application/pdf", "data": "data:application/pdf;base64," + b64(b"%PDF-1")},
             {"name": "../../etc/passwd", "mime": "text/plain", "data": b64(b"x")},
             {"name": "счёт.pdf", "mime": "application/pdf", "data": b64(b"%PDF-2")}]
    saved = save_attachments(items, tmp_path, clock=lambda: 1764600000)
    assert [p.parent for p in saved] == [tmp_path] * 3                    # «../» не выводит из папки
    assert saved[0].read_bytes() == b"%PDF-1" and saved[2].read_bytes() == b"%PDF-2" and saved[0] != saved[2]
    assert saved[1].name.endswith("passwd")


def test_word_and_excel_are_accepted_for_printing_but_not_shown_to_the_model():
    blocks, names = prepare_attachments([{"name": "договор.docx", "mime": "", "data": b64(b"PK..docx")}])
    assert blocks == [] and names == ["договор.docx"]
    with pytest.raises(ValueError, match="не поддерживается"):
        prepare_attachments([{"name": "вирус.exe", "mime": "", "data": b64(b"MZ")}])


def run(c):
    return asyncio.run(c)


def test_pdf_by_link_is_downloaded_as_is(tmp_path):
    def handler(req):
        if req.url.path == "/doc.pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.4 data")
        return httpx.Response(404)

    pr = Printer((tmp_path,))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    path = run(pr.fetch("https://example.org/doc.pdf", tmp_path, client=client))
    assert path.suffix == ".pdf" and path.read_bytes() == b"%PDF-1.4 data"
    client2 = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(PrintError, match="404"):
        run(pr.fetch("https://example.org/nope", tmp_path, client=client2))
    with pytest.raises(PrintError, match="ссылка"):
        run(pr.fetch("file:///etc/passwd", tmp_path))


def test_web_page_is_turned_into_pdf_by_chrome(tmp_path, monkeypatch):
    calls = []

    async def fake_run(*args, timeout=0):
        calls.append(args)
        out = next(a for a in args if a.startswith("--print-to-pdf=")).split("=", 1)[1]
        open(out, "wb").write(b"%PDF" + b"x" * 1000)
        return ""

    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=b"<h1>hi</h1>")

    monkeypatch.setattr("jarvis.printing.shutil.which", lambda name: "/usr/bin/google-chrome" if "chrome" in name else None)
    pr = Printer((tmp_path,), run=fake_run)
    path = run(pr.fetch("https://example.org/article", tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))))
    assert path.name.endswith("страница.pdf") and path.stat().st_size > 500
    assert calls[0][0] == "/usr/bin/google-chrome" and "--headless=new" in calls[0] and calls[0][-1] == "https://example.org/article"


def test_agent_gets_print_url_next_to_print_file():
    from jarvis.printing import URL_TOOL
    assert URL_TOOL["name"] == "print_url" and URL_TOOL["input_schema"]["required"] == ["url"]
