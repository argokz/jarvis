"""Общее для всех тестов: то, что пишет на диск владельца или шлёт ему сообщения, выключено до импорта ядра.

Настройки читаются из .env разработчика (load_dotenv не трогает уже заданные переменные), поэтому без
этого тест, поднимающий ядро целиком, складывал архив тестовой базы в настоящую папку резервных копий.
"""
import atexit
import os
import shutil
import tempfile

os.environ["JARVIS_SETTINGS"] = "/nonexistent/jarvis-settings.json"  # настройки владельца из приложения тестам не нужны

os.environ["JARVIS_BACKUP_DIR"] = ""   # резервная копия — только там, где тест сам задал папку
os.environ["JARVIS_WATCH_MIN"] = "0"   # сторож с уведомлениями в тестах не нужен
os.environ["JARVIS_HOME_LIVE"] = "0"  # подписка на настоящий Home Assistant из тестов не нужна
# Claude Code в проектах: выключен, корни и копии запусков — во временной папке, не в ~/projects и ~/.local/share
_code_tmp = tempfile.mkdtemp(prefix="jarvis-test-code-")
atexit.register(shutil.rmtree, _code_tmp, True)
os.environ["JARVIS_CODE_ENABLED"] = "0"
os.environ["JARVIS_CODE_ROOTS"] = os.path.join(_code_tmp, "projects")
os.environ["JARVIS_RUNS_DIR"] = os.path.join(_code_tmp, "runs")
