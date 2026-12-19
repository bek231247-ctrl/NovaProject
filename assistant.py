# УСТАРЕЛО: прежняя отдельная версия ассистента. Рабочая версия запускается через server.py.
import ctypes
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import ollama
import psutil

# === НАСТРОЙКИ ===
ASSISTANT_NAME = "Nova"
MODEL_NAME = "qwen3.5:4b"
HOME_DIR = Path.home()
NOTES_DIR = HOME_DIR / "NovaNotes"
NOTES_DIR.mkdir(parents=True, exist_ok=True)

# Настройки голоса:
# "auto"    — приоритет SpeechRecognition (Google, ru-RU), запасной -> встроенный распознаватель Windows (WinRT)
# "google"  — только SpeechRecognition
# "windows" — только встроенный распознаватель Windows (WinRT)
STT_PROVIDER = "auto"
VOICE_ENABLED_DEFAULT = False
TTS_SPEAK_RESPONSES = True
MIC_SAMPLE_RATE = 16000
MIC_RECORD_SECONDS = 5


def collect_allowed_dirs() -> List[Path]:
    """Собирает разрешённые пользовательские папки, включая возможные пути OneDrive."""
    candidates = [
        NOTES_DIR,
        HOME_DIR / "Desktop",
        HOME_DIR / "OneDrive" / "Desktop",
        HOME_DIR / "Documents",
        HOME_DIR / "OneDrive" / "Documents",
        HOME_DIR / "Downloads",
    ]
    result: List[Path] = []
    for path in candidates:
        if path.exists():
            resolved = path.resolve()
            if resolved not in result:
                result.append(resolved)
    return result


ALLOWED_SEARCH_DIRS: List[Path] = collect_allowed_dirs()

reminders_lock = threading.Lock()
active_reminders: List[Dict[str, Any]] = []
tts_lock = threading.Lock()

# Флаг: True, когда текущий запрос пришёл через микрофон (для озвучки подтверждений)
voice_interaction_active = False


# === ОЗВУЧКА (TTS) ===
def speak_text(text: str) -> None:
    """Озвучивает текст через локальный движок Windows (pyttsx3) с безопасной COM-инициализацией."""
    clean = re.sub(r"[*_`#]+", "", text).strip()
    if not clean:
        return
    try:
        import pyttsx3
    except ImportError:
        return

    with tts_lock:
        com_initialized = False
        try:
            ctypes.windll.ole32.CoInitialize(None)
            com_initialized = True
        except Exception:
            pass

        try:
            engine = pyttsx3.init()
            engine.setProperty("rate", 175)
            engine.say(clean)
            engine.runAndWait()
            engine.stop()
        except Exception:
            pass
        finally:
            if com_initialized:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass


def print_assistant(text: str, speak: bool = False) -> None:
    """Выводит ответ ассистента в консоль и при необходимости озвучивает."""
    print(f"{ASSISTANT_NAME}: {text}\n")
    if speak and TTS_SPEAK_RESPONSES:
        speak_text(text)


# === ГОЛОСОВОЙ ВВОД (STT: ПРИОРИТЕТ SPEECH_RECOGNITION, ЗАТЕМ WINDOWS WINRT) ===
def listen_with_speech_recognition(seconds: int = MIC_RECORD_SECONDS) -> Optional[str]:
    """
    Записывает аудио через sounddevice + numpy и распознаёт через SpeechRecognition (Google, ru-RU).
    """
    try:
        import numpy as np
        import sounddevice as sd
        import speech_recognition as sr
    except ImportError as e:
        print(f"[{ASSISTANT_NAME}]: Не установлена библиотека для SpeechRecognition: {e}")
        return None

    try:
        audio = sd.rec(
            int(seconds * MIC_SAMPLE_RATE),
            samplerate=MIC_SAMPLE_RATE,
            channels=1,
            dtype="int16",
        )
        sd.wait()
        audio_1d = np.squeeze(audio)
        raw_bytes = audio_1d.tobytes()

        recognizer = sr.Recognizer()
        audio_data = sr.AudioData(raw_bytes, MIC_SAMPLE_RATE, 2)
        text = recognizer.recognize_google(audio_data, language="ru-RU")
        return text.strip() if text else None
    except sr.UnknownValueError:
        return None
    except sr.RequestError as e:
        print(f"[{ASSISTANT_NAME}]: Ошибка сети при обращении к SpeechRecognition: {e}")
        return None
    except Exception as e:
        print(f"[{ASSISTANT_NAME}]: Ошибка микрофона: {e}")
        return None


def listen_windows_builtin(seconds: int = MIC_RECORD_SECONDS) -> Optional[str]:
    """
    Распознаёт речь через встроенный движок Windows 11 (WinRT SpeechRecognizer),
    если в системе установлен языковой пакет распознавания речи.
    """
    ps_script = f"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime

[Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.SpeechRecognition.SpeechRecognizer, Windows.Media.SpeechRecognition, ContentType = WindowsRuntime] | Out-Null

$supported = [Windows.Media.SpeechRecognition.SpeechRecognizer]::SupportedTopicLanguages
if ($null -eq $supported -or $supported.Count -eq 0) {{
    Write-Error "NO_SPEECH_PACK"
    exit 1
}}

$targetLang = $supported | Where-Object {{ $_.LanguageTag -like 'ru*' }} | Select-Object -First 1
if ($null -eq $targetLang) {{
    $targetLang = [Windows.Media.SpeechRecognition.SpeechRecognizer]::SystemSpeechLanguage
}}

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]

function Await-WinRt($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}}

$recognizer = $null
try {{
    $recognizer = New-Object Windows.Media.SpeechRecognition.SpeechRecognizer($targetLang)
    $recognizer.Timeouts.InitialSilenceTimeout = [TimeSpan]::FromSeconds({int(seconds)})
    $recognizer.Timeouts.EndSilenceTimeout = [TimeSpan]::FromSeconds(1.2)

    $comp = Await-WinRt ($recognizer.CompileConstraintsAsync()) ([Windows.Media.SpeechRecognition.SpeechRecognitionCompilationResult])
    if ($comp.Status -ne [Windows.Media.SpeechRecognition.SpeechRecognitionCompilationStatus]::Success) {{
        throw "Ошибка компиляции словаря: $($comp.Status)"
    }}

    $res = Await-WinRt ($recognizer.RecognizeAsync()) ([Windows.Media.SpeechRecognition.SpeechRecognitionResult])
    if ($res.Status -eq [Windows.Media.SpeechRecognition.SpeechRecognitionResultStatus]::Success -and -not [string]::IsNullOrWhiteSpace($res.Text)) {{
        Write-Output $res.Text.Trim()
    }}
}} finally {{
    if ($null -ne $recognizer) {{
        $recognizer.Dispose()
    }}
}}
"""
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(10, seconds + 8),
        )
        if completed.returncode == 0 and completed.stdout.strip():
            return completed.stdout.strip().splitlines()[-1].strip()

        err = completed.stderr.strip()
        if "NO_SPEECH_PACK" in err or "Element not found" in err or "0x80070490" in err:
            print(
                f"[{ASSISTANT_NAME}]: В Windows 11 не установлен локальный пакет распознавания речи. "
                "Используйте 'stt auto' (SpeechRecognition) или диктовку Windows (Win + H)."
            )
        elif "0x80045509" in err:
            print(
                f"[{ASSISTANT_NAME}]: В Windows отключено распознавание речи. "
                "Включите его в: Параметры -> Конфиденциальность и защита -> Речь."
            )
        elif err:
            first_line = err.splitlines()[0].strip()
            print(f"[{ASSISTANT_NAME}]: Ошибка Windows STT: {first_line}")
        return None
    except Exception as e:
        print(f"[{ASSISTANT_NAME}]: Сбой запуска Windows STT: {e}")
        return None


def listen_from_mic(seconds: int = MIC_RECORD_SECONDS, provider: str = STT_PROVIDER) -> Optional[str]:
    """
    Управляет выбором движка распознавания речи:
    приоритет — SpeechRecognition, запасной вариант — встроенный распознаватель Windows (WinRT).
    """
    mode = (provider or "auto").strip().lower()
    print(f"[{ASSISTANT_NAME}]: Говорите ({seconds} сек)...", flush=True)

    if mode in ("auto", "google", "sr", "speech_recognition"):
        recognized = listen_with_speech_recognition(seconds=seconds)
        if recognized:
            print(f"Вы (SpeechRecognition): {recognized}")
            return recognized

        if mode == "google":
            print(f"[{ASSISTANT_NAME}]: SpeechRecognition не распознал фразу.")
            return None

        print(
            f"[{ASSISTANT_NAME}]: Переключаюсь на встроенный распознаватель Windows. "
            f"Повторите фразу ({seconds} сек)...",
            flush=True,
        )
        recognized = listen_windows_builtin(seconds=seconds)
        if recognized:
            print(f"Вы (Windows STT): {recognized}")
            return recognized

    elif mode == "windows":
        recognized = listen_windows_builtin(seconds=seconds)
        if recognized:
            print(f"Вы (Windows STT): {recognized}")
            return recognized

    print(f"[{ASSISTANT_NAME}]: Речь не распознана.")
    return None


# === ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ БЕЗОПАСНОСТИ ===
def ask_confirmation(action_description: str) -> bool:
    """Спрашивает у пользователя подтверждение да/нет перед выполнением действия."""
    print(f"\n[Запрос на действие]: {action_description}")
    if voice_interaction_active and TTS_SPEAK_RESPONSES:
        speak_text(f"Подтвердите действие: {action_description}. Да или нет?")
    while True:
        answer = input("Разрешить выполнение? (да/нет): ").strip().lower()
        if answer in ("да", "д", "yes", "y"):
            return True
        if answer in ("нет", "н", "no", "n"):
            return False
        print("Пожалуйста, введите 'да' или 'нет'.")


def is_path_allowed(target: Path) -> bool:
    """Проверяет, что путь находится внутри одной из разрешённых пользовательских папок."""
    try:
        resolved = target.resolve()
    except OSError:
        return False

    for base in ALLOWED_SEARCH_DIRS:
        try:
            resolved.relative_to(base)
            return True
        except ValueError:
            continue
    return False


def find_chrome_path() -> Optional[str]:
    """Ищет исполняемый файл Google Chrome в стандартных путях Windows."""
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        str(HOME_DIR / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return shutil.which("chrome")


def find_vscode_path() -> Optional[str]:
    """Ищет VS Code в системе."""
    candidates = [
        str(HOME_DIR / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return shutil.which("code")


def show_windows_toast(title: str, message: str) -> None:
    """Показывает всплывающее окно напоминания через PowerShell."""
    safe_title = title.replace("'", "''")
    safe_msg = message.replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        f"[System.Windows.Forms.MessageBox]::Show('{safe_msg}', '{safe_title}', "
        "[System.Windows.Forms.MessageBoxButtons]::OK, "
        "[System.Windows.Forms.MessageBoxIcon]::Information) | Out-Null"
    )
    try:
        subprocess.Popen(
            ["powershell", "-WindowStyle", "Hidden", "-Command", ps_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def reminder_watcher_loop() -> None:
    """Фоновый поток, который проверяет наступившие напоминания."""
    while True:
        now = datetime.now()
        due_items: List[Dict[str, Any]] = []
        with reminders_lock:
            remaining: List[Dict[str, Any]] = []
            for item in active_reminders:
                if now >= item["due_at"]:
                    due_items.append(item)
                else:
                    remaining.append(item)
            active_reminders[:] = remaining

        for item in due_items:
            due_str = item["due_at"].strftime("%H:%M")
            print(f"\n[НАПОМИНАНИЕ в {due_str}]: {item['text']}")
            print("Вы: ", end="", flush=True)
            show_windows_toast(f"Напоминание от {ASSISTANT_NAME}", item["text"])
            if TTS_SPEAK_RESPONSES:
                speak_text(f"Напоминание: {item['text']}")

        time.sleep(2)


# === ИНСТРУМЕНТЫ АССИСТЕНТА (ФУНКЦИИ) ===
def open_app(app_name: str) -> str:
    """
    Открывает одну из разрешённых программ на Windows:
    chrome (браузер хром), notepad (блокнот), explorer (проводник), vscode (VS Code).
    """
    key = app_name.strip().lower()
    aliases = {
        "chrome": "chrome",
        "google chrome": "chrome",
        "хром": "chrome",
        "браузер": "chrome",
        "notepad": "notepad",
        "блокнот": "notepad",
        "explorer": "explorer",
        "проводник": "explorer",
        "vscode": "vscode",
        "vs code": "vscode",
        "visual studio code": "vscode",
    }
    normalized = aliases.get(key)
    if not normalized:
        return "Ошибка: разрешены только chrome, notepad, explorer и vscode."

    human_names = {
        "chrome": "Google Chrome",
        "notepad": "Блокнот",
        "explorer": "Проводник",
        "vscode": "VS Code",
    }

    if not ask_confirmation(f"Открыть программу «{human_names[normalized]}»"):
        return "Пользователь отменил запуск программы."

    try:
        if normalized == "chrome":
            chrome_path = find_chrome_path()
            if chrome_path:
                subprocess.Popen([chrome_path])
            else:
                os.startfile("chrome")
        elif normalized == "notepad":
            subprocess.Popen(["notepad.exe"])
        elif normalized == "explorer":
            subprocess.Popen(["explorer.exe"])
        elif normalized == "vscode":
            vscode_path = find_vscode_path()
            if vscode_path:
                subprocess.Popen([vscode_path])
            else:
                subprocess.Popen(["code"], shell=True)
        return f"Программа «{human_names[normalized]}» успешно запущена."
    except Exception as e:
        return f"Не удалось запустить программу: {e}"


def open_website(url_or_query: str) -> str:
    """
    Открывает указанный сайт (URL) или выполняет поиск в Google в браузере Chrome.
    """
    text = url_or_query.strip()
    if not text:
        return "Ошибка: укажите адрес сайта или поисковый запрос."

    if text.startswith(("http://", "https://")):
        target_url = text
        desc = f"Открыть сайт {target_url}"
    elif "." in text and " " not in text:
        target_url = "https://" + text
        desc = f"Открыть сайт {target_url}"
    else:
        encoded = urllib.parse.quote_plus(text)
        target_url = f"https://www.google.com/search?q={encoded}"
        desc = f"Найти в Google: «{text}»"

    if not ask_confirmation(desc):
        return "Пользователь отменил открытие страницы."

    try:
        chrome_path = find_chrome_path()
        if chrome_path:
            subprocess.Popen([chrome_path, target_url])
        else:
            webbrowser.open(target_url)
        return f"Открыто: {target_url}"
    except Exception as e:
        return f"Ошибка при открытии ссылки: {e}"


def create_note(filename: str, content: str) -> str:
    """
    Создаёт или перезаписывает текстовую заметку (.txt) в папке NovaNotes.
    """
    safe_name = Path(filename).name.strip()
    if not safe_name:
        return "Ошибка: укажите имя файла для заметки."
    if not safe_name.endswith(".txt"):
        safe_name += ".txt"
    file_path = NOTES_DIR / safe_name

    if not ask_confirmation(f"Создать заметку «{safe_name}» в папке {NOTES_DIR}"):
        return "Пользователь отменил создание заметки."

    try:
        file_path.write_text(content, encoding="utf-8")
        return f"Заметка сохранена: {file_path}"
    except Exception as e:
        return f"Ошибка при сохранении заметки: {e}"


def read_note(filename: str = "") -> str:
    """
    Читает текстовую заметку из папки NovaNotes. Если имя не указано, возвращает список заметок.
    """
    safe_name = Path(filename).name.strip() if filename else ""
    if not safe_name:
        files = [f.name for f in NOTES_DIR.glob("*.txt")]
        return f"Список заметок в NovaNotes: {files if files else 'папка пуста'}"

    if not safe_name.endswith(".txt"):
        safe_name += ".txt"
    file_path = NOTES_DIR / safe_name

    if not file_path.exists():
        files = [f.name for f in NOTES_DIR.glob("*.txt")]
        return f"Файл «{safe_name}» не найден. Доступные заметки: {files}"

    if not ask_confirmation(f"Прочитать заметку «{safe_name}»"):
        return "Пользователь отменил чтение заметки."

    try:
        text = file_path.read_text(encoding="utf-8")
        return f"Содержимое «{safe_name}»:\n{text}"
    except Exception as e:
        return f"Ошибка при чтении заметки: {e}"


def search_files(query: str, folder: str = "") -> str:
    """
    Ищет файлы по части имени (без учёта регистра) в разрешённых папках
    (NovaNotes, Desktop, Documents, Downloads, включая OneDrive).
    """
    needle = query.strip().strip('"').strip("'").lower()
    if not needle:
        return "Ошибка: укажите название или часть имени файла для поиска."

    folder_key = folder.strip().lower()
    folder_map: Dict[str, List[Path]] = {
        "notes": [NOTES_DIR],
        "заметки": [NOTES_DIR],
        "novanotes": [NOTES_DIR],
        "desktop": [HOME_DIR / "Desktop", HOME_DIR / "OneDrive" / "Desktop"],
        "рабочий стол": [HOME_DIR / "Desktop", HOME_DIR / "OneDrive" / "Desktop"],
        "на рабочем столе": [HOME_DIR / "Desktop", HOME_DIR / "OneDrive" / "Desktop"],
        "documents": [HOME_DIR / "Documents", HOME_DIR / "OneDrive" / "Documents"],
        "документы": [HOME_DIR / "Documents", HOME_DIR / "OneDrive" / "Documents"],
        "в документах": [HOME_DIR / "Documents", HOME_DIR / "OneDrive" / "Documents"],
        "downloads": [HOME_DIR / "Downloads"],
        "загрузки": [HOME_DIR / "Downloads"],
        "в загрузках": [HOME_DIR / "Downloads"],
    }

    roots: List[Path] = []
    if folder_key:
        candidates = folder_map.get(folder_key, [Path(folder).expanduser()])
        for p in candidates:
            if p.exists() and is_path_allowed(p):
                resolved = p.resolve()
                if resolved not in roots:
                    roots.append(resolved)
        if not roots:
            return "Ошибка: указанная папка не найдена или поиск в ней не разрешён."
    else:
        roots = list(ALLOWED_SEARCH_DIRS)

    matches: List[str] = []
    max_results = 20

    for root in roots:
        for dirpath, _, filenames in os.walk(root):
            for fname in filenames:
                if needle in fname.lower():
                    matches.append(str(Path(dirpath) / fname))
                    if len(matches) >= max_results:
                        break
            if len(matches) >= max_results:
                break
        if len(matches) >= max_results:
            break

    if not matches:
        return f"Файлы по запросу «{query}» не найдены."

    lines = "\n".join(f"- {m}" for m in matches)
    return f"Найдено файлов ({len(matches)}):\n{lines}"


def open_file(file_path: str) -> str:
    """
    Открывает файл стандартной программой Windows по пути или имени файла
    (строго внутри разрешённых папок: NovaNotes, Desktop, Documents, Downloads).
    """
    raw = file_path.strip().strip('"').strip("'")
    if not raw:
        return "Ошибка: укажите путь или имя файла."

    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        found: Optional[Path] = None
        for base in ALLOWED_SEARCH_DIRS:
            test_path = base / candidate
            if test_path.exists() and test_path.is_file():
                found = test_path
                break
        if not found:
            target_name = candidate.name.lower()
            for base in ALLOWED_SEARCH_DIRS:
                for dirpath, _, filenames in os.walk(base):
                    for fname in filenames:
                        if fname.lower() == target_name:
                            found = Path(dirpath) / fname
                            break
                    if found:
                        break
                if found:
                    break
        if found:
            candidate = found
        else:
            return f"Файл «{raw}» не найден в разрешённых папках."

    if not is_path_allowed(candidate):
        return "Ошибка: открывать можно файлы только из NovaNotes, Desktop, Documents и Downloads."

    if not candidate.exists() or not candidate.is_file():
        return f"Файл не найден: {candidate}"

    if not ask_confirmation(f"Открыть файл «{candidate}»"):
        return "Пользователь отменил открытие файла."

    try:
        os.startfile(str(candidate.resolve()))
        return f"Файл открыт: {candidate}"
    except Exception as e:
        return f"Не удалось открыть файл: {e}"


def set_reminder(text: str, minutes: int = 0, time_hhmm: str = "") -> str:
    """
    Создаёт напоминание. Можно задать через minutes (через сколько минут)
    или через time_hhmm (точное время в формате ЧЧ:ММ, например '19:30').
    """
    reminder_text = text.strip()
    if not reminder_text:
        return "Ошибка: укажите текст напоминания."

    now = datetime.now()
    due_at: Optional[datetime] = None

    if time_hhmm and str(time_hhmm).strip():
        raw_time = str(time_hhmm).strip()
        try:
            parsed = datetime.strptime(raw_time, "%H:%M").time()
            candidate_dt = datetime.combine(now.date(), parsed)
            if candidate_dt <= now:
                candidate_dt += timedelta(days=1)
            due_at = candidate_dt
        except ValueError:
            return "Ошибка: время должно быть в формате ЧЧ:ММ, например 19:30."
    else:
        try:
            mins = max(1, int(float(minutes))) if minutes else 1
        except (ValueError, TypeError):
            mins = 1
        due_at = now + timedelta(minutes=mins)

    desc = f"Поставить напоминание на {due_at.strftime('%d.%m.%Y %H:%M')}: «{reminder_text}»"
    if not ask_confirmation(desc):
        return "Пользователь отменил создание напоминания."

    with reminders_lock:
        active_reminders.append({"due_at": due_at, "text": reminder_text})

    return f"Напоминание сохранено на {due_at.strftime('%H:%M')}: «{reminder_text}»."


def list_reminders() -> str:
    """Возвращает список активных напоминаний."""
    with reminders_lock:
        if not active_reminders:
            return "Активных напоминаний нет."
        sorted_items = sorted(active_reminders, key=lambda x: x["due_at"])
        lines = [
            f"- {item['due_at'].strftime('%d.%m %H:%M')}: {item['text']}"
            for item in sorted_items
        ]
    return "Активные напоминания:\n" + "\n".join(lines)


def get_system_status() -> str:
    """
    Возвращает текущее время, дату, заряд батареи, свободную память и место на диске C:.
    """
    now = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    battery = psutil.sensors_battery()

    if battery is not None:
        plug = "от сети" if battery.power_plugged else "от батареи"
        bat_info = f"{battery.percent}% ({plug})"
    else:
        bat_info = "нет данных"

    return (
        f"Дата и время: {now}\n"
        f"Батарея: {bat_info}\n"
        f"ОЗУ: свободно {ram.available / (1024**3):.1f} ГБ из {ram.total / (1024**3):.1f} ГБ\n"
        f"Диск C:: свободно {disk.free / (1024**3):.1f} ГБ из {disk.total / (1024**3):.1f} ГБ"
    )


AVAILABLE_TOOLS = {
    "open_app": open_app,
    "open_website": open_website,
    "create_note": create_note,
    "read_note": read_note,
    "search_files": search_files,
    "open_file": open_file,
    "set_reminder": set_reminder,
    "list_reminders": list_reminders,
    "get_system_status": get_system_status,
}

SYSTEM_PROMPT = (
    f"Тебя зовут {ASSISTANT_NAME}. Ты локальный ассистент на компьютере с Windows 11. "
    "У тебя ЕСТЬ инструменты для поиска и открытия файлов (search_files, open_file), "
    "запуска программ (open_app), открытия сайтов (open_website), заметок (create_note, read_note), "
    "напоминаний (set_reminder, list_reminders) и системного статуса (get_system_status). "
    "Никогда не говори, что не умеешь искать или открывать файлы — всегда вызывай нужный инструмент. "
    "Отвечай кратко, чётко и по делу на русском языке."
)


def call_ollama_chat(messages: List[Any], use_tools: bool = True):
    """Безопасно вызывает ollama.chat с отключением лишнего thinking при поддержке."""
    kwargs: Dict[str, Any] = {
        "model": MODEL_NAME,
        "messages": messages,
        "options": {"temperature": 0.2},
    }
    if use_tools:
        kwargs["tools"] = list(AVAILABLE_TOOLS.values())

    try:
        return ollama.chat(**kwargs, think=False)
    except TypeError:
        return ollama.chat(**kwargs)


def fallback_tool_from_text(user_text: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Резервный разбор команд поиска и открытия файлов, если модель не вернула tool_calls."""
    cleaned = user_text.strip()

    m_open = re.match(r"^(?:открой|запусти)\s+файл\s+(.+)$", cleaned, flags=re.IGNORECASE)
    if m_open:
        raw_target = m_open.group(1).strip()
        raw_target = re.sub(
            r"\s+(?:на\s+рабочем\s+столе|в\s+документах|в\s+загрузках|в\s+заметках)$",
            "",
            raw_target,
            flags=re.IGNORECASE,
        ).strip()
        return "open_file", {"file_path": raw_target}

    m_find = re.match(r"^(?:найди|поищи)\s+(?:файл\s+)?(.+)$", cleaned, flags=re.IGNORECASE)
    if m_find:
        query = m_find.group(1).strip()
        folder = ""
        folder_patterns = [
            (r"\s+на\s+рабочем\s+столе$", "desktop"),
            (r"\s+в\s+документах$", "documents"),
            (r"\s+в\s+загрузках$", "downloads"),
            (r"\s+в\s+заметках$", "notes"),
        ]
        for pattern, folder_code in folder_patterns:
            if re.search(pattern, query, flags=re.IGNORECASE):
                folder = folder_code
                query = re.sub(pattern, "", query, flags=re.IGNORECASE).strip()
                break

        if query:
            return "search_files", {"query": query, "folder": folder}

    return None


def main() -> None:
    global voice_interaction_active

    voice_mode = VOICE_ENABLED_DEFAULT
    stt_provider = STT_PROVIDER

    watcher = threading.Thread(target=reminder_watcher_loop, daemon=True)
    watcher.start()

    print(f"=== {ASSISTANT_NAME} запущена (модель: {MODEL_NAME}) ===")
    print(f"Режим распознавания речи: {stt_provider} (приоритет: SpeechRecognition -> Windows WinRT)")
    print(f"Папка для заметок: {NOTES_DIR}")
    print("Разрешённые папки для файлов:")
    for d in ALLOWED_SEARCH_DIRS:
        print(f"  - {d}")
    print(
        "Команды: 'голос', 'автоголос', 'текст', 'stt auto', 'stt google', 'stt windows', 'сброс', 'выход'.\n"
    )

    messages: List[Any] = [{"role": "system", "content": SYSTEM_PROMPT}]

    while True:
        try:
            if voice_mode:
                spoken = listen_from_mic(MIC_RECORD_SECONDS, provider=stt_provider)
                if not spoken:
                    fallback_cmd = input("Enter — повтор, 'текст' — клавиатура: ").strip()
                    if fallback_cmd.lower() in ("текст", "text"):
                        voice_mode = False
                        voice_interaction_active = False
                        print_assistant("Переключилась в текстовый режим.", speak=False)
                    continue
                user_input = spoken
                should_speak = True
            else:
                user_input = input("Вы: ").strip()
                should_speak = False
        except (KeyboardInterrupt, EOFError):
            if voice_mode:
                voice_mode = False
                voice_interaction_active = False
                print_assistant("Вышла из голосового режима в текстовый.", speak=False)
                continue
            print("\nЗавершение работы.")
            break

        if not user_input:
            continue

        cmd_lower = user_input.lower()
        if cmd_lower in ("выход", "exit", "quit"):
            print_assistant("До связи.", speak=should_speak)
            break
        if cmd_lower in ("сброс", "очисти", "reset"):
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            print_assistant("История диалога очищена.", speak=should_speak)
            continue
        if cmd_lower in ("stt auto", "распознаватель авто"):
            stt_provider = "auto"
            print_assistant(
                "Выбран авто-режим: сначала SpeechRecognition, затем встроенный распознаватель Windows.",
                speak=should_speak,
            )
            continue
        if cmd_lower in ("stt google", "распознаватель google"):
            stt_provider = "google"
            print_assistant("Выбран только распознаватель SpeechRecognition.", speak=should_speak)
            continue
        if cmd_lower in ("stt windows", "распознаватель windows"):
            stt_provider = "windows"
            print_assistant("Выбран только встроенный распознаватель Windows.", speak=should_speak)
            continue
        if cmd_lower in ("голос", "voice", "микрофон"):
            spoken = listen_from_mic(MIC_RECORD_SECONDS, provider=stt_provider)
            if not spoken:
                continue
            user_input = spoken
            should_speak = True
        elif cmd_lower in ("автоголос", "autovoice"):
            voice_mode = True
            print_assistant("Включила голосовой режим. Чтобы вернуться к тексту, нажмите Ctrl+C.", speak=True)
            continue
        elif cmd_lower in ("текст", "text"):
            voice_mode = False
            voice_interaction_active = False
            print_assistant("Текстовый режим активен.", speak=False)
            continue

        voice_interaction_active = should_speak
        messages.append({"role": "user", "content": user_input})

        response = call_ollama_chat(messages, use_tools=True)
        assistant_msg = response.message
        tool_calls = list(assistant_msg.tool_calls or [])

        if not tool_calls:
            fb = fallback_tool_from_text(user_input)
            if fb:
                fb_name, fb_args = fb
                result = AVAILABLE_TOOLS[fb_name](**fb_args)
                messages.append({"role": "assistant", "content": str(result)})
                print_assistant(str(result), speak=should_speak)
                voice_interaction_active = False
                continue

        messages.append(assistant_msg)

        if tool_calls:
            for tool_call in tool_calls:
                func_name = tool_call.function.name
                func_args = tool_call.function.arguments or {}
                func = AVAILABLE_TOOLS.get(func_name)

                if func:
                    try:
                        result = func(**func_args)
                    except TypeError as e:
                        result = f"Ошибка аргументов при вызове {func_name}: {e}"
                else:
                    result = f"Ошибка: неизвестная функция {func_name}"

                messages.append(
                    {
                        "role": "tool",
                        "tool_name": func_name,
                        "content": str(result),
                    }
                )

            follow_up = call_ollama_chat(messages, use_tools=False)
            messages.append(follow_up.message)
            print_assistant(follow_up.message.content, speak=should_speak)
        else:
            print_assistant(assistant_msg.content, speak=should_speak)

        voice_interaction_active = False


if __name__ == "__main__":
    main()
