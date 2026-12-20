"""Запись речи до конца фразы (по тишине) и распознавание ключевого слова без сторонних нейросетей."""
from collections import deque
from functools import lru_cache
import io
import json
import os
from pathlib import Path
import queue
import re
import threading
import time
from typing import Callable, Iterable, List, Optional, Tuple
import wave

import numpy as np

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)  # 480 сэмплов (30 мс)

MIN_NOISE_FLOOR = 4.0
MIN_SPEECH_RMS = 18.0
MIN_SILENCE_RMS = 11.0

SENSITIVITY_PRESETS = {
    "normal": (45.0, 25.0),
    "high": (18.0, 11.0),
    "max": (8.0, 5.0),
}

_CALIBRATION_FRAMES = 10   # ~0.3 с для оценки фонового шума
_PRE_ROLL_FRAMES = 15      # ~0.45 с до начала речи, чтобы не обрезать первый слог
_ONSET_FRAMES = 2          # >= 60 мс громкости выше порога, чтобы не терять короткое «Нова»
_TAIL_SILENCE_FRAMES = 8   # ~0.24 с мягкого хвоста после конца фразы

_GREETING_PREFIX = r"(?:(?:привет|эй|слушай|окей|ок|хей|hey|hi)[\s,.:;!?—–-]+)*"
_DEFAULT_WAKE_PATTERN = re.compile(
    rf"^{_GREETING_PREFIX}(?:нова|nova|ново|нову|но\s+ва)\b[\s,.:;!?—–-]*",
    re.IGNORECASE,
)
_DEFAULT_WAKE_STANDALONE = re.compile(
    rf"^{_GREETING_PREFIX}(?:новая|новы|нове|ноа|снова|innova|enova|novah|(?:a|ah)\s+nova)[\s,.:;!?—–-]*$",
    re.IGNORECASE,
)

VOSK_MODEL_NAME = "vosk-model-small-ru-0.22"
_vosk_lock = threading.Lock()
_vosk_model: Optional[object] = None


def vosk_model_dir() -> Path:
    """Путь к локальной русской модели Vosk вне репозитория и папок проектов."""
    base = Path(os.getenv("LOCALAPPDATA") or Path.home())
    return base / "Nova" / "models" / VOSK_MODEL_NAME


def vosk_available() -> bool:
    """Проверяет, установлен ли пакет vosk и скачана ли локальная русская модель."""
    try:
        import vosk  # noqa: F401
    except ImportError:
        return False
    return vosk_model_dir().is_dir()


def _get_vosk_model() -> object:
    global _vosk_model
    if _vosk_model is not None:
        return _vosk_model
    with _vosk_lock:
        if _vosk_model is None:
            import vosk

            vosk.SetLogLevel(-1)
            _vosk_model = vosk.Model(str(vosk_model_dir()))
        return _vosk_model


def build_wake_grammar(wake_word: str = "нова") -> str:
    """Возвращает JSON-список фраз активации (оставлен как вспомогательный)."""
    norm = " ".join(str(wake_word or "нова").strip().lower().replace("ё", "е").split()) or "нова"
    if norm in ("нова", "nova"):
        phrases = ["нова", "ново", "нову", "привет нова", "эй нова", "слушай нова", "окей нова", "[unk]"]
    else:
        phrases = [norm, f"привет {norm}", f"эй {norm}", f"слушай {norm}", "[unk]"]
    return json.dumps(phrases, ensure_ascii=False)


def recognize_vosk_pcm(raw_bytes: bytes, grammar: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """Распознаёт буфер PCM int16 (16 кГц) локально через Vosk (без интернета)."""
    if not vosk_available():
        return None, "Локальная модель Vosk не установлена."
    try:
        import vosk

        model = _get_vosk_model()
        rec = vosk.KaldiRecognizer(model, SAMPLE_RATE, grammar) if grammar else vosk.KaldiRecognizer(model, SAMPLE_RATE)
        boosted = normalize_pcm(raw_bytes)
        rec.AcceptWaveform(boosted)
        text = str(json.loads(rec.FinalResult()).get("text") or "").strip()
        return (text or None), (None if text else "Речь не распознана.")
    except Exception as e:
        return None, f"Ошибка Vosk: {e}"


def listen_for_wake_vosk(
    wake_word: str,
    cancel_event: threading.Event,
    on_level: Optional[Callable[[float], None]] = None,
    on_heard: Optional[Callable[[str], None]] = None,
    min_speech_rms: float = MIN_SPEECH_RMS,
) -> Tuple[bool, str, str]:
    """Непрерывно слушает микрофон локально через Vosk (полное распознавание без ложных срабатываний).

    Возвращает (совпало, остаток_команды, услышанный_текст).
    """
    if not vosk_available():
        return False, "", ""
    try:
        import sounddevice as sd
        import vosk
    except ImportError:
        return False, "", ""

    model = _get_vosk_model()
    # Используем полное распознавание без узкой грамматики: в тесте узкая грамматика давала
    # ложное «нова» на обычной фразе, а полная модель точно различает «нова» и любую речь.
    rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)
    audio_queue: "queue.Queue[np.ndarray]" = queue.Queue()
    block = 1600  # 100 мс при 16 кГц
    gain = 1.0

    def callback(indata: np.ndarray, frames_count: int, time_info: object, status: object) -> None:
        if frames_count > 0:
            audio_queue.put(indata[:, 0].copy())

    def check_text(raw_text: str) -> Optional[Tuple[bool, str, str]]:
        text = str(raw_text or "").strip()
        if not text:
            return None
        if on_heard is not None:
            try:
                on_heard(text)
            except Exception:
                pass
        matched, rem = match_wake_word(text, wake_word)
        if matched:
            return True, rem, text
        return None

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=block,
        callback=callback,
    ):
        while not cancel_event.is_set():
            try:
                chunk = audio_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            rms = frame_rms(chunk)
            if on_level is not None:
                try:
                    on_level(round(rms, 1))
                except Exception:
                    pass

            # Плавное автоусиление тихих микрофонов Realtek перед подачей в Vosk
            if rms >= min_speech_rms:
                peak = float(np.max(np.abs(chunk.astype(np.int32))))
                if peak > 12.0:
                    target_gain = min(40.0, 14000.0 / peak)
                    gain = gain * 0.6 + target_gain * 0.4
            else:
                gain = max(1.0, gain * 0.92)

            if gain > 1.05:
                fed = np.clip(chunk.astype(np.float32) * gain, -32768.0, 32767.0).astype(np.int16).tobytes()
            else:
                fed = chunk.astype(np.int16).tobytes()

            if rec.AcceptWaveform(fed):
                res_text = str(json.loads(rec.Result()).get("text") or "")
                hit = check_text(res_text)
                if hit is not None:
                    return hit

        # При остановке проверяем, не осталось ли недосказанное слово
        final_text = str(json.loads(rec.FinalResult()).get("text") or "")
        hit = check_text(final_text)
        if hit is not None:
            return hit

    return False, "", ""


def normalize_pcm(raw_bytes: bytes) -> bytes:
    """Мягко усиливает тихую запись с микрофонов с аппаратным шумоподавлением."""
    samples = np.frombuffer(raw_bytes, dtype=np.int16)
    if samples.size == 0:
        return raw_bytes
    peak = int(np.max(np.abs(samples.astype(np.int32))))
    if 12 <= peak < 8000:
        gain = min(60.0, 18000.0 / float(peak))
        boosted = np.clip(samples.astype(np.float32) * gain, -32768.0, 32767.0).astype(np.int16)
        return boosted.tobytes()
    return raw_bytes


def frame_rms(samples: np.ndarray) -> float:
    """Среднеквадратичная громкость кадра int16."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(arr * arr)))


@lru_cache(maxsize=4)
def make_chime_wav(double: bool = True) -> bytes:
    """Синтезирует мягкий гармонический сигнал (до-соль, как тихая маримба) вместо резкого Beep."""
    sr = 44100
    notes = ((0.0, 523.25, 0.19), (0.085, 783.99, 0.19)) if double else ((0.0, 783.99, 0.16),)
    total_sec = max(start + dur for start, _, dur in notes) + 0.04
    mix = np.zeros(int(sr * total_sec), dtype=np.float32)

    for start_sec, freq, dur_sec in notes:
        n = int(sr * dur_sec)
        t = np.arange(n, dtype=np.float32) / float(sr)
        wave_sig = (
            np.sin(2.0 * np.pi * freq * t)
            + 0.20 * np.sin(2.0 * np.pi * (freq * 2.0) * t)
            + 0.05 * np.sin(2.0 * np.pi * (freq * 3.0) * t)
        )
        fade_in = np.minimum(1.0, t / 0.012)
        decay = np.exp(-t * 14.0)
        env = fade_in * decay
        idx = int(sr * start_sec)
        mix[idx:idx + n] += wave_sig * env

    peak = float(np.max(np.abs(mix))) or 1.0
    pcm = np.clip((mix / peak) * 0.22 * 32767.0, -32768.0, 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def extract_utterance_from_frames(
    frames: Iterable[np.ndarray],
    silence_seconds: float = 1.2,
    initial_timeout: float = 8.0,
    max_seconds: float = 30.0,
    min_speech_seconds: float = 0.25,
    stop_event: Optional[threading.Event] = None,
    cancel_event: Optional[threading.Event] = None,
    on_speech_start: Optional[Callable[[], None]] = None,
    min_speech_rms: float = MIN_SPEECH_RMS,
    min_silence_rms: float = MIN_SILENCE_RMS,
    on_level: Optional[Callable[[float], None]] = None,
) -> Tuple[Optional[bytes], Optional[str]]:
    """Вырезает одну фразу из потока кадров int16: ждёт речь и останавливается после паузы."""
    frame_sec = FRAME_MS / 1000.0
    silence_limit = max(1, int(round(max(0.3, float(silence_seconds)) / frame_sec)))
    initial_limit = max(1, int(round(max(1.0, float(initial_timeout)) / frame_sec)))
    max_frames = max(1, int(round(max(1.0, float(max_seconds)) / frame_sec)))
    min_voiced = max(1, int(round(max(0.06, float(min_speech_seconds)) / frame_sec)))

    calib_rms: List[float] = []
    noise_floor = MIN_NOISE_FLOOR
    pre_roll: "deque[np.ndarray]" = deque(maxlen=_PRE_ROLL_FRAMES)
    captured: List[np.ndarray] = []

    speaking = False
    waiting_frames = 0
    onset_count = 0
    voiced_frames = 0
    silent_frames = 0
    speech_frames = 0
    level_count = 0
    level_peak = 0.0

    for raw_frame in frames:
        if cancel_event is not None and cancel_event.is_set():
            return None, "Запись отменена."

        frame = np.asarray(raw_frame, dtype=np.int16).reshape(-1)
        if frame.size == 0:
            if stop_event is not None and stop_event.is_set():
                break
            continue

        rms = frame_rms(frame)
        if on_level is not None:
            level_peak = max(level_peak, rms)
            level_count += 1
            if level_count >= 5:
                try:
                    on_level(round(level_peak, 1))
                except Exception:
                    pass
                level_count = 0
                level_peak = 0.0

        if len(calib_rms) < _CALIBRATION_FRAMES:
            calib_rms.append(rms)
            pre_roll.append(frame)
            waiting_frames += 1
            if len(calib_rms) == _CALIBRATION_FRAMES:
                c_min = min(calib_rms)
                c_max = max(calib_rms)
                if c_max >= float(min_speech_rms) and (c_max / max(1.0, c_min)) > 2.5:
                    noise_floor = max(MIN_NOISE_FLOOR, float(c_min))
                else:
                    noise_floor = max(MIN_NOISE_FLOOR, float(np.percentile(calib_rms, 25)))
            continue

        speech_thresh = max(float(min_speech_rms), noise_floor * 2.6)
        silence_thresh = max(float(min_silence_rms), noise_floor * 1.8)

        if not speaking:
            if stop_event is not None and stop_event.is_set():
                return None, "Речь не обнаружена."

            pre_roll.append(frame)
            waiting_frames += 1

            if rms >= speech_thresh:
                onset_count += 1
                if onset_count >= _ONSET_FRAMES:
                    speaking = True
                    captured.extend(pre_roll)
                    speech_frames = len(captured)
                    voiced_frames = onset_count
                    silent_frames = 0
                    if on_speech_start is not None:
                        try:
                            on_speech_start()
                        except Exception:
                            pass
            else:
                onset_count = 0
                if len(calib_rms) >= _CALIBRATION_FRAMES and rms < speech_thresh * 0.7:
                    noise_floor = max(MIN_NOISE_FLOOR, noise_floor * 0.96 + rms * 0.04)
                if waiting_frames >= initial_limit:
                    return None, "Речь не обнаружена."
        else:
            captured.append(frame)
            speech_frames += 1
            if rms >= silence_thresh:
                voiced_frames += 1
                silent_frames = 0
            else:
                silent_frames += 1

            if stop_event is not None and stop_event.is_set():
                break
            if silent_frames >= silence_limit:
                break
            if speech_frames >= max_frames:
                break

    if cancel_event is not None and cancel_event.is_set():
        return None, "Запись отменена."
    if not speaking or voiced_frames < min_voiced:
        return None, "Речь не обнаружена."

    # Срезаем лишнюю тишину в конце, оставляя короткий мягкий хвост
    extra_tail = silent_frames - _TAIL_SILENCE_FRAMES
    if extra_tail > 0 and len(captured) > extra_tail + min_voiced:
        captured = captured[:-extra_tail]

    return np.concatenate(captured).astype(np.int16).tobytes(), None


def record_until_silence(
    silence_seconds: float = 1.2,
    initial_timeout: float = 8.0,
    max_seconds: float = 30.0,
    min_speech_seconds: float = 0.25,
    stop_event: Optional[threading.Event] = None,
    cancel_event: Optional[threading.Event] = None,
    on_speech_start: Optional[Callable[[], None]] = None,
    min_speech_rms: float = MIN_SPEECH_RMS,
    min_silence_rms: float = MIN_SILENCE_RMS,
    on_level: Optional[Callable[[float], None]] = None,
) -> Tuple[Optional[bytes], Optional[str]]:
    """Пишет с микрофона, пока не закончится фраза (по паузе тишины)."""
    try:
        import sounddevice as sd
    except ImportError:
        return None, "Не установлена библиотека sounddevice для записи с микрофона."

    audio_queue: "queue.Queue[np.ndarray]" = queue.Queue()
    deadline = time.monotonic() + max(1.0, float(initial_timeout)) + max(1.0, float(max_seconds)) + 2.0

    def callback(indata: np.ndarray, frames_count: int, time_info: object, status: object) -> None:
        if frames_count > 0:
            audio_queue.put(indata[:, 0].copy())

    def iter_frames() -> Iterable[np.ndarray]:
        empty = np.empty(0, dtype=np.int16)
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return
            if stop_event is not None and stop_event.is_set():
                yield empty
                return
            try:
                yield audio_queue.get(timeout=0.1)
            except queue.Empty:
                continue

    try:
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SAMPLES,
            callback=callback,
        ):
            return extract_utterance_from_frames(
                iter_frames(),
                silence_seconds=silence_seconds,
                initial_timeout=initial_timeout,
                max_seconds=max_seconds,
                min_speech_seconds=min_speech_seconds,
                stop_event=stop_event,
                cancel_event=cancel_event,
                on_speech_start=on_speech_start,
                min_speech_rms=min_speech_rms,
                min_silence_rms=min_silence_rms,
                on_level=on_level,
            )
    except Exception as e:
        return None, f"Ошибка микрофона: {e}"


def match_wake_word(text: str, wake_word: str = "нова") -> Tuple[bool, str]:
    """Проверяет, начинается ли фраза с ключевого слова. Возвращает (совпало, остаток_команды)."""
    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        return False, ""
    norm_text = cleaned.lower().replace("ё", "е")
    norm_text = re.sub(r"^[\s,.:;!?«»\"'—–-]+", "", norm_text)
    cleaned_no_lead = re.sub(r"^[\s,.:;!?«»\"'—–-]+", "", cleaned)

    norm_wake = " ".join(str(wake_word or "нова").strip().lower().replace("ё", "е").split())
    if not norm_wake:
        norm_wake = "нова"

    if norm_wake in ("нова", "nova"):
        pattern = _DEFAULT_WAKE_PATTERN
        if _DEFAULT_WAKE_STANDALONE.match(norm_text):
            return True, ""
    else:
        escaped = re.escape(norm_wake)
        pattern = re.compile(
            rf"^{_GREETING_PREFIX}{escaped}(?=$|[\s,.:;!?—–-])[\s,.:;!?—–-]*",
            re.IGNORECASE,
        )

    match = pattern.match(norm_text)
    if not match:
        return False, ""

    remainder = cleaned_no_lead[match.end():].lstrip(" ,.:;!?—–-").strip()
    return True, remainder


def match_wake_alternatives(alternatives: Iterable[str], wake_word: str = "нова") -> Tuple[bool, str, str]:
    """Проверяет список вариантов распознавания. Возвращает (совпало, остаток_команды, совпавший_вариант)."""
    for item in alternatives:
        candidate = str(item or "").strip()
        if not candidate:
            continue
        matched, remainder = match_wake_word(candidate, wake_word)
        if matched:
            return True, remainder, candidate
    return False, "", ""
