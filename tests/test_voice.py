"""Автоопределение конца фразы (VAD), ключевое слово и голосовые маршруты."""
import threading
import time

import numpy as np
import pytest

import voice


def _tone(seconds: float, amp: int) -> list[np.ndarray]:
    """Синтетический поток кадров 30 мс заданной амплитуды."""
    count = int(round(seconds / (voice.FRAME_MS / 1000.0)))
    t = np.arange(voice.FRAME_SAMPLES, dtype=np.float32) / voice.SAMPLE_RATE
    wave = (np.sin(2 * np.pi * 440.0 * t) * amp).astype(np.int16)
    return [wave.copy() for _ in range(count)]


def test_vad_auto_stops_on_silence_and_keeps_preroll():
    pre = _tone(0.5, 40)
    speech = _tone(1.0, 2000)
    tail = _tone(5.0, 40)
    started = []

    pcm, err = voice.extract_utterance_from_frames(
        pre + speech + tail,
        silence_seconds=1.2,
        initial_timeout=5.0,
        max_seconds=30.0,
        on_speech_start=lambda: started.append(True),
    )
    assert err is None and pcm is not None
    assert started == [True]
    # Должен сохранить pre-roll (~0.45 с) + речь (1.0 с) + короткий хвост (~0.24 с), но не все 5 с тишины
    duration = len(pcm) / 2 / voice.SAMPLE_RATE
    assert 1.3 <= duration <= 2.1


def test_vad_handles_long_phrase_without_truncation():
    pre = _tone(0.4, 30)
    speech = _tone(14.0, 2200)
    tail = _tone(2.0, 30)

    pcm, err = voice.extract_utterance_from_frames(
        pre + speech + tail,
        silence_seconds=1.2,
        initial_timeout=5.0,
        max_seconds=30.0,
    )
    assert err is None and pcm is not None
    duration = len(pcm) / 2 / voice.SAMPLE_RATE
    assert duration >= 14.0


def test_vad_adapts_to_ambient_noise():
    hum = _tone(1.0, 350)  # RMS ~247, выше MIN_NOISE_FLOOR
    speech = _tone(0.8, 3000)
    tail = _tone(2.0, 350)

    # Только фоновый шум — речь не срабатывает
    pcm_hum, err_hum = voice.extract_utterance_from_frames(hum + tail, silence_seconds=1.0, initial_timeout=2.0)
    assert pcm_hum is None and err_hum

    # На фоне того же шума нормальная речь уверенно выделяется
    pcm, err = voice.extract_utterance_from_frames(hum + speech + tail, silence_seconds=1.0, initial_timeout=3.0)
    assert err is None and pcm is not None


def test_vad_stop_event_and_cancel_event():
    stop_ev = threading.Event()
    frames = _tone(0.5, 30) + _tone(0.6, 2000)

    def gen_stop():
        for i, f in enumerate(frames):
            if i == len(frames) - 1:
                stop_ev.set()
            yield f
        for f in _tone(10.0, 2000):
            yield f

    pcm, err = voice.extract_utterance_from_frames(gen_stop(), silence_seconds=1.5, stop_event=stop_ev)
    assert err is None and pcm is not None
    assert len(pcm) / 2 / voice.SAMPLE_RATE < 2.0

    cancel_ev = threading.Event()
    cancel_ev.set()
    pcm_c, err_c = voice.extract_utterance_from_frames(frames, cancel_event=cancel_ev)
    assert pcm_c is None and err_c == "Запись отменена."


def test_vad_rejects_short_burst():
    frames = _tone(0.5, 20) + _tone(0.12, 2500) + _tone(2.0, 20)
    pcm, err = voice.extract_utterance_from_frames(frames, min_speech_seconds=0.3)
    assert pcm is None and err


def test_vad_handles_quiet_laptop_mic_and_normalize_pcm():
    # Имитация Realtek с аппаратным шумоподавлением: фон RMS ~0.5, очень тихая/умеренная речь amp=45 (RMS ~32)
    quiet_bg = _tone(0.5, 1)
    quiet_speech = _tone(0.5, 45)
    quiet_tail = _tone(1.5, 1)
    levels = []
    pcm, err = voice.extract_utterance_from_frames(
        quiet_bg + quiet_speech + quiet_tail,
        silence_seconds=0.65,
        initial_timeout=5.0,
        min_speech_seconds=0.09,
        on_level=levels.append,
    )
    assert err is None and pcm is not None
    assert levels and max(levels) >= 30.0

    # Проверка пресетов чувствительности: normal (45) не ловит amp=45 (RMS ~32), а high (18) и max (8) ловят
    norm_rms, norm_sil = voice.SENSITIVITY_PRESETS["normal"]
    pcm_norm, _ = voice.extract_utterance_from_frames(
        quiet_bg + quiet_speech + quiet_tail,
        silence_seconds=0.65,
        min_speech_seconds=0.09,
        min_speech_rms=norm_rms,
        min_silence_rms=norm_sil,
    )
    assert pcm_norm is None

    norm = np.frombuffer(voice.normalize_pcm(pcm), dtype=np.int16)
    orig = np.frombuffer(pcm, dtype=np.int16)
    assert int(np.max(np.abs(norm))) > int(np.max(np.abs(orig))) * 15
    assert int(np.max(np.abs(norm))) <= 32767

    # Уже громкий сигнал не переусиливается
    loud = _tone(0.2, 20000)[0].tobytes()
    assert voice.normalize_pcm(loud) == loud


@pytest.mark.parametrize(
    "text,wake,expected",
    [
        ("Нова", "Нова", (True, "")),
        ("нова, какая погода?", "Нова", (True, "какая погода?")),
        ("Привет Нова напомни через 5 минут", "Нова", (True, "напомни через 5 минут")),
        ("Эй, Nova: сделай корпус", "nova", (True, "сделай корпус")),
        ("ново покажи проекты", "Нова", (True, "покажи проекты")),
        ("нову включи таймер", "Нова", (True, "включи таймер")),
        ("новая деталь нужна", "Нова", (False, "")),
        ("новатор сделал проект", "Нова", (False, "")),
        ("какая погода в Актобе", "Нова", (False, "")),
        ("Новая", "Нова", (True, "")),
        ("Привет, снова", "Нова", (True, "")),
        ("снова пошёл дождь", "Нова", (False, "")),
        ("но ва, какая погода?", "Нова", (True, "какая погода?")),
        ("Nova", "Нова", (True, "")),
        ("a Nova", "Нова", (True, "")),
        ("Innova", "Нова", (True, "")),
        ("enova", "Нова", (True, "")),
        ("novah", "Нова", (True, "")),
        ("слушай джарвис открой блокнот", "джарвис", (True, "открой блокнот")),
        ("джарвисовский режим", "джарвис", (False, "")),
    ],
)
def test_match_wake_word(text, wake, expected):
    assert voice.match_wake_word(text, wake) == expected


def test_match_wake_alternatives():
    assert voice.match_wake_alternatives(["Привет", "Привет Nova", "Привет Ново"], "Нова") == (True, "", "Привет Nova")
    assert voice.match_wake_alternatives(["слушай", "слушай нова покажи проекты"], "Нова") == (
        True,
        "покажи проекты",
        "слушай нова покажи проекты",
    )
    assert voice.match_wake_alternatives(["какая погода", "время"], "Нова") == (False, "", "")


def test_settings_persist_voice_options_and_state_exposes_them(srv, client):
    res = client.post(
        "/api/settings",
        json={"wake_word_enabled": True, "wake_word": "Джарвис", "silence_seconds": 1.8, "mic_sensitivity": "max"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["wake_word_enabled"] is True
    assert body["wake_word"] == "Джарвис"
    assert body["silence_seconds"] == 1.8
    assert body["mic_sensitivity"] == "max"

    # После перезагрузки настройки восстанавливаются из profile.json
    srv.app_state["wake_word_enabled"] = False
    srv.app_state["wake_word"] = "Нова"
    srv.app_state["silence_seconds"] = 1.2
    srv.app_state["mic_sensitivity"] = "normal"
    srv.load_voice_settings()
    st = client.get("/api/state").json()
    assert st["wake_word_enabled"] is True
    assert st["wake_word"] == "Джарвис"
    assert st["silence_seconds"] == 1.8
    assert st["mic_sensitivity"] == "max"
    assert "wake_active" in st and "mic_rms" in st and "wake_last_heard" in st


def test_voice_api_optional_body_and_stop(srv, client, monkeypatch):
    seen = []
    monkeypatch.setattr(srv, "warm_up_model", lambda: None)
    monkeypatch.setattr(srv, "listen_from_mic", lambda seconds, provider, silence_seconds=1.2: ("привет", None))
    monkeypatch.setattr(
        srv,
        "process_chat_worker",
        lambda text, speak, active_project="": seen.append((text, speak, active_project)),
    )

    # Без тела (совместимость со старыми клиентами/тестами)
    r1 = client.post("/api/voice")
    assert r1.status_code == 200 and r1.json() == {"ok": True, "text": "привет"}
    time.sleep(0.05)

    # С телом active_project
    srv.app_state["busy"] = False
    r2 = client.post("/api/voice", json={"active_project": "робот"})
    assert r2.status_code == 200 and r2.json()["ok"] is True
    time.sleep(0.05)
    assert seen[-1] == ("привет", True, "робот")

    # /api/voice/stop взводит voice_stop_event
    srv.voice_stop_event.clear()
    assert client.post("/api/voice/stop").status_code == 200
    assert srv.voice_stop_event.is_set()


def test_vad_immediate_speech_during_calibration():
    # Если речь начинается сразу с первых кадров, noise_floor не должен завышаться
    first_quiet = _tone(0.06, 5)
    immediate_speech = _tone(1.0, 1200)
    tail = _tone(1.5, 5)
    pcm, err = voice.extract_utterance_from_frames(
        first_quiet + immediate_speech + tail,
        silence_seconds=0.8,
        initial_timeout=5.0,
        min_speech_seconds=0.2,
    )
    assert err is None and pcm is not None
    # Не обрезал начало речи — почти вся 1.0с фраза сохранена
    assert len(pcm) / 2 / voice.SAMPLE_RATE >= 0.95


def test_build_wake_grammar_and_vosk_fallback_in_listen_from_mic(srv, monkeypatch):
    import json

    g_def = json.loads(voice.build_wake_grammar("Нова"))
    assert "нова" in g_def and "привет нова" in g_def and "[unk]" in g_def
    g_custom = json.loads(voice.build_wake_grammar("Джарвис"))
    assert "джарвис" in g_custom and "[unk]" in g_custom

    # В режиме auto, если Google вернул ошибку, вызывается Vosk на том же уже записанном PCM
    recorded_pcm = b"\x01\x00" * 4000
    seen_pcm = []
    monkeypatch.setattr(voice, "record_until_silence", lambda **kw: (recorded_pcm, None))
    monkeypatch.setattr(srv, "_recognize_pcm_google", lambda raw: (None, "Нет подключения к сервису распознавания речи."))
    monkeypatch.setattr(voice, "vosk_available", lambda: True)
    monkeypatch.setattr(voice, "recognize_vosk_pcm", lambda raw, grammar=None: (seen_pcm.append(raw), ("привет мир", None))[1])
    text, err = srv.listen_from_mic(5, "auto", silence_seconds=1.2)
    assert (text, err) == ("привет мир", None)
    assert seen_pcm == [recorded_pcm]

    # В режиме vosk Google вообще не вызывается
    monkeypatch.setattr(srv, "_recognize_pcm_google", lambda raw: pytest.fail("Google не должен вызываться в режиме vosk"))
    text2, err2 = srv.listen_from_mic(5, "vosk", silence_seconds=1.2)
    assert (text2, err2) == ("привет мир", None)


def test_wake_word_step_one_shot_wake_only_and_tts_guard(srv, monkeypatch):
    handled = []
    monkeypatch.setattr(srv, "_play_wake_chime", lambda double=True: None)
    monkeypatch.setattr(srv, "warm_up_model", lambda: None)
    monkeypatch.setattr(srv.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        srv,
        "process_chat_worker",
        lambda text, speak, active_project="": handled.append((text, speak, active_project)),
    )

    srv.app_state.update(
        {
            "wake_word_enabled": True,
            "wake_word": "Нова",
            "busy": False,
            "listening": False,
            "pending_confirmation": None,
            "stt_provider": "auto",
            "last_active_project": "станция",
        }
    )
    srv.wake_pause_event.clear()
    srv.tts_finished_at = 0.0

    # 1. Пока идёт озвучка (TTS), wake word молчит
    srv.tts_speaking = True
    assert srv._wake_word_step() is False
    assert srv.app_state["wake_active"] is False
    srv.tts_speaking = False

    # 2. Сразу после TTS тоже защита от эха
    srv.tts_finished_at = time.monotonic()
    assert srv._wake_word_step() is False
    srv.tts_finished_at = 0.0

    # 3. Путь потокового Vosk: «Нова, какая погода?» (one-shot)
    monkeypatch.setattr(voice, "vosk_available", lambda: True)
    monkeypatch.setattr(voice, "listen_for_wake_vosk", lambda **kw: (True, "какая погода", "нова какая погода"))
    assert srv._wake_word_step() is True
    time.sleep(0.05)
    assert handled[-1] == ("какая погода", True, "станция")

    # 4. Fallback без Vosk: команда в одну фразу через Google
    srv.app_state["busy"] = False
    srv.app_state["listening"] = False
    monkeypatch.setattr(voice, "vosk_available", lambda: False)
    monkeypatch.setattr(voice, "record_until_silence", lambda **kw: (b"\x01\x00" * 1000, None))
    monkeypatch.setattr(
        srv,
        "_recognize_pcm_alternatives",
        lambda raw, language="ru-RU": (["Нова, какая погода?"], None) if language == "ru-RU" else ([], None),
    )
    assert srv._wake_word_step() is True
    time.sleep(0.05)
    assert handled[-1] == ("какая погода?", True, "станция")

    # 5. Fallback без Vosk: ru-RU вернул пусто -> en-US вернул «Nova» -> включает запись команды
    srv.app_state["busy"] = False
    srv.app_state["listening"] = False
    monkeypatch.setattr(
        srv,
        "_recognize_pcm_alternatives",
        lambda raw, language="ru-RU": ([], "Речь не распознана.") if language == "ru-RU" else (["Nova"], None),
    )
    monkeypatch.setattr(srv, "listen_from_mic", lambda **kw: ("добавь этап покраска", None))
    assert srv._wake_word_step() is True
    time.sleep(0.05)
    assert handled[-1] == ("добавь этап покраска", True, "станция")


def test_soft_chime_wav_and_playback(srv, monkeypatch):
    import io
    import wave

    for double in (True, False):
        data = voice.make_chime_wav(double=double)
        assert data.startswith(b"RIFF")
        with wave.open(io.BytesIO(data), "rb") as wf:
            assert wf.getframerate() == 44100 and wf.getnchannels() == 1 and wf.getsampwidth() == 2
            samples = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
        peak = int(np.max(np.abs(samples)))
        assert 500 < peak < 12000

    played = []
    monkeypatch.setattr(srv.winsound, "PlaySound", lambda buf, flags: played.append((buf, flags)))
    srv._play_wake_chime(double=True)
    assert len(played) == 1
    assert played[0][0].startswith(b"RIFF")
    assert played[0][1] == srv.winsound.SND_MEMORY
