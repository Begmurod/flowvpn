import base64

from fastapi.testclient import TestClient

import app as appmod

AUTH = ("admin", "secret")


def test_health_and_landing():
    with TestClient(appmod.app) as c:
        assert c.get("/healthz").json()["ok"] is True
        r = c.get("/")
        assert r.status_code == 200 and "TestVPN" in r.text


def test_admin_requires_auth():
    with TestClient(appmod.app) as c:
        assert c.get("/admin/api/users").status_code == 401
        assert c.get("/status.json").status_code == 401
        assert c.get("/admin").status_code == 401


def test_create_user_and_personal_sub():
    with TestClient(appmod.app) as c:
        r = c.post("/admin/api/users", json={"name": "ivan", "days": 30, "include_free": False}, auth=AUTH)
        assert r.status_code == 200
        token = r.json()["user"]["token"]

        s = c.get(f"/sub/{token}")
        assert s.status_code == 200
        headers = {k.lower(): v for k, v in s.headers.items()}
        assert "subscription-userinfo" in headers
        assert "expire=" in headers["subscription-userinfo"]

        body = base64.b64decode(s.text).decode()
        assert "11111111-1111-1111-1111-111111111111" in body  # наш seller-узел в подписке

        assert c.get("/sub/nonexistent-token").status_code == 404


def test_disabled_user_gets_placeholder():
    with TestClient(appmod.app) as c:
        r = c.post("/admin/api/users", json={"name": "temp", "days": 30}, auth=AUTH)
        uid = r.json()["user"]["id"]
        token = r.json()["user"]["token"]

        c.post(f"/admin/api/users/{uid}/disable", auth=AUTH)
        body = base64.b64decode(c.get(f"/sub/{token}").text).decode()
        assert "11111111-1111-1111-1111-111111111111" not in body  # seller-узлов нет
        assert "00000000-0000-0000-0000-000000000000" in body  # узел-заглушка «истекла»


def test_extend_and_token_admin_api():
    with TestClient(appmod.app) as c:
        # доступ к admin API по заголовку X-Admin-Token (как у бота)
        from app import ADMIN_TOKEN

        r = c.post(
            "/admin/api/users",
            json={"name": "bot-client", "days": 1},
            headers={"X-Admin-Token": ADMIN_TOKEN},
        )
        assert r.status_code == 200
        uid = r.json()["user"]["id"]
        before = r.json()["user"]["days_left"]
        r2 = c.post(f"/admin/api/users/{uid}/extend", json={"days": 30}, headers={"X-Admin-Token": ADMIN_TOKEN})
        assert r2.json()["user"]["days_left"] >= before
