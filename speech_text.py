"""Готовит ответ Nova для голоса: снимает разметку, сокращает и пишет числа словами.

На экране остаётся полный ответ, здесь собирается только то, что нужно услышать.
Числа пишутся словами, потому что голос ошибается в цифрах: «11.0 ГБ» он читает как «110».
"""
import re
import unicodedata
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

MAX_SPEECH_CHARS = 320  # около 20 секунд речи
MAX_LIST_ITEMS = 5      # список длиннее сокращается до первых трёх пунктов
MORE_ON_SCREEN = "Подробности на экране."

# === ЧИСЛА СЛОВАМИ ===
# Падежи: nom, acc, gen, dat, prep, ins. Род: m, f, n.
_WORDS = (
    "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать "
    "четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать"
).split()
_TENS = "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split()
_HUNDREDS = "сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split()
_OBLIQUE = {
    "gen": "ноля одного двух трёх четырёх".split(),
    "dat": "нолю одному двум трём четырём".split(),
    "prep": "ноле одном двух трёх четырёх".split(),
    "ins": "нолём одним двумя тремя четырьмя".split(),
}
_HUNDRED_ENDS = {"gen": "сот", "dat": "стам", "prep": "стах", "ins": "стами"}
_BIG = (
    (10**9, ("миллиард", "миллиарда", "миллиардов")),
    (10**6, ("миллион", "миллиона", "миллионов")),
    (10**3, ("тысяча", "тысячи", "тысяч")),
)
Forms = Tuple[str, str, str]  # один вольт, два вольта, пять вольт


def _digit(n: int, case: str, gender: str = "m") -> str:
    """Число от 0 до 19."""
    if case in ("nom", "acc"):
        if n == 1 and gender != "m":
            return "одно" if gender == "n" else ("одну" if case == "acc" else "одна")
        return "две" if n == 2 and gender == "f" else _WORDS[n]
    if n == 1 and gender == "f":
        return "одной"
    if n < 5:
        return _OBLIQUE[case][n]
    if case == "ins":
        return _WORDS[n] + "ю"
    return "восьми" if n == 8 else _WORDS[n][:-1] + "и"


def _below_thousand(n: int, case: str, gender: str) -> List[str]:
    direct = case in ("nom", "acc")
    out: List[str] = []
    hundreds, n = divmod(n, 100)
    if hundreds:
        if direct:
            out.append(_HUNDREDS[hundreds - 1])
        else:
            out.append("ста" if hundreds == 1 else _digit(hundreds, case) + _HUNDRED_ENDS[case])
    if n >= 20:
        tens, n = divmod(n, 10)
        word = _TENS[tens - 2]
        if not direct:
            if tens in (4, 9):
                word = {4: "сорока", 9: "девяноста"}[tens]
            elif tens < 4:
                word = word + "ю" if case == "ins" else word[:-1] + "и"
            else:
                word = _digit(tens, case) + ("десятью" if case == "ins" else "десяти")
        out.append(word)
    if n or not out:
        out.append(_digit(n, case, gender))
    return out


def noun_form(n: int, forms: Forms, case: str = "nom") -> str:
    """Форма слова после числа: 1 вольт, 2 вольта, 5 вольт, при 5 вольтах."""
    one, few, many = forms
    single = n % 10 == 1 and n % 100 != 11
    if case in ("nom", "acc"):
        if single:
            return one[:-1] + "у" if case == "acc" and one.endswith("а") else one
        return few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many
    if case == "gen" or one == few or " " in one:
        return few if single else many
    feminine, soft = one.endswith("а"), few.endswith("я")
    stem = few[:-1]
    if single:
        return stem + {"dat": "е" if feminine else "у", "prep": "е", "ins": "ой" if feminine else "ом"}[case]
    return stem + ("я" if soft else "а") + {"dat": "м", "prep": "х", "ins": "ми"}[case]


def number_words(n: int, case: str = "nom", gender: str = "m") -> str:
    out: List[str] = []
    for size, forms in _BIG:
        count, n = divmod(n, size)
        if count:
            if count > 1:  # «тысяча», а не «одна тысяча»
                out += _below_thousand(count, case, "f" if size == 1000 else "m")
            out.append(noun_form(count, forms, case))
    if n or not out:
        out += _below_thousand(n, case, gender)
    return " ".join(out)


def _ordinal(n: int, ending: str) -> str:
    """Порядковое от 1 до 99 с окончанием ый, ое, ого или ом: для чисел месяца и года."""
    if n > 20 and n % 10:
        return f"{_TENS[n // 10 - 2]} {_ordinal(n % 10, ending)}"
    if n == 3:
        return {"ый": "третий", "ое": "третье", "ого": "третьего", "ом": "третьем"}[ending]
    if n <= 10:
        stem = "перв втор _ четвёрт пят шест седьм восьм девят десят".split()[n - 1]
    elif n < 40:
        stem = (_WORDS[n] if n < 20 else _TENS[n // 10 - 2])[:-1]
    else:
        stem = {4: "сороков", 9: "девяност"}.get(n // 10) or _digit(n // 10, "gen") + "десят"
    return stem + ("ой" if ending == "ый" and n in (2, 6, 7, 8, 40) else ending)


def _year_words(year: int, ending: str) -> str:
    if year % 100 == 0:
        return str(year)
    return f"{number_words(year - year % 100)} {_ordinal(year % 100, ending)}"


# === ЕДИНИЦЫ ===
def _regular(word: str, many: str = "ов", tail: str = "") -> Forms:
    return word + tail, word + "а" + tail, word + many + tail


def _powered(adjective: str, ending: str, word: str) -> Forms:
    plural = adjective + ending[0] + "х"
    return f"{adjective}{ending} {word}", f"{plural} {word}а", f"{plural} {word}ов"


_PIECE = ("штука", "штуки", "штук")
_UNITS: List[Tuple[str, Forms]] = [
    (r"[ТT][БB]", _regular("терабайт", "")),
    (r"Г[Бб]|G[Bb]", _regular("гигабайт", "")),
    (r"М[Бб]|M[Bb]", _regular("мегабайт", "")),
    (r"[Кк][Бб]|[Kk][Bb]", _regular("килобайт", "")),
    (r"Мбит/с|Mbps", _regular("мегабит", "", " в секунду")),
    (r"%", _regular("процент")),
    (r"°\s?[CСcс]\b|℃|°", _regular("градус")),
    (r"мм/с|mm/s", _regular("миллиметр", tail=" в секунду")),
    (r"м/с|m/s", _regular("метр", tail=" в секунду")),
    (r"км/ч", _regular("километр", tail=" в час")),
    (r"об/мин|rpm|RPM", _regular("оборот", tail=" в минуту")),
    (r"мм[³3]|mm[³3]", _powered("кубическ", "ий", "миллиметр")),
    (r"см[³3]|cm[³3]", _powered("кубическ", "ий", "сантиметр")),
    (r"мм[²2]|mm[²2]", _powered("квадратн", "ый", "миллиметр")),
    (r"см[²2]|cm[²2]", _powered("квадратн", "ый", "сантиметр")),
    (r"м[²2]", _powered("квадратн", "ый", "метр")),
    (r"мм|mm", _regular("миллиметр")),
    (r"см|cm", _regular("сантиметр")),
    (r"км|km", _regular("километр")),
    (r"мкм", _regular("микрометр")),
    (r"м", _regular("метр")),
    (r"кг[·*]см", _regular("килограмм-сантиметр")),
    (r"[НN][·*][мm]", _regular("ньютон-метр")),
    (r"кг|kg", _regular("килограмм")),
    (r"мг|mg", _regular("миллиграмм")),
    (r"г(?!\.?\s*\d)|g", _regular("грамм")),
    (r"мл|ml", _regular("миллилитр")),
    (r"л", _regular("литр")),
    (r"мА[·*]?ч|mAh", _regular("миллиампер-час")),
    (r"А[·*]?ч|Ah", _regular("ампер-час")),
    (r"мА|mA", _regular("миллиампер", "")),
    (r"[АA]", _regular("ампер", "")),
    (r"мВ|mV", _regular("милливольт", "")),
    (r"кВ|kV", _regular("киловольт", "")),
    (r"[ВV]", _regular("вольт", "")),
    (r"мВт|mW", _regular("милливатт", "")),
    (r"кВт|kW", _regular("киловатт", "")),
    (r"Вт|W", _regular("ватт", "")),
    (r"кОм|k[ΩΩ]|к[ΩΩ]", _regular("килоом", "")),
    (r"МОм|M[ΩΩ]", _regular("мегаом", "")),
    (r"Ом|[ΩΩ]|[Oo]hm", _regular("ом", "")),
    (r"мкФ|[uµμ]F", _regular("микрофарад", "")),
    (r"нФ|nF", _regular("нанофарад", "")),
    (r"пФ|pF", _regular("пикофарад", "")),
    (r"ГГц|GHz", _regular("гигагерц", "")),
    (r"МГц|MHz", _regular("мегагерц", "")),
    (r"кГц|kHz", _regular("килогерц", "")),
    (r"Гц|Hz", _regular("герц", "")),
    (r"шт", _PIECE),
    (r"дн", ("день", "дня", "дней")),
    (r"ч", _regular("час")),
    (r"мин", ("минута", "минуты", "минут")),
    (r"мс|ms", _regular("миллисекунд", "")),
    (r"сек|с(?=\s*(?:[.,;:)!?]|$))", ("секунда", "секунды", "секунд")),
    (r"₸|тг|KZT|тенге", ("тенге", "тенге", "тенге")),
    (r"₽|руб|RUB", ("рубль", "рубля", "рублей")),
    (r"\$|USD", _regular("доллар")),
    (r"€|EUR", ("евро", "евро", "евро")),
]
# Здесь доли только мешают: 130.8 ГБ проще услышать как «сто тридцать один»
_ROUGH = re.compile(r"байт|тенге|рубл|кубическ")
_UNIT_RE = "|".join(f"(?P<u{i}>{pattern})" for i, (pattern, _) in enumerate(_UNITS))
_SPACE = "[ \u00a0\u202f\u2009]"
_INT = rf"\d{{1,3}}(?:{_SPACE}\d{{3}})+(?!\d)|\d+"
_NUMBER_RE = re.compile(
    rf"(?<![\w.,/:\-−–])(?P<sign>[-−+]?)(?P<a>{_INT})(?:[.,](?P<af>\d+))?"
    rf"(?:\s*[-–—]\s*(?P<b>{_INT})(?:[.,](?P<bf>\d+))?)?"
    rf"(?:{_SPACE}?(?:{_UNIT_RE})(?![\w²³·]|/[^\W\d])|(?![.,:/]?\d|[-–]?[^\W\d_]|[-–]\d))"
)
_CASE_BY_WORD = {
    **dict.fromkeys(
        "из до от около более менее больше меньше свыше порядка без для с со хватает течение".split(), "gen"
    ),
    **dict.fromkeys("к ко".split(), "dat"),
    "при": "prep",
    **dict.fromkeys("между над под перед".split(), "ins"),
    **dict.fromkeys("на за через в во про по".split(), "acc"),
}
_NOT_NOUNS = {"пока", "нужно", "если", "тоже", "когда", "после", "чтобы", "можно", "также", "либо"}


def _word_before(text: str, between: str = r"[\s«\"(]*") -> str:
    m = re.search(rf"([^\W\d_]+){between}$", text)
    if not m or (len(m[1]) == 1 and m[1].isupper() and m.start()):
        return ""  # «5 В», «Деталь В»: это обозначение, а не предлог
    return m[1].lower()


def _agreement(n: int, case: str, text_after: str) -> Tuple[str, str]:
    """Падеж и род числа по слову после него: «2 детали» женский род, «2 деталей» родительный падеж."""
    m = re.match(r"\s+([а-яё]{4,})", text_after, flags=re.IGNORECASE)
    word = m.group(1).lower() if m else ""
    if not word or word in _NOT_NOUNS:
        return case, "m"
    if re.search(r"[ая]ми$", word):
        return "ins", "m"
    teen = 10 < n % 100 < 20
    if n % 10 == 1 and not teen:
        if word.endswith(("у", "ю")):
            return ("acc" if case in ("nom", "acc") else case), "f"
        if word.endswith(("ы", "и")):
            return "gen", "f"
        if word.endswith(("а", "я")) and case in ("nom", "acc") or re.match(r"детал|модел|запис|част", word):
            return case, "f"
        return case, "n" if word.endswith(("о", "е")) else "m"
    if n % 10 in (2, 3, 4) and not teen and case in ("nom", "acc"):
        if re.search(r"(?:ов|ев|ей|ек|ок|штук|минут|секунд|плат)$", word):
            return "gen", "m"
        return case, "f" if re.search(r"[ыи]е?$", word) else "m"
    return case, "m"


def _fraction_words(whole: int, fraction: str, gender: str) -> Tuple[str, bool]:
    """Десятичная дробь так, как её говорят вслух: «три и три», «ноль четыре», «два с половиной»."""
    if fraction == "5" and whole:
        return ("полторы" if gender == "f" else "полтора") if whole == 1 else f"{number_words(whole, gender=gender)} с половиной", True
    tail = ("ноль " if fraction[0] == "0" else "") + number_words(int(fraction))
    return f"{number_words(whole)} {'и ' if whole else ''}{tail}", False


def _say_number(m: "re.Match[str]") -> str:
    unit = next((i for i in range(len(_UNITS)) if m.group(f"u{i}")), None)
    forms = _UNITS[unit][1] if unit is not None else None
    before = _word_before(m.string[: m.start()])
    case = _CASE_BY_WORD.get(before, "nom")
    parts = [(m.group("a"), m.group("af")), (m.group("b"), m.group("bf"))]
    spoken: List[str] = []
    noun = ""
    for digits, fraction in parts:
        if digits is None:
            continue
        solid = digits.isdigit()
        digits = re.sub(r"\D", "", digits)
        if len(digits) > (7 if solid else 12) or (len(digits) > 1 and digits[0] == "0"):
            return m.group(0)  # телефон, код или артикул, а не количество
        whole = int(digits)
        fraction = (fraction or "").rstrip("0")
        if len(fraction) > 2:
            digits, fraction = f"{float(f'{whole}.{fraction}'):.2f}".split(".")
            whole, fraction = int(digits), fraction.rstrip("0")
        if fraction and forms and _ROUGH.search(forms[0]) and whole >= 3:
            whole, fraction = int(float(f"{whole}.{fraction}") + 0.5), ""
        if forms:
            gender = "f" if forms[0].endswith("а") else "m"
            number_case = case
        else:
            last = int(re.sub(r"\D", "", m.group("b") or m.group("a")))
            number_case, gender = _agreement(last, case, m.string[m.end():])
        if fraction:
            words, half = _fraction_words(whole, fraction, gender)
            noun = (forms[1] if whole < 2 or not half else noun_form(whole, forms)) if forms else ""
        else:
            words = number_words(whole, number_case, gender)
            noun = noun_form(whole, forms, number_case) if forms else ""
        spoken.append(words)
    sign = {"-": "минус ", "−": "минус ", "+": "плюс "}.get(m.group("sign"), "")
    return sign + " — ".join(spoken) + (f" {noun}" if noun else "")


# === ДАТЫ И ВРЕМЯ ===
_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
_TIME = r"(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?!:?\d)"
_DATE_RE = re.compile(
    r"(?P<label>дата и время\W+)?(?<![\d.])(?:"
    rf"(?P<d1>\d{{1,2}})\.(?P<m1>\d{{1,2}})\.(?P<y1>\d{{4}})(?![\d.]*\d)(?:,?\s+(?P<at1>в\s+)?(?P<t1>{_TIME}))?"
    rf"|(?P<y2>\d{{4}})-(?P<m2>\d{{2}})-(?P<d2>\d{{2}})(?!\d)(?:(?:T|,?\s+)(?P<at2>в\s+)?(?P<t2>{_TIME}))?"
    rf"|(?P<d3>\d{{1,2}})\.(?P<m3>\d{{2}}),?\s+(?P<at3>в\s+)?(?P<t3>{_TIME})"
    rf"|(?P<d4>\d{{1,2}})\s+(?P<m4>{'|'.join(_MONTHS)})\b(?:\s+(?P<y4>\d{{4}})(?:\s*(?:года\b|г\b\.?))?)?"
    rf"(?:,?\s+(?P<at4>в\s+)?(?P<t4>{_TIME}))?)",
    flags=re.IGNORECASE,
)
_TIME_RE = re.compile(rf"(?<![\d:.])(?P<t>{_TIME})")
_YEAR_RE = re.compile(r"(?<![\d.,:/-])((?:19|20)\d\d)\s*(год[ау]?\b|г\.)", flags=re.IGNORECASE)
_NAMED_DAY = set("сегодня завтра вчера сейчас на дата число это по время".split())


def _say_time(value: str, before: str) -> str:
    hour, minute = (int(x) for x in value.split(":")[:2])
    case = "gen" if _CASE_BY_WORD.get(before) == "gen" else "nom"
    hour_forms = ("час", "часа", "часов")
    if hour == 1:
        hours = noun_form(1, hour_forms, case)
    else:
        hours = number_words(hour, case)
        if not minute:
            hours += " " + noun_form(hour, hour_forms, case)
    if not minute:
        return hours
    return f"{hours} {'ноль ' if minute < 10 else ''}{number_words(minute, case, 'f')}"


def _say_dates(text: str, now: datetime, question: str) -> str:
    asks_date = re.search(r"\bдат|числ|\bдень|\bгод", question, flags=re.IGNORECASE)

    def replace(m: "re.Match[str]") -> str:
        k = next(k for k in "1234" if m.group(f"d{k}"))
        day, month_raw, clock, at = (m.group(f"{name}{k}") for name in ("d", "m", "t", "at"))
        year_raw = m.group(f"y{k}") if k != "3" else None
        month = int(month_raw) if month_raw.isdigit() else _MONTHS.index(month_raw.lower()) + 1
        try:
            date = datetime(int(year_raw or now.year), month, int(day)).date()
        except ValueError:
            return m.group(0)
        label, head = m.group("label") or "", m.string[: m.start()]
        before = "дата" if label else _word_before(head, r"[\s«\"(:,—–-]*")
        if clock and date == now.date() and not asks_date:
            spoken = _say_time(clock, before)
            return f"Время {spoken}" if label else ("в " if at and before != "на" else "") + spoken
        if clock and date == now.date() + timedelta(days=1):
            spoken = "в " + _say_time(clock, "в")
            return label + (spoken if before == "завтра" else f"завтра {spoken}")
        out = f"{_ordinal(date.day, 'ое' if before in _NAMED_DAY else 'ого')} {_MONTHS[month - 1]}"
        if year_raw and (date.year != now.year or re.search(r"\bгод", question, flags=re.IGNORECASE)):
            out += f" {_year_words(date.year, 'ого')} года"
        if clock:
            out += (" в " if at else ", ") + _say_time(clock, "")
        return label + out

    def replace_year(m: "re.Match[str]") -> str:
        noun = m.group(2).lower().replace("г.", "года")
        return f"{_year_words(int(m.group(1)), {'год': 'ый', 'года': 'ого', 'году': 'ом'}[noun])} {noun}"

    text = _YEAR_RE.sub(replace_year, _DATE_RE.sub(replace, text))
    return _TIME_RE.sub(lambda m: _say_time(m.group("t"), _word_before(m.string[: m.start()])), text)


# === ФОРМУЛЫ ===
_LATEX = {
    "times": "×", "cdot": "·", "div": "÷", "approx": "≈", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠",
    "pm": "±", "Omega": "Ω", "omega": "ω", "mu": "μ", "pi": "π", "Delta": "Δ", "eta": "η", "rho": "ρ", "alpha": "α",
    "varphi": "φ", "phi": "φ", "degree": "°", "circ": "°", "rightarrow": "→", "to": "→", "infty": "∞",
    "quad": " ", "qquad": " ", "left": "", "right": "", "displaystyle": "",
}


def _plain_formula(formula: str) -> str:
    out = re.sub(r"\\(?:text|mathrm|mathbf|operatorname)\s*\{([^{}]*)\}", r"\1", formula)
    out = re.sub(r"\^\{?\\(?:circ|degree)\}?", "°", out)
    out = re.sub(r"\^\{?([23])\}?(?!\d)", lambda m: "²³"[int(m.group(1)) - 2], out)
    out = re.sub(r"_\{([^{}]*)\}|_(\w)", lambda m: m.group(1) or m.group(2), out)

    def group(part: str) -> str:
        part = part.strip()
        return f"({part})" if re.search(r"\S\s*[-−+]|\\(?:times|cdot)|[×·/]", part) else part

    previous = None
    while previous != out:  # дроби и корни раскрываются изнутри наружу
        previous = out
        out = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", lambda m: f"{group(m[1])} / {group(m[2])}", out)
        out = re.sub(r"\\sqrt\s*\{([^{}]*)\}", lambda m: f"√{group(m[1])}", out)
    out = re.sub(r"\\([A-Za-z]+)", lambda m: _LATEX.get(m.group(1), m.group(1)), out)
    out = re.sub(r"\\[,;:! ]|\\\\", " ", out).replace("\\", "")
    return re.sub(r"\s+", " ", re.sub(r"[{}]", "", out)).strip()


def plain_formulas(text: str) -> str:
    """Переводит LaTeX в обычную запись: страница и голос его не понимают. Код не меняется."""
    parts = re.split(r"(```.*?(?:```|\Z)|`[^`\n]*`)", text, flags=re.DOTALL)
    for i in range(0, len(parts), 2):
        part = re.sub(r"\$\$(.+?)\$\$|\\\[(.+?)\\\]", lambda m: _plain_formula(m[1] or m[2]), parts[i], flags=re.DOTALL)
        part = re.sub(r"\\\((.+?)\\\)", lambda m: _plain_formula(m[1]), part)
        # «$5 и $10» это цены. Формула начинается с буквы или содержит команду
        parts[i] = re.sub(
            r"\$(?=[^$\n]*[\\=^_]|\s*[^\W\d])([^$\n]*[\\=^_][^$\n]*|\s*[^\W\d]\w{0,3}\s*)\$",
            lambda m: _plain_formula(m[1]), part,
        )
    return "".join(parts)


# === ЧИСТКА И СОКРАЩЕНИЕ ===
_FILE_EXT = "stl|3mf|step|stp|obj|gcode|txt|md|json|csv|pdf|docx?|xlsx?|png|jpe?g|py|ino|html?|zip|exe|log"
_FILLER_WORDS = (
    "что|чем|чего|что-то|что-нибудь|чем-то|чем-нибудь|какая-то|какая-нибудь|ещё|еще|нужно|нужна|надо|дальше|делать|"
    "сделать|делаем|будем|хочешь|хотел|бы|могу|помочь|помощь|тебе|мне|я|ты|есть|или|теперь|с|этим|вопросы|другое"
)
_FILLER = re.compile(
    rf"(?:(?:{_FILLER_WORDS})\b[\s,]*){{2,}}\?"
    r"|можно:? (?:открыть|прочитать|покрутить|посмотреть|просмотреть|выбрать)\b.*"
    r"|теперь (?:ты )?можешь\b.*"
    r"|файл\w* .*(?:находится|лежит|доступен|сохран[её]н\w*) в (?:папке|проекте)\b.*",
    flags=re.IGNORECASE | re.DOTALL,
)
_CONCLUSION = re.compile(r"(?:вывод|итог|итого|главное|коротко|вкратце)\b", flags=re.IGNORECASE)
_READ_ALOUD = re.compile(r"прочита|прочти|зачита|вслух|озвуч", flags=re.IGNORECASE)


class _Node:
    def __init__(self, text: str, indent: int, heading: bool = False):
        self.text, self.indent, self.heading = text, indent, heading
        self.items: List["_Node"] = []


def _clean_inline(text: str, bullet: bool, brief: bool) -> str:
    text = re.sub(r"!?\[([^\]]+)\]\([^)\s]*\)", r"\1", text)
    text = re.sub(r"^\[[ xXхХ✓✔○●]?\]\s*", "", text)
    has_label = bullet and re.search(r"\w", re.sub(r"https?://\S+", "", text))

    # От ссылки остаётся сайт. Всё до «@» в адресе сайтом не является: так маскируют чужие страницы
    text = re.sub(
        r"https?://(?:[^\s/?#@]*@)*([^\s/?#:@]*)\S*?([.,;:!?)»]*)(?=\s|$)",
        lambda m: ("" if has_label else m[1].removeprefix("www.").rstrip(".,;!)»")) + m[2], text,
    )
    # От пути остаётся последнее имя: папки видны на экране
    text = re.sub(r"`[^`\n]{3,}[/\\]([^`/\\\n]+)[/\\]?`|~/(?:[\w.-]+/)*([\w.-]+)", lambda m: m[1] or m[2], text)
    text = re.sub(
        rf"\b[A-Za-z]:\\(?:[^\\\n:*?\"<>|«»]+\\)*([^\\\n:*?\"<>|«»]+?\.(?:{_FILE_EXT})\b|[^\\\s:*?\"<>|«»]+)",
        r"\1", text, flags=re.IGNORECASE,
    )
    text = re.sub(rf"(\w)\.(?:{_FILE_EXT})\b", r"\1", text, flags=re.IGNORECASE)
    text = re.sub(r"([$€])\s?(\d+(?:[.,]\d+)?)", r"\2 \1", text)  # $5 читается как «5 $»
    text = re.sub(r"(?<=[^\W\d_])/(?=\d)", ", ", text)  # 5 В/2 А
    text = re.sub(r"(?<=\S) \* (?=\S)", " × ", text)
    text = re.sub(r"(?<=\d)(?<!\b0)\s*[×xхXХ*]\s*(?=\d)", " на ", text)
    text = re.sub(r"\*+|`+|~~|(?<!\w)_+|_+(?!\w)", "", text).replace("_", " ")
    if brief:
        text = re.sub(r"\s*\((\d+\s*шт)\.?\)", r", \1", text)
        text = re.sub(r"\s*\([^()]*\)", "", text)
        text = re.sub(r"(свободно:?\s+[\d.,]+\s*[КМГТ]Б)\s+из\s+[\d.,]+\s*[КМГТ]Б", r"\1", text, flags=re.IGNORECASE)
        text = re.sub(r"=[^=\n]*(?:=[^=\n]*)*=", "=", text)  # из цепочки вычислений нужен только итог
    for pattern, word in (
        (r"\bшт\.", "шт"), (r"\bт\.\s?е\.", "то есть"), (r"\bт\.\s?к\.", "так как"), (r"\bи т\.\s?[дп]\.", "и так далее"),
        (r"\bнапр\.", "например"), (r"№\s*", "номер "), (r"\s*=\s*", " равно "), (r"[≈~]\s*(?=\d)", "примерно "),
        (r"±\s*", "плюс-минус "), (r"\s*[→⇒]\s*", " — "), (r"\s&\s", " и "), (r"≤\s*", "не больше "), (r"≥\s*", "не меньше "),
        (r"\b3[DДд]-", "три-дэ "), (r"\b3[DДд]\b", "три-дэ"),
        (r"\bОЗУ(?=:? [Сс]вободно)", "Память"),
        (r"(?:^|(?<=[.!?] ))ОЗУ\b|\bОЗУ(?=\s*[:—–-])", "Оперативная память"), (r"\bОЗУ\b", "оперативной памяти"),
    ):
        text = re.sub(pattern, word, text)
    return re.sub(r"\s+", " ", text).strip()


def _strip_symbols(text: str) -> str:
    """Убирает эмодзи и значки, которые голос читает вслух или на которых спотыкается."""
    for sign, word in (("×", " умножить на "), ("·", " умножить на "), (" / ", " делить на "), ("²", " в квадрате"), ("³", " в кубе"), ("√", "корень из ")):
        text = text.replace(sign, word)
    text = "".join(" " if unicodedata.category(ch) in ("So", "Sk", "Cn", "Co", "Cs", "Cf") else ch for ch in text)
    text = re.sub(r"[\ufe00-\ufe0f|#<>^\\]", " ", text)
    return re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"\s+", " ", text)).strip()


def _parse(text: str, brief: bool) -> Tuple[_Node, bool]:
    """Собирает дерево «абзац — пункты — подпункты». Код и таблицы остаются только на экране."""
    root = _Node("", -2)
    stack, skipped = [root], False
    without_code = re.sub(r"^\s*```.*?(?:^\s*```\s*$|\Z)", "\u0000", text, flags=re.DOTALL | re.MULTILINE)
    for line in without_code.splitlines():
        if "\u0000" in line or line.lstrip().startswith("|"):
            skipped = True
            continue
        m = re.match(r"(\s*)(?:(#{1,6})\s+|(?:[-*•+–]|\d{1,2}[.)])\s+)?(.*)", line)
        bullet = not m[2] and m.start(3) > m.end(1)
        content = _clean_inline(m[3], bullet, brief)
        if not re.search(r"\w", content):
            continue
        indent = len(m[1].expandtabs(4)) if bullet else -1
        while stack[-1].indent >= indent:
            stack.pop()
        node = _Node(_strip_outer(content), indent, bool(m[2]))
        stack[-1].items.append(node)
        if bullet or node.heading or node.text.endswith(":"):
            stack.append(node)
    return root, skipped


def _strip_outer(text: str) -> str:
    return re.sub(r"^[^\w«\"(+−°-]+", "", text).strip()


def _sentences(text: str) -> List[str]:
    return [s for s in re.split(r"(?<=[.!?…])\s+(?=[«\"A-ZА-ЯЁ\d])", text) if re.search(r"\w", s)]


def _finish(text: str) -> str:
    """Закрывает фразу знаком. Двоеточие остаётся: после него идёт пояснение."""
    text = text.rstrip(" ,;—–-")
    return text if text.endswith((".", "!", "?", "…", ":")) else text + "."


def _is_short(item: str) -> bool:
    return len(item) <= 60 and not re.search(r"[.!?;](?:\s|$)", item) and len(re.findall(r":(?:\s|$)", item)) <= 1


def _phrases(node: _Node, brief: bool) -> Tuple[List[str], bool]:
    """Фразы узла по порядку и признак, что часть пунктов пропущена."""
    lead = _sentences(node.text)
    if not node.items:
        # «Вот код:» без продолжения: сам код остался на экране
        return [_finish(s) for s in lead if not (brief and re.match(r"вот\b.*:$", s, flags=re.IGNORECASE))], False
    label = lead.pop() if lead else ""
    out = [_finish(s) for s in lead]
    bare = label.rstrip(" :")
    if brief and re.fullmatch(r"(?:теперь )?(?:ты )?мож(?:но|ешь)", bare, flags=re.IGNORECASE):
        return out, False
    if brief and re.match(r"вот\b", bare, flags=re.IGNORECASE):
        bare = ""
    items, cut = node.items, False
    if brief and len(items) > MAX_LIST_ITEMS and node.indent > -2:
        items, cut = items[:3], True
    plain = [i.text.rstrip(" .;,") for i in items]
    if brief:  # «Батарея: 55%» звучит как «батарея 55%»: на двоеточии голос делает долгую паузу
        plain = [re.sub(r"^([^:]*[^:\d]): (?=\d)", r"\1 ", t) for t in plain]
    if node.indent > -2 and not any(i.items for i in items) and all(_is_short(t) for t in plain):
        rest = f" и ещё {len(node.items) - len(items)}" if cut else ""
        out.append(_finish((f"{bare}: " if bare else "") + ", ".join(plain) + rest))
        return out, False
    if bare:
        out.append(_finish(label))
    for item in items:
        phrases, item_cut = _phrases(item, brief)
        out += phrases
        cut = cut or item_cut
    if len(items) < len(node.items):
        out.append(f"И ещё {len(node.items) - len(items)}.")
    return out, cut


def _shorten(text: str, limit: int) -> str:
    head = text[:limit]
    at = max(head.rfind(", "), head.rfind("; "), head.rfind(" — "))
    return _finish(head[: at if at > limit // 2 else head.rfind(" ")])


def _join(phrases: List[str]) -> str:
    """«Вывод: PETG прочнее», но без цепочек вида «Проект: Описание: …»."""
    out = [
        p[:-1] + "." if p.endswith(":") and ":" in following else p
        for p, following in zip(phrases, phrases[1:] + [":"])
    ]
    return " ".join(out)


def to_speech(text: str, question: str = "", brief: bool = True, now: Optional[datetime] = None) -> str:
    """Текст для голоса.

    brief=False ничего не выбрасывает: для напоминаний, подтверждений и просьб прочитать вслух.
    question нужен, чтобы не выкинуть то, о чём спросили: например дату.
    """
    now = now or datetime.now()
    brief = brief and not _READ_ALOUD.search(question)

    def spoken(phrase: str) -> str:
        return _strip_symbols(_NUMBER_RE.sub(_say_number, _say_dates(phrase, now, question)))

    root, cut = _parse(plain_formulas(text), brief)
    phrases, items_cut = _phrases(root, brief)
    cut = cut or items_cut
    if brief:
        while len(phrases) > 1 and _FILLER.fullmatch(phrases[-1].rstrip(" .")):
            phrases.pop()
    phrases = [p for p in map(spoken, phrases) if re.search(r"\w", p)]
    if not phrases:
        return "Ответ на экране."
    if not brief:
        return _join(phrases) + (f" {MORE_ON_SCREEN}" if cut else "")

    if sum(len(p) + 1 for p in phrases) > MAX_SPEECH_CHARS:
        cut = True
        conclusion = next((n for n in root.items if n.items and _CONCLUSION.match(n.text)), None)
        if conclusion and not _CONCLUSION.match(phrases[0]):
            phrases = phrases[:1] + [spoken(p) for p in _phrases(conclusion, brief)[0]]
    chosen, size = [], 0
    for phrase in phrases:
        size += len(phrase) + 1
        if chosen and size > MAX_SPEECH_CHARS:
            cut = True
            break
        chosen.append(_shorten(phrase, MAX_SPEECH_CHARS) if len(phrase) > MAX_SPEECH_CHARS else phrase)
    while len(chosen) > 1 and chosen[-1].endswith(":"):  # заголовок без содержания
        chosen.pop()
    return _join(chosen) + (f" {MORE_ON_SCREEN}" if cut else "")
