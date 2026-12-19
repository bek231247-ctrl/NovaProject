import sys

import pytest

import marketplace_search

OFFER = {"title": "SG90 [9G]", "url": "https://kaspi.kz/shop/p/1", "price": 791, "currency": "₸", "store": "Kaspi", "delivery_text": "Завтра"}


def test_cached_search_is_saved_once(srv, client, monkeypatch):
    scraped = []

    def scrape(*args):
        scraped.append(args[0])
        return [{**OFFER, "price_kzt": 791, "delivery_days": 1}], None

    monkeypatch.setattr(marketplace_search, "_SEARCH_CACHE", {})
    monkeypatch.setattr(marketplace_search, "_scrape_single_store_thread", scrape)
    for _ in range(2):
        assert client.post("/api/analogs/search", json={"part_name": "SG90"}).json()["best_price"]["price"] == 791
    assert scraped == ["Kaspi"]
    entries = client.get("/api/analogs").json()["entries"]
    assert len(entries) == 1
    assert entries[0]["heading"].startswith("SG90 (") and OFFER["url"] in entries[0]["lines"][0]


def no_offers(part_name, **kw):
    return {"query": part_name, "items": [], "store_links": marketplace_search.build_store_links(part_name)}


def test_chat_search_gives_prices_not_links(srv, monkeypatch):
    fast = {**OFFER, "title": "SG90 быстрый", "url": "https://kaspi.kz/shop/p/2", "price": 12490, "delivery_text": "Сегодня"}
    found = {"query": "SG90", "items": [OFFER, fast], "best_price": OFFER, "fastest_delivery": fast, "store_links": marketplace_search.build_store_links("SG90")}
    monkeypatch.setattr(srv, "search_marketplaces", lambda **kw: found)
    reply = srv.find_part_analogs("SG90")
    assert "791 ₸, доставка: Завтра" in reply and "12 490 ₸, доставка: Сегодня" in reply and "[Ozon](https://" in reply
    assert "Самое выгодное" in (srv.PROJECTS_DIR / "_general" / "analogs.md").read_text(encoding="utf-8")


def test_saved_analogs_newest_first_and_safe_slug(srv, client, monkeypatch):
    monkeypatch.setattr(srv, "search_marketplaces", no_offers)
    for part in ("A", "B"):
        srv.find_part_analogs(part)
    assert [e["heading"][0] for e in client.get("/api/analogs").json()["entries"]] == ["B", "A"]
    (srv.HOME_DIR / "analogs.md").write_text("## secret\n- x", encoding="utf-8")
    assert "secret" not in client.get("/api/analogs", params={"project_slug": ".."}).text


def speak(srv, monkeypatch, synth_ok):
    """Прогоняет одну фразу через настоящий цикл озвучки без звука."""

    class OnePhrase:
        items = [("Привет", None)]

        def get(self):
            if not self.items:
                raise KeyboardInterrupt
            return self.items.pop()

        def task_done(self):
            pass

    OnePhrase.items = [("Привет", None)]
    played = []
    monkeypatch.setitem(sys.modules, "pyttsx3", None)
    monkeypatch.setattr(srv, "tts_queue", OnePhrase())
    monkeypatch.setattr(srv, "_probe_winrt_pavel", lambda: "Microsoft Pavel")
    monkeypatch.setattr(srv, "_synthesize_winrt_wav", lambda *a: True)
    monkeypatch.setattr(srv.winsound, "PlaySound", lambda *a: played.append("pavel"))
    monkeypatch.setattr(srv, "_play_mp3_winmm", lambda *a: played.append("eleven") or True)

    def urlopen(*a, **kw):
        if synth_ok:
            import io

            return io.BytesIO(b"mp3")
        raise srv.urllib.error.HTTPError("u", 401, "no", None, None)

    monkeypatch.setattr(srv.urllib.request, "urlopen", urlopen)
    with pytest.raises(KeyboardInterrupt):
        srv.tts_worker_loop()
    return played


@pytest.mark.skipif(sys.platform != "win32", reason="озвучка работает только в Windows")
@pytest.mark.parametrize(
    "key,ok,played,label",
    [
        ("k", True, ["eleven"], "ElevenLabs"),
        ("k", False, ["pavel"], "Microsoft Pavel (WinRT): ElevenLabs не сработал (HTTP 401)"),
        ("", False, ["pavel"], "Microsoft Pavel (WinRT)"),
    ],
)
def test_voice_label_tells_the_truth(srv, client, monkeypatch, key, ok, played, label):
    monkeypatch.setenv("ELEVENLABS_API_KEY", key)
    monkeypatch.setattr(srv, "ELEVENLABS_API_KEY", key)
    assert speak(srv, monkeypatch, ok) == played
    assert client.get("/api/state").json()["tts_voice"] == label


def test_env_file(srv, tmp_path, monkeypatch):
    monkeypatch.setenv("NOVA_T1", "из системы")
    monkeypatch.delenv("NOVA_T2", raising=False)
    env = tmp_path / ".env"
    env.write_text('# комментарий\nNOVA_T1=из файла\nNOVA_T2="C:\\Bambu Studio\\b.exe"\n', encoding="utf-8")
    srv.load_env_file(env)
    assert srv.os.environ["NOVA_T1"] == "из системы"
    assert srv.os.environ["NOVA_T2"] == "C:\\Bambu Studio\\b.exe"
    monkeypatch.delenv("NOVA_T2")
