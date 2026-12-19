import pytest
from ollama import Message


def say(text="", *calls):
    return Message(
        role="assistant",
        content=text,
        tool_calls=[Message.ToolCall(function=Message.ToolCall.Function(name=n, arguments=a)) for n, a in calls] or None,
    )


@pytest.fixture
def chat(srv, monkeypatch):
    def run(text, *replies):
        queue, seen = list(replies), []

        def fake(messages, use_tools=True):
            seen.append(use_tools)
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return type("R", (), {"message": item})()

        monkeypatch.setattr(srv, "call_ollama_chat", fake)
        srv.process_chat_worker(text, False)
        return srv.app_state["chat_log"][-1]["text"], seen

    return run


def test_tools_can_chain(srv, chat):
    reply, seen = chat(
        "создай проект и корпус",
        say("", ("create_project", {"name": "Робот"})),
        say("", ("generate_3d_model", {"name": "case", "project_slug": "Робот"})),
        say("Сделал"),
    )
    assert "Создал проект" in reply and "case.stl" in reply and seen == [True] * 2
    assert (srv.PROJECTS_DIR / "робот" / "models" / "case.stl").is_file()


def test_repeated_call_runs_once(srv, chat):
    call = ("manage_inventory", {"action": "add", "item_name": "SG90", "quantity": 2})
    chat("добавь", say("", call), say("", call), say("Ок"))
    assert srv._load_inventory_unlocked()[0]["quantity"] == 2


def test_rounds_are_limited(srv, chat):
    calls = [say("", ("list_inventory", {"query": str(i)})) for i in range(srv.MAX_TOOL_ROUNDS)]
    reply, seen = chat("x", *calls, say("Итог"))
    assert reply == "Итог" and seen == [True] * srv.MAX_TOOL_ROUNDS + [False]


def test_tool_failure_is_reported_to_model(srv, chat, monkeypatch):
    def boom():
        raise OSError("диск")

    monkeypatch.setitem(srv.AVAILABLE_TOOLS, "list_projects", boom)
    assert chat("x", say("", ("list_projects", {})), say("Не вышло"))[0] == "Не вышло"
    assert any("диск" in (m.get("content") or "") for m in srv.ollama_messages)


def test_model_error_rolls_back_and_frees_chat(srv, chat):
    srv.app_state["busy"] = True
    reply, _ = chat("x", TimeoutError("timed out"))
    assert "timed out" in reply and len(srv.ollama_messages) == 1 and srv.app_state["busy"] is False


def test_history_trimmed_by_whole_turns(srv):
    msgs = [{"role": "system", "content": "s"}]
    for i in range(6):
        msgs += [{"role": "user", "content": f"q{i}"}, say("", ("f", {})), {"role": "tool", "content": "x" * 3000}, say("a")]
    srv.trim_history(msgs)
    assert msgs[0]["role"] == "system" and msgs[1]["role"] == "user"
    assert msgs[1]["content"] == "q3" and len(msgs) == 13


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Найди аналоги SG90", None),
        ("найди в интернете датчик", None),
        ("найди файл отчёт", ("search_files", {"query": "отчёт", "folder": ""})),
        ("найди отчёт в загрузках", ("search_files", {"query": "отчёт", "folder": "downloads"})),
        ("открой файл a.txt", ("open_file", {"file_path": "a.txt"})),
    ],
)
def test_fallback(srv, text, expected):
    assert srv.fallback_tool_from_text(text) == expected
