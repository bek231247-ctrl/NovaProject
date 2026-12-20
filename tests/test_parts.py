"""Готовые детали: геометрия, проверки, правки словами и то, что Nova не выдумывает размеры."""
import base64
import io
import json

import pytest
import trimesh

import parts
from chat_logic import asks_for_part, fix_args, ready_reply, wrong_tool

NEEDED = {"case": "width=70; depth=40", "clamp": "diameter=25", "standoff": "height=15", "gear": "teeth=24", "plate": "width=80; depth=50"}


def make(part, text=""):
    return parts.build(part, parts.read_params(part, text)[0])


def mesh(result):
    return trimesh.load(io.BytesIO(parts.to_stl(result)), file_type="stl")


def hit(solid, x, y, z):
    """Есть ли пластик в точке."""
    return not (solid ^ parts._box(0.2, 0.2, 0.2, (x, y, z - 0.1))).is_empty()


@pytest.mark.parametrize("part", parts.PARTS)
def test_every_part_is_printable(part):
    m = mesh(make(part, NEEDED.get(part, "")))
    assert m.is_watertight and m.is_winding_consistent and m.volume > 0
    assert len(m.split(only_watertight=False)) == (2 if part == "case" else 1)  # корпус и крышка
    assert m.bounds[0][2] == pytest.approx(0, abs=1e-3)


@pytest.mark.parametrize("part", parts.PARTS)
@pytest.mark.parametrize("edge", ["lo", "hi"])
def test_extreme_sizes_build_or_explain(part, edge):
    values = {p.key: getattr(p, edge) for p in parts.PARTS[part].params if not p.options and not isinstance(p.default, bool)}
    try:
        assert mesh(parts.build(part, values)).is_watertight
    except parts.NeedInfo as e:
        assert str(e)


@pytest.mark.parametrize("part", NEEDED)
def test_missing_size_is_asked_not_guessed(part):
    with pytest.raises(parts.NeedInfo, match="Не хватает"):
        parts.build(part, {})


def test_words_units_and_screws_are_understood():
    values, problems = parts.read_params("case", "Плата: ESP32; usb=USB-C; высота=3 см; щели=да; винты крышки=М2.5; цвет=синий")
    assert values == {"board": "esp32", "usb": "type-c", "height": 30, "vents": True, "screw": "M2.5"}
    assert len(problems) == 1 and "цвет" in problems[0]
    assert parts.read_params("bracket", "hole=M4")[0] == {"hole": 4.5}
    assert parts.read_params("case", "height=+5", {"height": 25})[0]["height"] == 30
    assert parts.read_params("case", "height=-5 мм", {"height": 25})[0]["height"] == 20


def test_case_fits_board_and_fixes_height():
    r = make("case", "board=esp32; usb=type-c; height=8; width=30")
    assert r.params["width"] >= 56 and r.params["height"] > 8
    assert any("не помещалась" in n for n in r.notes) and any("упирался" in n for n in r.notes)
    assert any("винт" in n for n in r.notes)


def test_holes_are_real():
    plate = make("plate", "width=80; depth=50; hole=5")
    assert not hit(plate.solid, 40 - 5.5, 25 - 5.5, 2) and hit(plate.solid, 0, 0, 2)
    nema = make("nema17").solid.translate([0, 25, 0])  # сборка центрирует деталь, возвращаем пластину к Y=0
    assert all(not hit(nema, x, 2.5, 27.5 + z) for x in (-15.5, 15.5) for z in (-15.5, 15.5))
    assert not hit(nema, 0, 2.5, 27.5) and hit(nema, 20, 2.5, 27.5)


def test_gears_mesh_without_collision():
    """Пара на расчётном расстоянии крутится и не врезается зубьями."""
    a, b = parts._gear_shape(1.5, 20), parts._gear_shape(1.5, 31)
    for step in range(6):
        turn = step * 3.0
        left = a.rotate(turn)
        right = b.rotate(180 + 180 / 31 - turn * 20 / 31).translate([1.5 * 51 / 2, 0])
        assert (left ^ right).area() < 0.05


def test_problems_are_reported():
    assert any("не помещается на стол" in n for n in make("hook", "reach=120; height=250; wall=15").notes) is False
    assert any("не помещается на стол" in n for n in make("case", "width=230; depth=200; height=60").notes)
    assert any("17 зубьев" in n for n in make("gear", "teeth=12").notes)
    assert any("не подходит" in n for n in make("bracket", "wall=900").notes)
    with pytest.raises(parts.NeedInfo):
        make("gear", "teeth=8; module=0.5; bore=20")


def test_design_and_change_by_words(srv):
    text = srv.design_part("case", "датчик", "board=esp32; usb=type-c")
    assert text.startswith("Собрал деталь «датчик.stl»") and "Взял сам:" in text
    assert srv.app_state["new_model"]["filename"] == "датчик.stl"
    saved = srv.PROJECTS_DIR / "_general" / "models" / "датчик.json"
    assert json.loads(saved.read_text(encoding="utf-8"))["params"]["height"] == 25
    text = srv.change_3d_model("height=+5; vents=да")
    assert "высота внутри 25 → 30" in text and "щели для воздуха нет → да" in text
    srv.design_part("gear", "шестерня", "teeth=20")
    gear = saved.with_name("шестерня.json")
    before = gear.read_bytes()
    assert "оставил прежней" in srv.change_3d_model("bore=60", "шестерня") and gear.read_bytes() == before
    assert "Не хватает" in srv.design_part("gear", "шестерня", "")
    assert "вида «шляпа» нет" in srv.design_part("шляпа")


def test_simple_shape_over_part_forgets_old_params(srv):
    srv.design_part("hook", "a")
    srv._build_trimesh_model("a", shape="box", overwrite=True)
    assert "менять пока нечего" in srv.change_3d_model("height=+5")


def test_existing_file_is_not_overwritten_silently(srv, monkeypatch):
    srv.design_part("hook", "крючок")
    path = srv.PROJECTS_DIR / "_general" / "models" / "крючок.stl"
    before = path.read_bytes()
    monkeypatch.setattr(srv, "ask_confirmation", lambda text: False)
    assert "не сохранил" in srv.design_part("hook", "крючок", "reach=80") and path.read_bytes() == before


def test_sizes_the_user_did_not_say_are_dropped():
    args = {"part": "case", "params": "board=esp32; width=80; height=3; usb=type-c; screw=M3"}
    assert fix_args("design_part", args, ["корпус для esp32 высотой 3 см с usb-c"])["params"] == "board=esp32; height=3 см; usb=type-c"
    args = {"part": "clamp", "params": "diameter=25; width=20"}
    assert fix_args("design_part", args, ["хомут на трубу 25 мм"])["params"] == "diameter=25"
    assert fix_args("design_part", args, ["хомут на трубу двадцать пять миллиметров"])["params"] == args["params"]


def test_reply_carries_the_model(srv, monkeypatch):
    from test_chat import say

    queue = [say("", ("design_part", {"part": "hook", "name": "крючок"}))]
    monkeypatch.setattr(srv, "call_ollama_chat", lambda m, use_tools=True: type("R", (), {"message": queue.pop(0)})())
    srv.process_chat_worker("сделай крючок на стену", False)
    last = srv.app_state["chat_log"][-1]
    assert last["model"]["filename"] == "крючок.stl" and srv.app_state["new_model"] is None


def test_parts_api(client):
    catalog = client.get("/api/models/catalog").json()["parts"]
    assert [p["key"] for p in catalog] == list(parts.PARTS)
    body = {"part": "gear", "params": {"teeth": "20", "bore": "5"}, "name": "g"}
    res = client.post("/api/models/preview", json=body).json()
    assert trimesh.load(io.BytesIO(base64.b64decode(res["stl"])), file_type="stl").is_watertight
    assert client.get("/api/models").json()["models"] == []  # просмотр ничего не сохраняет
    assert client.post("/api/models/part", json=body).status_code == 200
    assert client.post("/api/models/part", json=body).status_code == 409
    assert client.post("/api/models/preview", json={"part": "gear"}).status_code == 422
    assert client.post("/api/models/preview", json={"part": "x"}).status_code == 404
    assert [m["filename"] for m in client.get("/api/models").json()["models"]] == ["g.stl"]


def test_centimetres_are_not_lost():
    args = {"part": "plate", "params": "width=10; depth=6; hole=5"}
    assert fix_args("design_part", args, ["пластина 10 на 6 см с отверстиями 5 мм"])["params"] == "width=10 см; depth=6 см; hole=5"
    done = {"part": "plate", "params": "width=100; depth=6 см"}
    assert fix_args("design_part", done, ["пластина 10 на 6 см"])["params"] == "width=100; depth=6 см"
    assert fix_args("generate_3d_model", {"shape": "box", "width": 3}, ["брусок шириной 3 см"])["width"] == 30


def test_board_and_port_are_taken_from_the_request():
    args = {"part": "case корпус (board=esp32, usb=type-c)", "params": "vents=да; ears=да; wall=3"}
    got = fix_args("design_part", args, ["сделай корпус для ESP32 с вырезом под USB-C и креплением на стену"])["params"]
    assert got == "ears=да; board=esp32; usb=usb-c"
    assert parts.read_params("case", got)[0] == {"ears": True, "board": "esp32", "usb": "type-c"}
    assert fix_args("design_part", {"part": "hook", "params": "hole=M4"}, ["крючок"])["params"] == ""
    assert fix_args("design_part", {"part": "hook", "params": "hole=M4"}, ["крючок под М4"])["params"] == "hole=M4"


def test_part_kind_is_found_in_copied_description(srv):
    assert srv.design_part("tray органайзер (width, depth)", "ящик").startswith("Собрал")


def test_part_is_built_even_if_model_only_talks(srv, monkeypatch):
    from test_chat import say

    def reply(*queue):
        queue = list(queue)
        monkeypatch.setattr(srv, "call_ollama_chat", lambda m, use_tools=True: type("R", (), {"message": queue.pop(0)})())

    reply(say("Сделал подставку!"), say("Готово, подставка сделана."))
    srv.process_chat_worker("сделай подставку под телефон", False)
    assert "model" in srv.app_state["chat_log"][-1]
    reply(say("", ("design_part", {"part": "ваза"})), say("Сделал вазу 10 см."))
    srv.process_chat_worker("сделай вазу", False)
    assert "Сделал" not in srv.app_state["chat_log"][-1]["text"] and "нет" in srv.app_state["chat_log"][-1]["text"]


def test_part_words():
    assert asks_for_part("нужен хомут на трубу") == "clamp" and asks_for_part("сделай корпус под подшипник 608") == "bearing"
    assert not asks_for_part("чем крючок лучше гвоздя?")
    assert wrong_tool("create_project", "спроектируй уголок 50 на 50") and not wrong_tool("create_project", "создай проект с корпусом")


def test_two_verbs_about_one_model_need_no_retelling():
    done = ("change_3d_model", {}, "Обновил «a.stl»: высота 25 → 30.")
    assert ready_reply("сделай его выше на 5 мм и добавь щели", [done]) == done[2]
    assert ready_reply("сделай его выше и добавь заметку", [done]) is None


def test_confirmations_aligned_for_read_note_and_mutating_tools(srv, monkeypatch):
    (srv.NOTES_DIR / "тест.txt").write_text("секрет", encoding="utf-8")
    srv.create_project("Тест", phases="этап 1", parts="ESP32 x1")
    srv.design_part("hook", "крючок")

    asked = []
    monkeypatch.setattr(srv, "ask_confirmation", lambda desc: asked.append(desc) or False)

    # read_note НЕ спрашивает подтверждение
    assert "секрет" in srv.read_note("тест")
    assert asked == []

    # update_project_phase, manage_project_parts и change_3d_model спрашивают и уважают отказ
    assert "отменено" in srv.update_project_phase("Тест", phase_number=1, done=True)
    assert "отменено" in srv.manage_project_parts("Тест", "add", "SG90", 2)
    assert "отменено" in srv.change_3d_model("reach=80", "крючок")
    assert len(asked) == 3


def test_new_parts_aliases_and_inspect_stl(srv, client):
    assert asks_for_part("сделай муфту с вала 5 мм на вал 8 мм") == "coupler"
    assert asks_for_part("нужен держатель 18650 на 2 ячейки") == "battery18650"
    assert asks_for_part("спроектируй крепление для hc-sr04") == "hcsr04"
    assert asks_for_part("сделай крепление экрана oled 0.96") == "oled"
    assert asks_for_part("нужна кабельная клипса на 3 канала") == "clip"

    # Проверка coupler через read_params (порядок вал 1 / вал 2 до вал)
    vals, probs = parts.read_params("coupler", "вал 1=6; вал 2=10")
    assert vals == {"shaft1": 6.0, "shaft2": 10.0} and probs == []

    # Проверка inspect_stl на нормальной модели и на огромной (не влезает на стол)
    srv.design_part("coupler", "муфта", "shaft1=5; shaft2=8")
    stl_path = srv.PROJECTS_DIR / "_general" / "models" / "муфта.stl"
    info = parts.inspect_stl(stl_path, bed=(256, 256, 256))
    assert info["watertight"] and info["fits_bed"] and info["triangles"] > 0 and info["volume_cm3"] > 0
    big_info = parts.inspect_stl(stl_path, bed=(10, 10, 10))
    assert not big_info["fits_bed"] and any("не помещается" in w.lower() for w in big_info["warnings"])

    res = client.get("/api/models/inspect?project_slug=_general&filename=муфта.stl")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] and body["watertight"] and body["fits_bed"] and body["estimated_cost_kzt"] >= 0
    assert client.get("/api/models/inspect?project_slug=_general&filename=нет.stl").status_code == 404
