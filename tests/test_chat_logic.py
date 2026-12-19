"""Когда Nova отвечает сразу, без второго прохода модели, и что она не принимает от модели на веру."""
import pytest

from calculator import evaluate
from chat_logic import drop_false_claims, drop_invented, fix_args, lost_result, ready_reply, wrong_tool


def call(name, result="Готово."):
    return name, {}, result


@pytest.mark.parametrize(
    "text,tools,ready",
    [
        ("напомни через 20 минут выключить принтер", ["set_reminder"], True),
        ("покажи инвентарь", ["list_inventory"], True),
        ("чего не хватает для робота?", ["check_project_inventory"], True),
        ("найди, где дешевле купить SG90", ["find_part_analogs"], True),
        ("добавь 2 серво и 10 винтов", ["manage_inventory", "manage_inventory"], True),
        # осталось несделанное или нужен вывод
        ("добавь 2 серво и 10 винтов", ["manage_inventory"], False),
        ("создай проект и корпус", ["create_project"], False),
        ("создай проект и корпус", ["create_project", "generate_3d_model"], True),
        ("добавь SG90 в инвентарь, потом напомни купить винты", ["manage_inventory"], False),
        ("покажи инвентарь и скажи, хватит ли на робота", ["list_inventory"], False),
        ("какие детали лучше взять?", ["list_inventory"], False),
        ("есть ли дома SG90?", ["list_inventory"], False),
        ("привет", [], False),
    ],
)
def test_ready_reply(text, tools, ready):
    assert bool(ready_reply(text, [call(t) for t in tools])) is ready


def test_failure_goes_back_to_model():
    assert ready_reply("открой файл отчёт", [call("open_file", "Файл «отчёт» не найден в разрешённых папках.")]) is None


def test_invented_details_are_dropped():
    args = {"action": "add", "item_name": "SG90", "location": "шкаф", "notes": "для робота"}
    assert drop_invented("manage_inventory", args, ["добавь 2 SG90"]) == {"action": "add", "item_name": "SG90"}
    kept = {"item_name": "ESP32", "location": "синяя коробка"}
    assert drop_invented("manage_inventory", kept, ["3 платы ESP32, лежат в синей коробке"]) == kept
    assert "specs" not in drop_invented("find_part_analogs", {"part_name": "SG90", "specs": "1.5 кгс·см, 4.8 В"}, ["найди SG90"])


def test_typical_argument_mistakes_are_fixed():
    box = {"name": "датчик", "shape": "box", "wall": 2}
    assert fix_args("generate_3d_model", box, ["сделай корпус 70 на 50"])["shape"] == "enclosure"
    assert fix_args("generate_3d_model", box, ["сделай сплошной брусок"])["shape"] == "box"
    assert fix_args("create_note", {"filename": "pечать", "content": "PLA, ESP32 и винт M3"}, [""]) == {"filename": "печать", "content": "PLA, ESP32 и винт M3"}


def test_latin_p_in_russian_words():
    said = ["запиши pезистор, то есть резистор, и печать"]
    assert fix_args("create_note", {"content": "pезистор, pечать, PLA"}, said)["content"] == "резистор, печать, PLA"


def test_calculator_counts_and_refuses_code():
    assert evaluate("V = 40*30*50/1000; t = V/6").splitlines()[-1] == "t = V/6 = 10"
    assert evaluate("4,7*2") == "4.7*2 = 9.4"
    assert evaluate("need = 0.08*48; ok = 3 >= need").endswith("= нет")
    for bad in ('__import__("os").system("x")', "9**9**9", "a+1", "(1).real", "1/0", ""):
        with pytest.raises((ValueError, SyntaxError, ArithmeticError)):
            evaluate(bad)


def test_distorted_calculator_result_is_noticed():
    calls = [call("calculate", "85 / 1000 * 8000 = 680")]
    assert lost_result("Пластик стоит 6800 тенге.", calls) == "85 / 1000 * 8000 = 680"
    assert not lost_result("Пластик стоит 680 тенге.", calls)
    assert not lost_result("Нужно 3 200 шагов.", [call("calculate", "s = 200*16 = 3200")])
    assert not lost_result("Около 30 граммов, ток 0,93 А.", [call("calculate", "m = 0.0305 = 0.0305")])
    assert not lost_result("Не хватит.", [call("calculate", "ok = have >= need = нет")])
    assert not lost_result("Нужно 2,4, а есть 1,8: не поднимет.", [call("calculate", "m = 0.3*8 = 2.4\nhave = 1.8 = 1.8\nm/have = 1.33333")])
    assert not lost_result("Любой ответ.", [])


def test_context_is_added_only_when_relevant(srv):
    srv.create_project("Робот-манипулятор")
    sent = lambda text: srv._with_context([{"role": "system", "content": "s"}, {"role": "user", "content": text}])[-1]["content"]
    assert sent("запиши заметку про печать: сопло 210") == "запиши заметку про печать: сопло 210"
    assert "Сейчас" in sent("какая сегодня дата?") and "Проекты" not in sent("какая сегодня дата?")
    assert "Робот-манипулятор" in sent("чего не хватает для робота?")


def test_distorted_result_is_rewritten(srv, monkeypatch):
    from test_chat import say

    queue = [say("", ("calculate", {"expression": "85/1000*8000"})), say("Стоит 6800 тенге."), say("Стоит 680 тенге.")]
    monkeypatch.setattr(srv, "call_ollama_chat", lambda m, use_tools=True: type("R", (), {"message": queue.pop(0)})())
    srv.process_chat_worker("сколько стоит 85 грамм?", False)
    assert srv.app_state["chat_log"][-1]["text"] == "Стоит 680 тенге."
    assert srv.ollama_messages[-1]["content"] == "Стоит 680 тенге."


def test_false_claims_are_removed():
    text = "Бак 60 литров, это 10 минут.\n\nСделал расчёт и записал результат в заметку `бак.txt`."
    assert drop_false_claims(text, []) == "Бак 60 литров, это 10 минут."
    assert drop_false_claims(text, [call("create_note", "ok")]) == text


def test_price_question_does_not_open_a_website(srv, monkeypatch):
    from test_chat import say

    queue = [say("", ("open_website", {"url_or_query": "kaspi.kz"})), say("", ("find_part_analogs", {"part_name": "SG90"}))]
    monkeypatch.setattr(srv, "call_ollama_chat", lambda m, use_tools=True: type("R", (), {"message": queue.pop(0)})())
    ran = []
    monkeypatch.setattr(srv, "run_tool", lambda name, args: ran.append(name) or "Нашёл на Kaspi предложений: 2.")
    srv.process_chat_worker("сколько стоит SG90 на Kaspi?", False)
    assert ran == ["find_part_analogs"]
    assert not wrong_tool("open_website", "открой kaspi.kz") and not wrong_tool("open_website", "загугли цену SG90")


def test_lookup_before_change_does_not_need_retelling():
    calls = [call("get_project", "Проект: Робот"), call("update_project_phase", "Этап #1 выполнен.")]
    assert ready_reply("отметь первый этап робота выполненным", calls) == "Этап #1 выполнен."


@pytest.mark.parametrize("raw", ["SG90 - 4 штуки", "SG90 x4", "SG90 (4 шт.)", "SG90: 4 шт", "4 шт SG90", "SG90 4 штуки", "SG90 — 4"])
def test_part_quantity(srv, raw):
    assert srv._parse_part_entry(raw) == {"name": "SG90", "quantity": 4, "notes": ""}


def test_part_name_keeps_its_numbers(srv):
    assert srv._parse_part_entry("блок питания 5 В") == {"name": "блок питания 5 В", "quantity": 1, "notes": ""}


def test_model_knows_date_and_projects_but_history_stays_clean(srv, monkeypatch):
    srv._create_project_record("Роборука")
    sent = []

    def chat(**kw):
        sent.append(kw)
        for text in ("Сегодня ", "суббота"):
            yield srv.ollama.ChatResponse(message=srv.ollama.Message(role="assistant", content=text))
            drafts.append(srv.app_state["draft"])

    drafts = []
    monkeypatch.setattr(srv.ollama_client, "chat", chat)
    srv.process_chat_worker("какой сегодня день и какие проекты?", False)
    asked = sent[0]["messages"][-1]["content"]
    assert srv.datetime.now().strftime("%d.%m.%Y") in asked and "Роборука" in asked
    assert srv.ollama_messages[1]["content"] == "какой сегодня день и какие проекты?"
    assert srv.app_state["chat_log"][-1]["text"] == "Сегодня суббота"
    assert drafts == ["Сегодня ", "Сегодня суббота"] and srv.app_state["draft"] == ""


def test_tool_descriptions_reach_the_model(srv):
    from ollama._utils import convert_function_to_tool

    for name, func in srv.AVAILABLE_TOOLS.items():
        tool = convert_function_to_tool(func).function
        assert tool.description, name
        for field, prop in (tool.parameters.properties or {}).items():
            assert prop.description or name in ("open_app", "read_note", "search_files", "open_file"), f"{name}.{field}"


def test_claim_without_action_is_challenged(srv, monkeypatch):
    """«Записал», но инструмент не вызван: Nova просит модель сделать на самом деле."""
    from test_chat import say

    queue = [say("Слушаю, записываю."), say("", ("create_note", {"filename": "печать", "content": "сопло 210"}))]
    asked = []

    def fake(messages, use_tools=True):
        asked.append(messages[-1]["content"])
        return type("R", (), {"message": queue.pop(0)})()

    monkeypatch.setattr(srv, "call_ollama_chat", fake)
    srv.process_chat_worker("запиши заметку про печать: сопло 210", False)
    assert (srv.NOTES_DIR / "печать.txt").read_text(encoding="utf-8") == "сопло 210"
    assert srv.app_state["chat_log"][-1]["text"] == "Сохранил заметку «печать.txt»."
    assert asked[1] == srv.NOTHING_DONE and all(m.get("content") != srv.NOTHING_DONE for m in srv.ollama_messages)


def test_needs_calculation():
    from chat_logic import needs_calculation

    for q in (
        "Шестерня на 12 зубьев крутит шестерню на 48 зубьев. Мотор даёт 600 об/мин и момент 0,5 кг·см.",
        "Мотор 200 шагов на оборот, микрошаг 1/16, шкив GT2 на 20 зубьев. Сколько шагов на 35 мм?",
        "Аккумулятор 2200 мА·ч питает ESP32 (80 мА) и 4 светодиода по 15 мА. Хватит ли заряда на 18 часов?",
        "Прямоугольная заготовка 80×50×20 мм из PLA (1,24 г/см³) с заполнением 25%. Хватит ли 30 г и сколько стоит при 9000 тенге за кг?",
        "Какой резистор нужен для светодиода 2 В 20 мА от 12 В?",
        "Сколько будет 17 * 24?",
    ):
        assert needs_calculation(q), q

    for q in (
        "Сделай корпус 70×50×30 мм со стенкой 2,5 мм",
        "Сколько стоит SG90 на Kaspi?",
        "Добавь 2 SG90 и 10 винтов в инвентарь",
        "Посчитай резистор 2 В 20 мА от 12 В и запиши в заметку",
        "Чем отличается PLA от PETG?",
        "Сколько стоит 85 грамм?",
    ):
        assert not needs_calculation(q), q


def test_calculator_extended_syntax_and_safety():
    assert evaluate("print(2+2)") == "print(2+2) = 4"
    assert evaluate("pow(2, 10)") == "pow(2, 10) = 1024"
    assert evaluate("math.sqrt(9)") == "math.sqrt(9) = 3"
    assert float(evaluate("math.pi").rpartition(" = ")[2]) == pytest.approx(3.14159)
    assert evaluate("a = 5; a if a > 0 else 0").endswith("= 5")
    assert evaluate("1 < 2 < 3") == "1 < 2 < 3 = да"
    assert evaluate("2 == 2") == "2 == 2 = да"
    for bad in ("pow(9, 999)", "math.__name__", "os.system('x')"):
        with pytest.raises((ValueError, SyntaxError, ArithmeticError)):
            evaluate(bad)


def test_lost_result_checks_final_step_and_all_calls():
    multi = [call("calculate", "V = 8*5*2 = 80\nm = V*1.24*0.25 = 24.8\ncost = m/1000*9000 = 223.2")]
    assert lost_result("Объём 80 см³, масса 24,8 г, цена 2232 тенге.", multi) == "cost = m/1000*9000 = 223.2"
    assert not lost_result("Объём 80 см³, масса 24,8 г, цена 223,2 тенге.", multi)

    two = [call("calculate", "n2 = 600*12/48 = 150"), call("calculate", "M2 = 0.5*48/12 = 2")]
    assert lost_result("Обороты 1500 об/мин, момент 2 кг·см.", two) == "n2 = 600*12/48 = 150"
    assert not lost_result("Обороты 150 об/мин, момент 2 кг·см.", two)

    # Не путать 0.2 Вт с 20 мА без процентов/см в ответе
    power = [call("calculate", "P = (12-2)*0.02 = 0.2")]
    assert lost_result("Ток 20 мА, мощность 2 Вт.", power) == "P = (12-2)*0.02 = 0.2"
    assert not lost_result("Запас 20% от мощности.", power)


def test_chat_request_uses_focused_think_for_pure_calc(srv):
    calc_q = {"role": "user", "content": "Сколько будет 17 * 24?"}
    req1 = srv._chat_request([{"role": "system", "content": "s"}, calc_q], use_tools=True)
    assert req1["think"] is True and req1["tools"] == [srv.calculate]

    req2 = srv._chat_request(
        [
            {"role": "system", "content": "s"},
            calc_q,
            {"role": "tool", "tool_name": "calculate", "content": "17*24 = 408"},
        ],
        use_tools=True,
    )
    assert req2["think"] is False and req2["tools"] == [srv.calculate]

    plain_req = srv._chat_request(
        [{"role": "system", "content": "s"}, {"role": "user", "content": "Чем отличается PLA от PETG?"}],
        use_tools=True,
    )
    assert plain_req["think"] is False and len(plain_req["tools"]) == len(srv.AVAILABLE_TOOLS)


def test_pure_calc_without_tool_is_nudged(srv, monkeypatch):
    from test_chat import say

    queue = [
        say("400"),
        say("", ("calculate", {"expression": "17*24"})),
        say("17 * 24 = 408."),
    ]
    asked = []

    def fake(messages, use_tools=True):
        asked.append(messages[-1]["content"])
        return type("R", (), {"message": queue.pop(0)})()

    monkeypatch.setattr(srv, "call_ollama_chat", fake)
    srv.process_chat_worker("Сколько будет 17 * 24?", False)
    assert srv.app_state["chat_log"][-1]["text"] == "17 * 24 = 408."
    assert asked[1] == srv.NEED_CALCULATE
    assert all(m.get("content") != srv.NEED_CALCULATE for m in srv.ollama_messages)
