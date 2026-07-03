"""Общая настройка тестов: временный DATA_DIR, тестовые креды, путь к коду."""
import os
import sys
import tempfile
from pathlib import Path

# код приложения лежит в amvera_app/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "amvera_app"))

# изолированное хранилище и предсказуемая конфигурация — ДО импорта модулей
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="vpntest_"))
os.environ["DISABLE_SCHEDULER"] = "1"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASS"] = "secret"
os.environ["REFRESH_TOKEN"] = "reftok"
os.environ["BRAND_NAME"] = "TestVPN"
os.environ["MY_SERVERS"] = (
    "vless://11111111-1111-1111-1111-111111111111@127.0.0.1:1?type=tcp#My-VPS"
)
