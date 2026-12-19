"""Правила вокруг модели: когда ответ инструмента уже готов и что модель придумала сама."""
import re
from typing import Any, Dict, List, Optional, Tuple

Call = Tuple[str, Dict[str, Any], str]  # инструмент, аргументы, результат

# Повелительные глаголы: по ним видно, сколько дел в одной просьбе
_ACTIONS = re.compile(
    r"\b(?:созда|сдела|добав|запиш|найди|поищ|подбер|откр|запуст|напомн|удали|убер|отмет|покаж|прочит|прочт|провер|"
    r"посчит|рассчит|сравн|скаж|расскаж|объясн|спиш|постав|сгенерир|построй|предлож|посовет|сохран|обнов|измен|перечисл)"
    r"(?!\w*(?:ть|ти|ся)\b)\w*",
    flags=re.IGNORECASE,
)
_NEEDS_THOUGHT = re.compile(
    r"\b(?:почему|зачем|как|лучше|хуже|больше|меньше|сам\w{2}|сравни\w*|если|хватит|стоит ли|посовет\w*|объясн\w*|"
    r"предлож\w*|вывод|смысл)\b",
    flags=re.IGNORECASE,
)
_ASKS_TO_SHOW = re.compile(
    r"\b(?:покажи|выведи|список|перечисли|какие|каких|чего|статус|состояни\w*|прочитай|прочти|открой|найди|поищи|"
    r"подбери|цен[аыу]?|сколько стоит|где купить|что (?:в|у меня|есть))\b",
    flags=re.IGNORECASE,
)
# Сделал и отчитался: добавить к этому модели нечего
_DOING = {
    "create_project", "update_project_phase", "manage_project_parts", "manage_inventory", "generate_3d_model",
    "open_app", "open_website", "create_note", "open_file", "set_reminder",
}
# Данные, которые понятны без пересказа, если их просто попросили показать
_SHOWING = {
    "list_projects", "get_project", "list_inventory", "check_project_inventory", "find_part_analogs", "read_note",
    "search_files", "list_reminders", "get_system_status",
}
_FAILED = re.compile(r"^ошибка|не найден|не удалось|уже отсутствует|нет в инвентаре|ничего не найдено", flags=re.IGNORECASE)


# О чём просили и какой инструмент это закрывает: «создай проект и корпус» это два дела с одним глаголом
_TOPICS = (
    (r"проект", {"create_project", "update_project_phase", "manage_project_parts", "get_project", "list_projects",
                 "check_project_inventory", "generate_3d_model", "find_part_analogs", "create_note", "set_reminder"}),
    (r"корпус|модел|крышк|кронштейн|уголок|stl", {"generate_3d_model"}),
    (r"заметк", {"create_note", "read_note"}),
    (r"напомн|напомин", {"set_reminder", "list_reminders"}),
    (r"\bцен|аналог|дешев|купить", {"find_part_analogs"}),
)


_CHANGES = re.compile(
    r"^\W*(?:nova|нова)?\W*(?:пожалуйста\W+)?(?:создай|добавь|запиши|сохрани|напомни|поставь напомин|отметь|удали|убери|спиши|"
    r"открой|запусти)\b",
    flags=re.IGNORECASE,
)
NOTHING_DONE = (
    "Инструмент не вызван, поэтому ничего ещё не сделано. Если подходящий инструмент есть, вызови его сейчас. "
    "Если его нет, например для удаления заметок, проектов и файлов, скажи прямо: «Я этого не умею, сделай это на странице». "
    "Не говори, что сделал."
)


def lost_result(reply: str, calls: List[Call]) -> str:
    """Строка калькулятора, если её итог в ответе искажён: посчитано 680, а написано 6800. Иначе пусто."""
    lines = [r for name, _, r in calls if name == "calculate" and not r.startswith("Ошибка")]
    if not lines:
        return ""
    line = lines[-1].splitlines()[-1]
    values = []
    for step in lines[-1].splitlines():
        body, _, result = step.rpartition(" = ")
        if re.search(r"[-+*/(]", body):  # «have = 3» это исходное число, а не результат
            values.append(result)
    if not values or values[-1] in ("да", "нет"):
        return ""
    text = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", reply).replace(",", ".")
    written = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    # 0.93 вместо 0.926 это округление, 30 вместо 0.0305 это граммы вместо килограммов
    # Модель могла сравнить промежуточные числа и не назвать последнее, поэтому хватает любого шага
    same = any(
        abs(n - value * k) <= 0.04 * value * k
        for value in (abs(float(v)) for v in values if v not in ("да", "нет"))
        for n in written for k in (1, 1000, 0.001, 100, 60, 1 / 60, 1 / 24)
    )
    return "" if same else line


_CLAIM = re.compile(r"\b(?:сделал|записал|сохранил|добавил|создал|внёс|внес)\w{0,2}\b[^.!?\n]*(?:заметк|инвентар|проект|напоминан)", re.IGNORECASE)


def drop_false_claims(reply: str, calls: List[Call]) -> str:
    """Убирает «записал в заметку», если ни один изменяющий инструмент не вызывался."""
    if any(name in _DOING for name, _, _ in calls):
        return reply
    # Точка внутри имени файла (бак.txt) предложение не заканчивает
    parts = re.split(r"(?<=[.!?])(\s+)|(\n+)", reply)
    kept = ["" if p and _CLAIM.search(p) else (p or "") for p in parts]
    return "".join(kept).strip() or reply


def wrong_tool(name: str, user_text: str) -> str:
    """Подсказка модели, если на вопрос о цене она открывает сайт вместо поиска. Пусто, если всё верно."""
    if name != "open_website" or re.search(r"откр|загугл|погугл|зайди|перейди|сайт", user_text, re.IGNORECASE):
        return ""
    if re.search(r"сколько стоит|почём|почем|цен[аыуе]\b|дешев|купить|аналог|каспи|kaspi", user_text, re.IGNORECASE):
        return "Сайт открывать не просили. Цены на Kaspi ищет find_part_analogs, вызови его."
    return ""


def wants_action(user_text: str) -> bool:
    """Просьба что-то изменить: без вызова инструмента ответ «готово» был бы неправдой."""
    return bool(_CHANGES.search(user_text))


def _something_left(user_text: str, calls: List[Call]) -> bool:
    used = [name for name, _, _ in calls]
    user_text = re.sub(r"печат\w*\s+(?:корпус|модел|крышк)\w*", "", user_text, flags=re.IGNORECASE)  # это название этапа
    if len(_ACTIONS.findall(user_text)) > len(calls):
        return True
    if any(re.search(topic, user_text, re.IGNORECASE) and not tools & set(used) for topic, tools in _TOPICS):
        return True
    # «2 серво и 10 винтов»: один вызов мог закрыть только первую позицию
    per_item = {"manage_inventory", "manage_project_parts"} & set(used)
    return bool(per_item and len(calls) == 1 and re.search(r"\sи\s|,|;", user_text))


def ready_reply(user_text: str, calls: List[Call]) -> Optional[str]:
    """Готовый ответ из результатов инструментов или None, если нужен ещё один проход модели.

    Экономит генерацию и не даёт модели исказить факты при пересказе.
    """
    # Если модель сначала подсмотрела проект, а потом его изменила, отчёт нужен только об изменении
    calls = [c for c in calls if c[0] in _DOING] or calls
    if not calls or _NEEDS_THOUGHT.search(user_text) or _something_left(user_text, calls):
        return None
    for name, _, result in calls:
        known = name in _DOING or (name in _SHOWING and _ASKS_TO_SHOW.search(user_text))
        if not known or _FAILED.search(result.split("\n", 1)[0]):
            return None
    return "\n\n".join(dict.fromkeys(result for _, _, result in calls))


# Необязательные поля, которые модель любит заполнять от себя: «шкаф», «для робота», «1.5 кгс·см»
_FREE_TEXT = {
    "manage_inventory": ("location", "notes"),
    "manage_project_parts": ("notes",),
    "find_part_analogs": ("specs",),
}


def _stems(text: str) -> List[str]:
    """Основы слов без окончаний: «синей коробке» и «синяя коробка» дают одно и то же."""
    words = re.findall(r"\d+|[^\W\d_]{3,}", text.lower().replace("ё", "е"))
    return [w if w.isdigit() else w[: max(3, len(w) - 3)] for w in words]


_LOOKALIKE = str.maketrans("aceopxyABCEHKMOPTXk", "асеорхуАВСЕНКМОРТХк")


def _one_alphabet(text: str, said: str = "") -> str:
    """«pечать» с латинской p потом не найти: латинские буквы внутри русских слов меняются на русские.
    Латинская p бывает и «п» по звуку, и «р» по виду: «р» берём, только если такое слово сказал пользователь."""
    def fix(m: "re.Match[str]") -> str:
        word = m[0]
        if len(re.findall(r"[а-яё]", word, re.IGNORECASE)) <= len(word) / 2:
            return word
        by_look = word.translate(_LOOKALIKE)
        return by_look if by_look.lower() in said.lower() else word.replace("p", "п").replace("P", "П").translate(_LOOKALIKE)

    return re.sub(r"[^\W\d_]+", fix, text)


def fix_args(name: str, args: Dict[str, Any], user_texts: List[str]) -> Dict[str, Any]:
    """Исправляет типичные ошибки модели в аргументах до запуска инструмента."""
    said = " ".join(user_texts)
    clean = {k: _one_alphabet(v, said) if isinstance(v, str) else v for k, v in drop_invented(name, args, user_texts).items()}
    asked = user_texts[-1].lower() if user_texts else ""
    if name == "generate_3d_model" and clean.get("shape") == "box" and re.search(r"корпус|короб|стенк", asked):
        clean["shape"] = "enclosure"  # box это сплошной брусок, внутрь ничего не положить
    return clean


def drop_invented(name: str, args: Dict[str, Any], user_texts: List[str]) -> Dict[str, Any]:
    """Убирает из аргументов подробности, которых пользователь не говорил."""
    said = " " + " ".join(re.findall(r"\w+", " ".join(user_texts).lower().replace("ё", "е")))
    clean = dict(args)
    for field in _FREE_TEXT.get(name, ()):
        stems = _stems(str(clean.get(field) or ""))
        if not stems or sum(f" {s}" in said for s in stems) < 0.6 * len(stems):
            clean.pop(field, None)
    return clean
