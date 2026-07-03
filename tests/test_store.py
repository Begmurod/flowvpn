from datetime import datetime, timedelta, timezone

import store


def test_crud_lifecycle():
    store.init_db()
    u = store.create_user("alice", days=10, include_free=True)
    assert u["status"] == "active"
    assert u["days_left"] is not None and u["days_left"] <= 10

    assert store.get_by_token(u["token"])["id"] == u["id"]

    store.set_enabled(u["id"], False)
    assert store.get_by_id(u["id"])["status"] == "disabled"

    store.set_enabled(u["id"], True)
    store.extend_user(u["id"], 5)
    assert store.get_by_id(u["id"])["days_left"] >= 10  # ~15 дней

    store.delete_user(u["id"])
    assert store.get_by_id(u["id"]) is None


def test_unlimited_user():
    store.init_db()
    u = store.create_user("forever", days=None)
    assert u["expire_at"] is None and u["days_left"] is None
    assert store.is_active(u)


def test_is_active_logic():
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    assert store.is_active({"enabled": True, "expire_at": None})
    assert store.is_active({"enabled": True, "expire_at": future})
    assert not store.is_active({"enabled": True, "expire_at": past})
    assert not store.is_active({"enabled": False, "expire_at": future})
