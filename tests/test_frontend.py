"""Фронтенд в headless Chromium с подменённым API: настоящий сервер и данные не нужны."""
import base64
import io
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import trimesh
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8099"
XSS = '<img src=x onerror="window.__x=1">'
CYLINDER = trimesh.creation.cylinder(radius=30, height=25, sections=48).export(file_type="stl")
MESHES = "(() => { let n = 0; nova3D._scene.traverse(o => { if (o.isMesh && !o.userData.stage) n++; }); return n; })()"
DOWNLOAD = 'button:text-is("Скачать")'
# Тесту нужен доступ к сцене и отметка, что опоздавший ответ дошёл до обработчика
HOOKS = {
    "window.nova3D = {": "window.nova3D = { _scene: scene,",
    "if (token !== loadToken) return geometry.dispose();": "if (token !== loadToken) { window.__late = 1; return geometry.dispose(); }",
}


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


class Nova:
    def __init__(self, browser, xss=False, accept=True, confirm=None, reply="hi", **ctx):
        self.confirm, self.reply = confirm, reply
        self.log, self.errors, self.dialogs, self.held = [], [], [], []
        self.busy, self.hold = 0, None
        self.v = (lambda s: s + XSS) if xss else (lambda s: s)
        self.ctx = browser.new_context(accept_downloads=True, **ctx)
        self.page = self.ctx.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("dialog", lambda d: (self.dialogs.append(d.message), d.accept() if accept else d.dismiss()))
        self.page.route("**/*", self.handle)
        self.page.goto(BASE + "/")
        self.page.wait_for_function("window.nova3D && window.novaHolo")

    def count(self, method, path):
        return sum((m, p) == (method, path) for m, p, _ in self.log)

    def wait_calls(self, method, path, more_than=0):
        deadline = time.monotonic() + 8
        while self.count(method, path) <= more_than:
            assert time.monotonic() < deadline, f"нет запроса {method} {path}"
            self.page.wait_for_timeout(20)

    def open_cad(self):
        self.page.evaluate("switchScreen('cad')")
        self.page.wait_for_function(MESHES + " === 1")

    def model(self, name):
        return {"project_slug": "p1", "filename": name, "size_kb": 1, "url": f"/api/models/file?project_slug=p1&filename={name}"}

    def handle(self, route):
        req, url = route.request, urlparse(route.request.url)
        path, v = url.path, self.v
        self.log.append((req.method, path, req.post_data))
        if url.netloc != "127.0.0.1:8099":
            self.errors.append(f"внешний запрос: {req.url}")
            return route.abort()
        if path == "/":
            html = (ROOT / "index.html").read_text(encoding="utf-8")
            for old, new in HOOKS.items():
                assert html.count(old) == 1, old
                html = html.replace(old, new)
            return route.fulfill(body=html, content_type="text/html; charset=utf-8")
        if path.startswith("/static/"):
            return route.fulfill(path=ROOT / path.lstrip("/"), content_type="text/javascript")
        if path == "/api/models/file":
            if parse_qs(url.query)["filename"][0] == self.hold:
                return self.held.append(route)
            return route.fulfill(body=CYLINDER, content_type="application/octet-stream")
        offer = {"store": v("K"), "title": v("T"), "price": 1, "currency": v("q"), "delivery_text": v("d"), "url": "javascript:alert(1)", "rating": v("5"), "delivery_days": 1}
        out = {"ok": True}
        if path == "/api/state":
            self.busy = max(0, self.busy - 1)
            out = {"assistant_name": "Nova", "busy": self.busy > 0 or bool(getattr(self, "listening", False)), "listening": bool(getattr(self, "listening", False)), "status_text": v("s"), "tts_enabled": False, "tts_voice": v("Pavel"), "stt_provider": "auto", "mic_seconds": 5, "wake_word_enabled": False, "wake_word": v("Нова"), "silence_seconds": 1.2, "mic_sensitivity": "high", "mic_rms": 24.3, "wake_last_heard": v("привет"), "wake_active": bool(getattr(self, "wake_active", False)), "vosk_available": True, "pending_confirmation": self.confirm, "chat_log": [{"id": "1", "role": "assistant", "text": v(self.reply), "time": "1"}]}
        elif path == "/api/voice/stop":
            out = {"ok": True}
        elif path == "/api/settings":
            out = json.loads(req.post_data or "{}")
        elif path == "/api/models/catalog":
            out = {"parts": [
                {"key": "gear", "title": v("Шестерня"), "params": [
                    {"key": "teeth", "label": v("Зубья"), "default": 0, "min": 8, "max": 200, "options": [], "step": 1, "required": True},
                    {"key": "flat", "label": "Лыска", "default": True, "min": 0, "max": 0, "options": [], "step": 1, "required": False}]}]}
        elif path == "/api/models/preview":
            if "teeth" not in json.loads(req.post_data)["params"]:
                return route.fulfill(status=422, json={"detail": v("Не хватает размера: зубья.")})
            out = {"stl": base64.b64encode(CYLINDER).decode(), "notes": [v("Совет")], "grams": 7}
        elif path == "/api/models/part":
            out = self.model("a.stl")
        elif path == "/api/chat":
            self.busy = 3
        elif path == "/api/projects":
            out = {"projects": [{"slug": "p1", "name": v("P"), "brief": v("b"), "phases": [{"title": v("t"), "done": False}], "parts": [{"name": v("ESP"), "quantity": 1, "notes": v("n"), "have": 0}], "pinout": [{"device": v("HC-SR04"), "pin": v("TRIG"), "mcu_pin": v("GPIO5"), "notes": v("n")}]}]}
        elif path == "/api/profile":
            if req.method == "POST":
                out = {"ok": True, "profile": json.loads(req.post_data)}
            else:
                out = {"profile": {"printer": v("Bambu A1"), "bed_x": 256, "bed_y": 256, "bed_z": 256, "filament": v("PLA"), "nozzle": 0.4, "city": v("Актобе"), "kaspi_city_id": "151010000", "controllers": v("ESP32"), "notes": v("n"), "custom_apps": {v("kicad"): v("C:\\kicad.exe")}}, "kaspi_cities": {"Актобе": "151010000", "Алматы": "750000000"}}
        elif path == "/api/models/inspect":
            out = {"ok": True, "filename": "a.stl", "size": [60, 60, 25], "triangles": 192, "watertight": True, "volume_cm3": 12.5, "grams_solid": 15.5, "fits_bed": True, "warnings": [v("warn")]}
        elif re.match(r"^/api/projects/[^/]+/pinout$", path):
            out = {"ok": True, "pinout": []}
        elif re.match(r"^/api/projects/[^/]+/estimate-prices$", path):
            out = {"ok": True, "updated": [{"name": "ESP", "price": 1500, "buy_qty": 1}], "not_found": [], "estimated_total": 1500}
        elif path == "/api/inventory":
            out = {"items": [{"name": v("i"), "quantity": 1, "location": v("l"), "notes": v("n")}]}
        elif path == "/api/models":
            out = {"models": [self.model(v("a.stl")), self.model("b.stl")], "bambu_available": True}
        elif path == "/api/notes":
            out = {"notes": [{"filename": v("n.txt"), "content": v("c")}]}
        elif path == "/api/reminders":
            out = {"reminders": [{"id": "1", "due_at": "1", "text": v("r"), "repeat": "daily", "repeat_label": "Каждый день"}]}
        elif path == "/api/status":
            out = {"status": v("st")}
        elif path == "/api/models/copy":
            body = json.loads(req.post_data)
            out = {"ok": True, "project_slug": body["target_project_slug"], "filename": body["new_name"] + ".stl", "url": "/api/models/file"}
        elif path == "/api/models/generate":
            if not json.loads(req.post_data)["overwrite"]:
                return route.fulfill(status=409, json={"detail": "Модель уже есть."})
            out = {"ok": True, "project_slug": "p1", "filename": "b.stl"}
        elif path == "/api/analogs/search":
            out = {"query": "q", "items": [offer], "best_price": offer, "fastest_delivery": offer, "store_links": [{"name": v("K"), "url": "javascript:1"}], "warnings": [v("w")]}
        elif path == "/api/analogs":
            out = {"entries": [{"heading": v("SG90"), "lines": [v("- [t](javascript:1) и [Kaspi](https://kaspi.kz/x)")]}]}
        route.fulfill(json=out)


@pytest.fixture
def nova(browser):
    opened = []

    def start(**kw):
        opened.append(Nova(browser, **kw))
        return opened[-1]

    yield start
    for n in opened:
        n.ctx.close()
        assert n.errors == []


def load_stl(download):
    return trimesh.load(io.BytesIO(Path(download.path()).read_bytes()), file_type="stl")


def test_hologram_shows_model_on_start(nova):
    n = nova()
    n.page.wait_for_function("document.getElementById('mm-holo-label').textContent === 'a.stl'")
    n.wait_calls("GET", "/api/models/file")


def test_reply_markdown_is_formatted_safely(nova):
    reply = (
        "Готово. Статус:\n\n- **Батарея:** 48%  \n- **Этапы:**\n  1. [○] Печать\n  2. [✓] Сборка\n\n"
        "### Код\n```py\n**x** = 2 * 3 * 4\n```\n| Плата | Цена |\n|---|---|\n| `ESP32` | 5 |\n\n"
        "[Kaspi](https://kaspi.kz/a?b=1) и [плохая](javascript:alert(1)), http://[x, 2 * 3 * 4"
    )
    n = nova(reply=reply, xss=True)
    md = n.page.locator("#messagesList .md")
    n.page.wait_for_function("document.querySelector('#messagesList .md')")
    assert md.locator("strong").all_text_contents() == ["Батарея:", "Этапы:"]
    assert md.locator("ul > li > ol > li").all_text_contents() == ["Печать", "✓ Сборка"]
    assert md.locator("pre").text_content() == "**x** = 2 * 3 * 4"
    assert md.locator("td").all_text_contents() == ["ESP32", "5"]
    assert md.locator("a").evaluate_all("els => els.map(a => a.textContent)") == ["Kaspi", "[x"]
    assert "2 * 3 * 4" in md.locator("p").last.text_content()
    assert md.locator("img").count() == 0 and not n.page.evaluate("window.__x")
    caption = n.page.locator("#coreLastReply").text_content()
    assert caption.startswith("Готово. Статус:\nБатарея: 48%\nЭтапы:") and "**Б" not in caption


def test_map_refreshes_while_command_input_focused(nova):
    n = nova()
    n.page.wait_for_selector("#mm-files-body .mm-item")
    before = n.count("GET", "/api/projects")
    n.page.fill("#hudChatInput", "x")
    n.page.press("#hudChatInput", "Enter")
    n.wait_calls("GET", "/api/projects", before)


def test_typing_survives_map_refresh(nova):
    n = nova()
    n.page.fill("#mm-quick-idea", "идея")
    n.page.evaluate("document.getElementById('mm-quick-idea').setSelectionRange(2, 2); renderMindMapNodes()")
    state = n.page.evaluate("(({ id, value, selectionStart }) => [id, value, selectionStart])(document.activeElement)")
    assert state == ["mm-quick-idea", "идея", 2]


def test_late_model_is_dropped(nova):
    n = nova()
    n.open_cad()
    n.hold = "a.stl"
    n.page.evaluate("selectModel(0); selectModel(1)")
    n.page.wait_for_function(MESHES + " === 1")
    assert n.held
    for route in n.held:
        route.fulfill(body=CYLINDER, content_type="application/octet-stream")
    n.page.wait_for_function("window.__late")
    assert n.page.evaluate(MESHES) == 1


def test_saved_model_downloads_untouched(nova):
    n = nova()
    n.open_cad()
    with n.page.expect_download() as info:
        n.page.click(DOWNLOAD)
    # Байты здесь не проверить: Playwright отменяет скачивание подменённых ответов
    assert info.value.suggested_filename == "a.stl"
    assert info.value.url == f"{BASE}{n.model('a.stl')['url']}"
    # Экспорт из сцены тоже не смещает модель и ставит её на стол
    with n.page.expect_download() as info:
        n.page.evaluate("nova3D.exportCurrentSTL('x')")
    assert load_stl(info.value).bounds.round(1).tolist() == [[-30, -30, 0], [30, 30, 25]]


@pytest.mark.parametrize("shape", ["enclosure", "bracket", "box", "cylinder", "tube"])
def test_preview_export_matches_server_shape(nova, srv, shape):
    n = nova()
    n.open_cad()
    n.page.click('[data-cad-mode="builder"]')
    n.page.select_option("#cad-shape", shape)
    with n.page.expect_download() as info:
        n.page.click(DOWNLOAD)
    got = load_stl(info.value)
    want = trimesh.load(srv._build_trimesh_model("x", shape=shape)["path"])
    assert got.is_watertight and len(got.split(only_watertight=False)) == 1
    assert got.volume == pytest.approx(want.volume, rel=0.005)
    assert got.bounds.ravel() == pytest.approx(want.bounds.ravel(), abs=0.2)
    assert got.center_mass == pytest.approx(want.center_mass, abs=0.2)


def test_save_asks_before_replacing(nova):
    n = nova()
    n.open_cad()
    n.page.click('[data-cad-mode="builder"]')
    n.page.click("text=Сохранить в проект")
    n.page.wait_for_function("activeModel && activeModel.filename === 'b.stl'")
    assert n.dialogs == ["Модель уже есть. Заменить её?"]


def test_save_uploaded_model_to_project_copies_file(nova):
    n = nova()
    n.open_cad()
    # Uploaded/non-parametric model opens in Upload mode with real X/Y/Z dimensions
    assert n.page.get_attribute('[data-cad-mode="upload"]', "aria-pressed") == "true"
    assert n.page.is_hidden("#cad-panel-builder")
    assert n.page.is_visible("#cad-panel-upload")
    n.page.wait_for_function("document.getElementById('cad-dim-x').textContent.includes('60')")
    assert "60" in n.page.inner_text("#cad-dim-x")
    assert "60" in n.page.inner_text("#cad-dim-y")
    assert "25" in n.page.inner_text("#cad-dim-z")

    # Select uploaded model: name and target project should sync, editing name keeps it as uploaded model
    assert n.page.input_value("#cad-name") == "a"
    assert n.page.input_value("#cad-project") == "p1"
    n.page.fill("#cad-name", "my_custom_part")
    n.page.select_option("#cad-project", "_general")
    n.page.click("text=Сохранить в проект")
    n.wait_calls("POST", "/api/models/copy")
    body = json.loads(next(b for m, p, b in n.log if m == "POST" and p == "/api/models/copy"))
    assert body == {
        "source_project_slug": "p1",
        "source_filename": "a.stl",
        "target_project_slug": "_general",
        "new_name": "my_custom_part",
        "overwrite": False,
    }
    assert n.count("POST", "/api/models/generate") == 0
    assert n.count("POST", "/api/models/part") == 0

    # Switching to Builder tab reveals constructor panel and switches preview
    n.page.click('[data-cad-mode="builder"]')
    assert n.page.is_visible("#cad-panel-builder")
    assert n.page.is_hidden("#cad-panel-upload")
    assert n.page.evaluate("isParametricPreview") is True


@pytest.mark.parametrize("accept", [True, False])
def test_deletes_ask_first(nova, accept):
    n = nova(accept=accept)
    n.page.evaluate("loadMindMapData()")
    n.page.evaluate("uiDeleteProject()")
    n.page.evaluate("stepInventory(0, -1)")
    n.page.evaluate("deleteNote(0)")
    assert len(n.dialogs) == 3
    sent = [n.count("DELETE", "/api/projects/p1"), n.count("POST", "/api/inventory"), n.count("DELETE", "/api/notes/n.txt")]
    assert sent == [int(accept)] * 3


def test_no_html_injection(nova):
    n = nova(xss=True)
    shown = "id => document.getElementById(id).textContent.includes('<img src=x')"
    screens = {
        "overview": ["mm-brief-body", "mm-plan-body", "mm-parts-body", "mm-notes-body", "mm-telemetry-body", "mm-holo-label"],
        "chat": ["messagesList"],
        "projects": ["projects-list", "project-detail"],
        "inventory": ["inv-tbody"],
        "cad": ["models-list"],
        "prices": ["analog-saved-list"],
    }
    for screen, ids in screens.items():
        n.page.evaluate("s => switchScreen(s)", screen)
        for el in ids:
            n.page.wait_for_function(shown, arg=el)
    for drawer in ["notes", "reminders", "status", "profile"]:
        n.page.evaluate("d => openDrawer(d)", drawer)
        if drawer == "profile":
            n.page.wait_for_selector("#prof-printer")
            assert n.page.locator("#drawer-body img[src=x]").count() == 0
        else:
            n.page.wait_for_function(shown, arg="drawer-body")
    n.page.evaluate("document.getElementById('analog-part').value = 'q'; searchAnalogsLive()")
    n.page.wait_for_function(shown, arg="analog-results")
    n.page.wait_for_function(shown, arg="mm-analogs-body")
    assert n.page.evaluate("[...document.querySelectorAll('#analog-saved-list a')].map(a => a.href)") == ["https://kaspi.kz/x"]
    n.page.wait_for_function(shown, arg="ttsVoiceLabel")
    assert n.page.evaluate("document.querySelectorAll('img[src=x]').length") == 0
    assert n.page.evaluate("window.__x || 0") == 0
    assert n.page.evaluate("[...document.querySelectorAll('a')].filter(a => a.href.startsWith('javascript')).length") == 0


@pytest.mark.parametrize("screen", ["overview", "chat", "projects", "cad", "prices", "inventory"])
def test_confirmation_visible_on_every_screen(nova, screen):
    n = nova(confirm={"id": "c1", "description": "Удалить проект?"})
    n.page.click(f'[data-screen="{screen}"]')
    assert n.page.inner_text("#confirmDesc") == "Удалить проект?"
    n.page.click("#allowBtn")
    n.wait_calls("POST", "/api/confirm")
    assert [json.loads(body) for _, p, body in n.log if p == "/api/confirm"] == [{"id": "c1", "approved": True}]


def test_missing_part_opens_price_search(nova):
    n = nova()
    n.page.click("#mm-parts-body button")
    n.page.wait_for_selector("#screen-prices.active .offer-card")
    sent = [json.loads(body) for _, p, body in n.log if p == "/api/analogs/search"]
    assert sent == [{"part_name": "ESP", "specs": "n", "project_slug": "p1"}]


def test_map_card_drag_and_reset(nova):
    n = nova()
    n.page.wait_for_selector("#mm-files-body .mm-item")
    home = n.page.locator("#node-notes").bounding_box()
    head = n.page.locator("#node-notes .mm-head h3").bounding_box()
    n.page.mouse.move(head["x"] + 5, head["y"] + 5)
    n.page.mouse.down()
    n.page.mouse.move(head["x"] - 35, head["y"] - 25)
    n.page.mouse.up()
    moved = n.page.locator("#node-notes").bounding_box()
    assert (round(moved["x"] - home["x"]), round(moved["y"] - home["y"])) == (-40, -30)
    n.page.click("#mapReset")
    assert n.page.locator("#node-notes").bounding_box() == home
    assert n.page.is_hidden("#mapReset")


def test_model_prints_as_phases_are_done(nova):
    n = nova()
    n.page.wait_for_function("document.getElementById('mm-model-note').textContent.startsWith('Готово этапов: 0 из 1')")
    n.page.evaluate("projectsCache[0].phases[0].done = true; renderMindMapNodes()")
    assert n.page.inner_text("#mm-model-note") == "Все этапы готовы, модель напечатана целиком"


def test_filament_color_is_remembered(nova):
    n = nova()
    n.page.wait_for_selector(".thumb-btn img[src]")
    before = n.page.get_attribute(".thumb-btn img", "src")
    n.page.click("#node-files [title='Мятный пластик']")
    n.page.wait_for_function("old => document.querySelector('.thumb-btn img').src !== old", arg=before)
    n.page.reload()
    assert n.page.evaluate("document.documentElement.style.getPropertyValue('--filament')") == "#62dcb4"
    assert n.page.get_attribute("#node-files [title='Мятный пластик']", "aria-pressed") == "true"


def test_quick_search_opens_and_asks(nova):
    n = nova(xss=True)
    n.page.wait_for_selector("#mm-files-body .mm-item")
    n.page.keyboard.press("Control+KeyK")
    n.page.keyboard.type("инвент")
    n.page.keyboard.press("Enter")
    n.page.wait_for_selector("#screen-inventory.active")
    n.page.keyboard.press("Control+KeyK")
    assert n.page.locator("#paletteList img").count() == 0
    n.page.keyboard.type("какой резистор нужен")
    n.page.keyboard.press("Enter")
    n.wait_calls("POST", "/api/chat")
    assert json.loads(next(b for m, p, b in n.log if p == "/api/chat"))["message"] == "какой резистор нужен"


def test_reply_is_shown_while_it_is_written(nova):
    n = nova(xss=True)
    n.page.evaluate("switchScreen('chat')")
    show = "d => syncChatView([{id: 1, role: 'user', text: 'вопрос'}], Boolean(d), false, false, d)"
    n.page.evaluate(show, "**150 Ом**, проверь " + XSS)
    box = n.page.locator("#draftReply")
    assert box.is_visible() and n.page.is_hidden("#typingText")
    assert box.locator("strong").inner_text() == "150 Ом" and box.locator("img").count() == 0
    n.page.evaluate(show, "")
    assert box.is_hidden()


def test_ready_part_form_previews_and_saves(nova):
    n = nova(xss=True)
    n.page.evaluate("switchScreen('cad')")
    n.page.click('[data-cad-mode="builder"]')
    n.page.wait_for_selector("#cad-shape option[value='part:gear']", state="attached")
    n.page.select_option("#cad-shape", "part:gear")
    n.page.wait_for_function("document.getElementById('cad-notes').textContent.includes('Не хватает')")
    assert n.page.is_hidden("#cad-w") and n.page.locator("#cad-part-fields img").count() == 0
    n.page.fill("#cad-p-teeth", "24")
    n.page.wait_for_function("document.getElementById('cad-notes').textContent.includes('до 7 г')")
    assert n.page.evaluate(MESHES) == 1
    n.page.click("text=Сохранить в проект")
    n.wait_calls("POST", "/api/models/part")
    body = next(json.loads(b) for m, p, b in n.log if p == "/api/models/part")
    assert body["part"] == "gear" and body["params"] == {"teeth": "24", "flat": "да"}
    n.page.select_option("#cad-shape", "box")
    assert n.page.is_visible("#cad-w") and n.page.locator("#cad-part-fields input").count() == 0
    assert n.page.evaluate("window.__x") is None and not n.errors


def test_model_card_in_chat_opens_viewer(nova):
    n = nova()
    n.page.evaluate("switchScreen('chat')")
    n.page.evaluate("m => syncChatView([{id: 'm', role: 'assistant', text: 'Собрал', model: m}], false, false, false)", n.model("b.stl"))
    n.page.wait_for_selector(".msg-model img")
    n.page.click(".msg-model")
    n.page.wait_for_function("document.getElementById('viewer-status').textContent.startsWith('b.stl')")
    n.page.wait_for_function(MESHES + " === 1")
    assert not n.errors


@pytest.mark.parametrize("width", [400, 900, 1366])
def test_no_horizontal_scroll(nova, width):
    n = nova(viewport={"width": width, "height": 700})
    for screen in ["overview", "chat", "projects", "cad", "prices", "inventory"]:
        n.page.evaluate("s => switchScreen(s)", screen)
        assert n.page.evaluate("[document.documentElement.scrollWidth, document.querySelector('.workspace').scrollWidth - document.querySelector('.workspace').clientWidth]") == [width, 0], screen


def test_reduced_motion_still_renders(nova):
    n = nova(reduced_motion="reduce")
    n.page.wait_for_function("document.getElementById('mm-holo-label').textContent === 'a.stl'")


def test_frontend_calls_only_existing_routes(srv):
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r"/api/[a-z-]+(?:/[a-z-]+)?", html))
    known = {re.sub(r"/\{.*", "", r.path) for r in srv.app.routes}
    assert used <= known


def test_chat_textarea_stop_and_code_copy_button(nova):
    n = nova(reply="```py\nprint(1)\n```")
    n.page.evaluate("switchScreen('chat')")
    n.page.wait_for_selector("#messagesList .code-copy")
    # Кнопка копирования не попадает внутрь <pre>
    assert n.page.locator("#messagesList pre").text_content() == "print(1)"
    assert n.page.locator("#messagesList .msg-copy").count() == 1
    assert n.page.locator("#chatInput").evaluate("el => el.tagName") == "TEXTAREA"
    n.page.fill("#chatInput", "строка 1")
    n.page.press("#chatInput", "Shift+Enter")
    n.page.type("#chatInput", "строка 2")
    assert "\n" in n.page.input_value("#chatInput")
    # Кнопка Стоп видна, когда занято, и шлёт POST /api/chat/stop
    n.page.evaluate("isListening = false; setControlsDisabled(true)")
    assert n.page.is_visible("#stopChatBtn")
    n.page.click("#stopChatBtn")
    n.wait_calls("POST", "/api/chat/stop")


def test_model_part_spec_loads_and_deletes(nova):
    n = nova()
    n.open_cad()
    n.page.evaluate("""
        modelsCache = [{
            project_slug: 'p1', filename: 'hook.stl', size_kb: 1,
            url: '/api/models/file?project_slug=p1&filename=hook.stl',
            part_spec: { part: 'gear', params: { teeth: 30, flat: false } }
        }];
        renderModelsList();
        selectModel(0);
    """)
    n.page.wait_for_function("document.getElementById('cad-shape').value === 'part:gear'")
    n.page.wait_for_function("document.getElementById('cad-p-teeth')?.value === '30'")
    assert n.page.input_value("#cad-p-flat") == "нет"
    n.page.click("#models-list [title='Удалить модель']")
    n.wait_calls("DELETE", "/api/models/file")


def test_wheel_zoom_redraws_and_updates_camera(nova):
    n = nova()
    n.open_cad()
    box = n.page.locator("#three-canvas-wrap canvas").bounding_box()
    before = n.page.locator("#three-canvas-wrap canvas").screenshot()
    n.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    n.page.mouse.wheel(0, -400)
    n.page.wait_for_timeout(150)
    after = n.page.locator("#three-canvas-wrap canvas").screenshot()
    assert after != before


def test_drop_files_on_home_and_chat(nova):
    n = nova()
    n.page.wait_for_selector("#screen-overview.active")
    # Перетаскивание .txt на главную прикрепляет его и открывает чат
    n.page.evaluate("""() => {
        const dt = new DataTransfer();
        dt.items.add(new File(['привет'], 'note.txt', { type: 'text/plain' }));
        document.getElementById('screen-overview').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
    }""")
    n.page.wait_for_selector("#screen-chat.active")
    n.page.wait_for_selector("#chatAttachBar:not([hidden])")
    assert "note.txt" in n.page.inner_text("#chatAttachName")

    # Перетаскивание .stl на главную загружает модель в выбранный проект
    n.page.evaluate("""() => {
        switchScreen('overview');
        const dt = new DataTransfer();
        dt.items.add(new File(['solid x'], 'drop.stl', { type: 'application/octet-stream' }));
        document.getElementById('screen-overview').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
    }""")
    n.wait_calls("POST", "/api/models/upload")


def test_profile_drawer_pinout_reminders_and_inspect(nova):
    n = nova()
    # Профиль: открытие, сохранение
    n.page.click('[data-drawer="profile"]')
    n.page.wait_for_selector("#prof-printer")
    n.page.fill("#prof-city", "Алматы")
    n.page.click("text=Сохранить профиль")
    n.wait_calls("POST", "/api/profile")
    saved = json.loads(next(b for m, p, b in n.log if m == "POST" and p == "/api/profile"))
    assert saved["city"] == "Алматы"

    # Повторяющееся напоминание
    n.page.click('[data-drawer="reminders"]')
    n.page.wait_for_selector("#rem-repeat-inp")
    n.page.fill("#rem-text-inp", "Зарядка")
    n.page.fill("#rem-min-inp", "10")
    n.page.select_option("#rem-repeat-inp", "daily")
    n.page.click("text=Добавить напоминание")
    n.wait_calls("POST", "/api/reminders")
    rem = json.loads(next(b for m, p, b in n.log if m == "POST" and p == "/api/reminders"))
    assert rem["repeat"] == "daily"

    # Закрываем drawer и проверяем распиновку + оценку на Kaspi
    n.page.click("#side-drawer button:text-is('Закрыть')")
    n.page.evaluate("switchScreen('projects')")
    n.page.wait_for_selector("#estimateKaspiBtn")
    n.page.fill("#pin-device", "OLED")
    n.page.fill("#pin-name", "SDA")
    n.page.fill("#pin-mcu", "GPIO21")
    n.page.click("#project-detail button:text-is('Добавить')")
    n.wait_calls("POST", "/api/projects/p1/pinout")
    n.page.click("#estimateKaspiBtn")
    n.wait_calls("POST", "/api/projects/p1/estimate-prices")

    # Проверка печати в CAD (#cad-inspect-box)
    n.open_cad()
    n.page.wait_for_selector("#cad-inspect-box:not([hidden])")
    inspect_text = n.page.inner_text("#cad-inspect-box")
    assert "60×60×25 мм" in inspect_text and "замкнута" in inspect_text

    # Активный проект уходит в POST /api/chat
    n.page.evaluate("selectedProjectSlug = 'p1'; switchScreen('chat')")
    n.page.fill("#chatInput", "добавь сюда этап покраска")
    n.page.press("#chatInput", "Enter")
    n.wait_calls("POST", "/api/chat")
    chat_body = json.loads(next(b for m, p, b in n.log if m == "POST" and p == "/api/chat"))
    assert chat_body["active_project"] == "p1"


def test_voice_settings_wake_status_and_early_stop(nova):
    n = nova(xss=True)
    n.wake_active = True
    n.page.wait_for_function("document.getElementById('statusText').textContent.includes('Жду «Нова')")
    assert n.page.evaluate("window.__x || 0") == 0

    # Настройки ключевого слова и паузы тишины
    n.page.click("#settingsBtn")
    n.page.wait_for_selector("#wakeToggle")
    n.page.check("#wakeToggle")
    n.page.fill("#wakeWordInput", "Джарвис")
    n.page.dispatch_event("#wakeWordInput", "change")
    n.page.select_option("#silenceSeconds", "1.8")
    n.page.select_option("#micSensitivity", "max")
    n.wait_calls("POST", "/api/settings", more_than=3)
    last_settings = [json.loads(b) for m, p, b in n.log if m == "POST" and p == "/api/settings"][-1]
    assert last_settings["wake_word_enabled"] is True
    assert last_settings["wake_word"] == "Джарвис"
    assert last_settings["silence_seconds"] == 1.8
    assert last_settings["mic_sensitivity"] == "max"
    diag_text = n.page.inner_text("#wakeDiag")
    assert "RMS 24" in diag_text and "привет" in diag_text
    assert n.page.locator("#wakeDiag img").count() == 0

    # Закрываем настройки и проверяем досрочное завершение записи кликом по микрофону
    n.page.keyboard.press("Escape")
    n.listening = True
    n.page.wait_for_function("isListening === true")
    assert not n.page.is_disabled("#coreOrb")
    assert n.page.get_attribute("#coreOrb", "title") == "Завершить запись и отправить"
    n.page.click("#coreOrb")
    n.wait_calls("POST", "/api/voice/stop")
    assert n.page.evaluate("window.__x || 0") == 0



def test_language_switch_ru_en_and_layout(nova):
    n = nova()
    # Default language is Russian
    assert n.page.get_attribute("html", "lang") == "ru"
    assert n.page.get_attribute('#langSwitch [data-lang="ru"]', "aria-pressed") == "true"
    assert "Главная" in n.page.inner_text("aside")

    # Switch to English and verify persistence across reload
    n.page.click('#langSwitch [data-lang="en"]')
    assert n.page.get_attribute("html", "lang") == "en"
    assert n.page.evaluate("localStorage.getItem('nova_lang')") == "en"
    assert n.page.get_attribute('#langSwitch [data-lang="en"]', "aria-pressed") == "true"
    assert "Home" in n.page.inner_text("aside")
    assert "3D Models" in n.page.inner_text("aside")
    assert "Part Prices" in n.page.inner_text("aside")

    n.page.reload()
    n.page.wait_for_selector("#screen-overview.active")
    assert n.page.get_attribute("html", "lang") == "en"
    assert n.page.inner_text('[data-screen="overview"]').strip() == "Home"

    # Check EN labels across screens, voice popover, profile drawer, and palette
    n.page.click("#settingsBtn")
    n.page.wait_for_selector("#wakeToggle")
    pop_text = n.page.inner_text("#settingsPopover")
    assert "Speak replies" in pop_text and "Wake-word activation" in pop_text
    n.page.keyboard.press("Escape")

    n.page.click('[data-drawer="profile"]')
    n.page.wait_for_selector("#prof-printer")
    assert "Save profile" in n.page.inner_text("#side-drawer")
    n.page.click("#side-drawer button:text-is('Close')")

    n.page.evaluate("openPalette()")
    n.page.wait_for_selector("#palette[open]")
    assert "Section" in n.page.inner_text("#paletteList")
    n.page.keyboard.press("Escape")

    n.page.evaluate("switchScreen('projects')")
    n.page.wait_for_selector("#estimateKaspiBtn")
    proj_text = n.page.inner_text("#project-detail")
    assert "Phases" in proj_text and "Parts" in proj_text and "Pinout" in proj_text

    n.page.evaluate("switchScreen('inventory')")
    n.page.wait_for_selector("#inv-tbody tr")
    assert "Add part" in n.page.inner_text("#screen-inventory")

    n.open_cad()
    n.page.wait_for_selector("#cad-inspect-box:not([hidden])")
    assert n.page.inner_text('[data-cad-mode="builder"]').strip() == "Builder"
    assert n.page.inner_text('[data-cad-mode="upload"]').strip() == "Upload"
    n.page.wait_for_function("document.getElementById('cad-dim-x').textContent.includes('60 mm')")
    inspect_text = n.page.inner_text("#cad-inspect-box")
    assert "Print check" in inspect_text and "watertight" in inspect_text

    n.page.evaluate("switchScreen('prices')")
    assert "Search Kaspi" in n.page.inner_text("#screen-prices")

    # Zero horizontal overflow in EN across 400, 900, and 1366 px on all screens
    for width in (400, 900, 1366):
        n.page.set_viewport_size({"width": width, "height": 900})
        for screen in ("overview", "chat", "projects", "cad", "prices", "inventory"):
            n.page.evaluate(f"switchScreen('{screen}')")
            n.page.wait_for_timeout(40)
            overflow = n.page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert overflow <= 1, f"EN overflow {overflow}px on {screen} at {width}px"

    # Switch back to Russian
    n.page.click('#langSwitch [data-lang="ru"]')
    assert n.page.get_attribute("html", "lang") == "ru"
    assert n.page.evaluate("localStorage.getItem('nova_lang')") == "ru"
    assert "Главная" in n.page.inner_text("aside")

    # XSS safety in EN mode
    nx = nova(xss=True)
    nx.page.click('#langSwitch [data-lang="en"]')
    nx.page.click('[data-drawer="profile"]')
    nx.page.wait_for_selector("#prof-printer")
    nx.page.click('[data-drawer="reminders"]')
    nx.page.wait_for_selector("#rem-repeat-inp")
    nx.page.click('[data-drawer="notes"]')
    nx.page.wait_for_selector("#note-name-inp")
    nx.page.click("#side-drawer button:text-is('Close')")
    nx.page.evaluate("switchScreen('projects')")
    nx.page.wait_for_selector("#project-detail")
    nx.page.evaluate("switchScreen('inventory')")
    nx.page.wait_for_selector("#inv-tbody tr")
    nx.page.evaluate("switchScreen('prices')")
    nx.page.fill("#analog-part", "SG90")
    nx.page.click("#analog-search-btn")
    nx.page.wait_for_selector(".offer-card")
    nx.page.evaluate("openPalette()")
    nx.page.wait_for_selector("#palette[open]")
    assert nx.page.evaluate("window.__x || 0") == 0
