import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def srv(tmp_path, monkeypatch):
    """Сервер с временными папками: настоящие данные пользователя не затрагиваются."""
    # Папки подменяются до импорта, потому что server.py создаёт их при загрузке
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    sys.modules.pop("server", None)
    import server

    assert server.PROJECTS_DIR == home / "NovaProjects"
    monkeypatch.setattr(server, "ask_confirmation", lambda text: True)
    monkeypatch.setattr(server, "warm_up_model", lambda: None)
    yield server
    sys.modules.pop("server", None)


@pytest.fixture
def client(srv):
    from fastapi.testclient import TestClient

    return TestClient(srv.app, base_url="http://127.0.0.1:8000")
