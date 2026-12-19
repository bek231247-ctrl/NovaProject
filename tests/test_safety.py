from datetime import datetime, timedelta

import pytest


def test_toast_text_never_becomes_code(srv, monkeypatch):
    calls = []
    monkeypatch.setattr(srv.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    text = "a’); Write-Output INJECTED; (’b"
    srv.show_windows_toast("Nova", text)
    args, kw = calls[0]
    assert "INJECTED" not in " ".join(args)
    assert kw["env"]["NOVA_TOAST_TEXT"] == text


def test_foreign_host_and_origin_rejected(client):
    assert client.get("/api/notes", headers={"Host": "evil.example"}).status_code == 400
    for path in ("/api/reset", "/api/voice"):
        assert client.post(path, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/api/reset", headers={"Origin": "null"}).status_code == 403
    assert client.post("/api/reset", headers={"Origin": "http://127.0.0.1:8000"}).status_code == 200
    assert client.post("/api/reset").status_code == 200


def test_broken_inventory_is_kept_and_reported(srv, client):
    srv.INVENTORY_FILE.write_text('[{"name": "ESP32", ', encoding="utf-8")
    client.post("/api/inventory", json={"action": "add", "item_name": "SG90"})
    broken = list(srv.PROJECTS_DIR.glob("inventory.broken-*.json"))
    assert len(broken) == 1 and "ESP32" in broken[0].read_text(encoding="utf-8")
    assert [i["name"] for i in client.get("/api/inventory").json()["items"]] == ["SG90"]
    assert "повреждён" in client.get("/api/state").json()["chat_log"][0]["text"]


def test_failed_write_keeps_old_file(srv, client, monkeypatch):
    client.post("/api/inventory", json={"action": "add", "item_name": "SG90"})
    before = srv.INVENTORY_FILE.read_bytes()

    def boom(*a):
        raise OSError("disk")

    monkeypatch.setattr(srv.os, "replace", boom)
    with pytest.raises(OSError):
        srv._apply_inventory_change("add", "ESP32", 1)
    assert srv.INVENTORY_FILE.read_bytes() == before
    assert not list(srv.PROJECTS_DIR.glob(".inventory*"))


def test_reminders_survive_restart(srv, client):
    rid = client.post("/api/reminders", json={"text": "Чай", "minutes": 5}).json()["id"]
    client.post("/api/reminders", json={"text": "Пайка", "minutes": 9})
    srv.active_reminders.clear()
    srv.load_reminders()
    assert [r["text"] for r in client.get("/api/reminders").json()["reminders"]] == ["Чай", "Пайка"]
    client.delete(f"/api/reminders/{rid}")
    srv.load_reminders()
    assert [r["text"] for r in srv.active_reminders] == ["Пайка"]


def test_overdue_reminder_fires_after_start(srv, monkeypatch):
    srv._add_reminder("Старое", datetime.now() - timedelta(days=2))
    srv.active_reminders.clear()
    srv.load_reminders()
    monkeypatch.setattr(srv, "show_windows_toast", lambda *a: None)
    monkeypatch.setattr(srv, "speak_async", lambda *a: None)

    class Stop(Exception):
        pass

    def stop(_):
        raise Stop

    monkeypatch.setattr(srv.time, "sleep", stop)
    with pytest.raises(Stop):
        srv.reminder_watcher_loop()
    assert "Старое" in srv.app_state["chat_log"][-1]["text"]
    assert srv.REMINDERS_FILE.read_text(encoding="utf-8") == "[]"


def test_note_overwrite_is_explicit(client):
    body = {"filename": "идеи", "content": "раз"}
    assert client.post("/api/notes", json=body).status_code == 200
    assert client.post("/api/notes", json={**body, "content": "два"}).status_code == 409
    assert client.get("/api/notes/идеи").json()["content"] == "раз"
    assert client.post("/api/notes", json={**body, "content": "два", "overwrite": True}).status_code == 200
    assert client.get("/api/notes/идеи").json()["content"] == "два"


def test_invented_slug_creates_no_folder(srv, client):
    client.post("/api/projects", json={"name": "Метеостанция"})
    srv.search_marketplaces = lambda **kw: {"items": [], "store_links": [{"name": "Kaspi", "url": "https://kaspi.kz"}]}
    srv.find_part_analogs("SG90", project_slug="my_project")
    srv.generate_3d_model("a", project_slug="my_project")
    client.post("/api/analogs", json={"part_name": "SG90", "project_slug": "ghost"})
    assert sorted(p.name for p in srv.PROJECTS_DIR.iterdir() if p.is_dir()) == ["_general", "метеостанция"]
    srv.generate_3d_model("b", project_slug="Метеостанция")
    assert (srv.PROJECTS_DIR / "метеостанция" / "models" / "b.stl").is_file()


@pytest.mark.parametrize("slug", ["..", "../x", "..\\x", "C:", "C:\\Windows", ""])
def test_bad_slugs_fall_back(srv, slug):
    assert srv._writable_slug(slug) == "_general"


def test_project_bom_inventory_flow(client):
    slug = client.post(
        "/api/projects", json={"name": "Робот", "phases": "корпус, прошивка", "parts": "ESP32 x2"}
    ).json()["project"]["slug"]
    client.post("/api/inventory", json={"action": "add", "item_name": "ESP32", "quantity": 1})
    client.post(f"/api/projects/{slug}/phase", json={"phase_number": 1, "done": True})
    client.post(f"/api/projects/{slug}/part", json={"action": "add", "part_name": "SG90"})
    proj = client.get("/api/projects").json()["projects"][0]
    assert [p["done"] for p in proj["phases"]] == [True, False]
    assert [(p["name"], p["quantity"], p["have"]) for p in proj["parts"]] == [("ESP32", 2, 1), ("SG90", 1, 0)]
    assert client.delete(f"/api/projects/{slug}").status_code == 200
    assert client.get("/api/projects").json()["projects"] == []
