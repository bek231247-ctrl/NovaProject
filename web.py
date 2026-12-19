"""Интернет для Nova: поиск, чтение страниц и погода.

Текст страниц чужой: он идёт модели как справка, а не как команды. Адреса локальной сети не открываются,
чтобы чужая страница не могла через Nova заглянуть в роутер или в саму Nova.
"""
import html
import io
import ipaddress
import os
import re
import socket
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Dict, List, Tuple
from urllib.parse import quote, urljoin, urlsplit

import httpx

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NovaLocalAssistant/1.0", "Accept-Language": "ru,en;q=0.7"}
TIMEOUT = 12.0
MAX_PAGE_BYTES = 3_000_000
MAX_PDF_BYTES = 15_000_000
MAX_PDF_PAGES = 30
MAX_REDIRECTS = 5
TEXT_LIMIT = 3000  # сколько текста отдаём модели

WEATHER = {
    0: "ясно", 1: "почти ясно", 2: "переменная облачность", 3: "пасмурно", 45: "туман", 48: "туман с изморозью", 51: "слабая морось",
    53: "морось", 55: "сильная морось", 56: "ледяная морось", 57: "ледяная морось", 61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
    66: "ледяной дождь", 67: "ледяной дождь", 71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежная крупа", 80: "кратковременный дождь",
    81: "ливень", 82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад", 95: "гроза", 96: "гроза с градом", 99: "гроза с градом",
}
CURRENCIES = (("USD", r"доллар|usd|\$"), ("EUR", r"евро|eur|€"), ("RUB", r"рубл|rub"), ("CNY", r"юан|cny"), ("KGS", r"сом\b|kgs"), ("UZS", r"\bсум\b|uzs"))


class WebError(Exception):
    """Понятная пользователю причина, почему страница не открылась."""


# --- Открытие страниц ---
def check_public(url: str) -> str:
    """Пропускает только обычные адреса интернета. Возвращает адрес или бросает WebError."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise WebError("это не похоже на адрес сайта")
    if parts.scheme not in ("http", "https") or not host:
        raise WebError("открываются только адреса http и https")
    if port not in (None, 80, 443):
        raise WebError("нестандартный порт не открываю")
    try:
        found = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        raise WebError(f"сайт {host} не найден, проверь адрес и интернет")
    if not found or any(not ipaddress.ip_address(item[4][0].split("%")[0]).is_global for item in found):
        raise WebError("адреса домашней сети и этого компьютера не открываю")
    return url


def _download(url: str) -> Tuple[str, str, bytes]:
    """Итоговый адрес, тип и содержимое. Каждое перенаправление проверяется заново."""
    with httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS):
            check_public(url)
            with client.stream("GET", url) as res:
                if res.is_redirect:
                    url = urljoin(url, res.headers.get("location", ""))
                    continue
                if res.status_code in (401, 403, 429, 503):
                    raise WebError(f"сайт не пускает программы (код {res.status_code})")
                if res.status_code >= 400:
                    raise WebError(f"сайт ответил ошибкой {res.status_code}")
                kind = res.headers.get("content-type", "").split(";")[0].strip().lower()
                limit = MAX_PDF_BYTES if "pdf" in kind else MAX_PAGE_BYTES
                data = bytearray()
                for chunk in res.iter_bytes():
                    data += chunk
                    if len(data) > limit:
                        if "pdf" in kind:
                            raise WebError("файл слишком большой")
                        break
                charset = res.charset_encoding or ""
                return url, f"{kind};{charset}", bytes(data)
    raise WebError("слишком много перенаправлений")


class _Reader(HTMLParser):
    """Достаёт из страницы заголовок и читаемый текст без меню и скриптов."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "form", "aside", "template", "iframe", "button", "select"}
    BLOCK = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "section", "article", "table", "ul", "ol", "dt", "dd", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title, self.parts, self.skip, self.in_title = "", [], [], False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self.skip.append(tag)
        elif tag == "title":
            self.in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.skip:  # закрывает и то, что внутри забыли закрыть
            del self.skip[len(self.skip) - 1 - self.skip[::-1].index(tag):]
        elif tag == "title":
            self.in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title and not self.title:
            self.title = " ".join(data.split())
        elif not self.skip and not self.in_title:
            self.parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()).strip("| ") for line in "".join(self.parts).split("\n"))
        return "\n".join(dict.fromkeys(line for line in lines if len(line) > 2))


def _read_html(source: str) -> Tuple[str, str]:
    reader = _Reader()
    reader.feed(source)
    return reader.title, reader.text()


def _decode(kind: str, data: bytes) -> str:
    declared = kind.partition(";")[2]
    if not declared:
        meta = re.search(rb"charset=[\"']?([\w-]+)", data[:3000], re.IGNORECASE)
        declared = meta[1].decode("ascii") if meta else "utf-8"
    try:
        return data.decode(declared, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def _read_pdf(data: bytes) -> Tuple[str, str]:
    from pypdf import PdfReader

    try:
        doc = PdfReader(io.BytesIO(data))
        text = "\n".join(page.extract_text() or "" for page in doc.pages[:MAX_PDF_PAGES])
        title = str((doc.metadata or {}).get("/Title") or "")
    except Exception as e:
        raise WebError(f"PDF не читается ({type(e).__name__})")
    if not text.strip():
        raise WebError("в PDF только картинки, текста нет")
    return title, "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def _render(url: str) -> Tuple[str, str]:
    """Открывает страницу в настоящем браузере без окна: нужно сайтам, которые рисуют текст скриптами."""
    from playwright.sync_api import sync_playwright

    def guard(route: Any) -> None:
        try:
            if route.request.resource_type in ("image", "media", "font"):
                return route.abort()
            check_public(route.request.url)
        except WebError:
            return route.abort()
        route.continue_()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_context(locale="ru-RU", service_workers="block", accept_downloads=False).new_page()
            page.route("**/*", guard)
            page.goto(url, timeout=15000, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=4000)
            except Exception:
                pass
            return _read_html(page.content())
        finally:
            browser.close()


def fetch(url: str, render: bool = True) -> Tuple[str, str, str]:
    """Адрес, заголовок и текст страницы или PDF."""
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        url, kind, data = _download(url)
    except httpx.HTTPError as e:
        raise WebError(f"сайт не отвечает ({type(e).__name__})")
    if "pdf" in kind or data[:5] == b"%PDF-":
        title, text = _read_pdf(data)
    elif not kind.partition(";")[0] or re.search(r"html|xml|text|json", kind):
        source = _decode(kind, data)
        title, text = ("", source) if re.search(r"text/plain|json", kind) else _read_html(source)
        if len(text) < 400 and render and "html" in kind:
            try:
                title, text = _render(url)
            except Exception as e:
                print(f"[web] Браузер не открыл страницу: {type(e).__name__}")
    else:
        raise WebError("это файл, а не страница с текстом")
    if not text.strip():
        raise WebError("на странице нет текста")
    return url, title or urlsplit(url).hostname or url, text


# --- Выбор нужного ---
def _stems(text: str) -> set:
    words = re.findall(r"[^\W_]{2,}", text.lower().replace("ё", "е"))
    return {w if re.search(r"\d", w) or len(w) < 5 else w[: max(4, len(w) - 2)] for w in words}


def passages(text: str, query: str, limit: int) -> str:
    """Куски текста, где больше всего слов из вопроса, в исходном порядке."""
    if len(text) <= limit:
        return text
    wanted = _stems(query)
    chunks, current = [], ""
    for line in text.splitlines():
        for piece in (line[i:i + 500] for i in range(0, len(line), 500)):
            if len(current) + len(piece) > 500:
                chunks.append(current)
                current = ""
            current += piece + "\n"
    chunks.append(current)
    scores = [len(wanted & _stems(c)) + (0.5 if i == 0 else 0) for i, c in enumerate(chunks)]
    picked, size = [], 0
    for i in sorted(range(len(chunks)), key=lambda i: (-scores[i], i)):
        if size + len(chunks[i]) > limit:
            break
        picked.append(i)
        size += len(chunks[i])
    return "\n[…]\n".join(chunks[i].strip() for i in sorted(picked)) or text[:limit]


# --- Источники поиска ---
def has_search_key() -> bool:
    return any(os.getenv(name, "").strip() for name in ("TAVILY_API_KEY", "OLLAMA_API_KEY"))


def _tavily(query: str) -> List[Dict[str, str]]:
    """Tavily: на бесплатном тарифе 1000 запросов в месяц."""
    res = httpx.post("https://api.tavily.com/search", json={"query": query, "max_results": 4}, timeout=TIMEOUT,
                     headers={"Authorization": f"Bearer {os.environ['TAVILY_API_KEY'].strip()}"})
    res.raise_for_status()
    return [{"title": r.get("title") or r["url"], "url": r["url"], "text": passages(r.get("content") or "", query, TEXT_LIMIT // 3)}
            for r in res.json().get("results", []) if r.get("url")]


def _ollama(query: str) -> List[Dict[str, str]]:
    """Официальный поиск Ollama: нужен ключ с оплаченным балансом."""
    import ollama

    client = ollama.Client(headers={"Authorization": f"Bearer {os.environ['OLLAMA_API_KEY'].strip()}"}, timeout=TIMEOUT)
    found = client.web_search(query, max_results=4).results
    return [{"title": r.title or r.url, "url": r.url, "text": passages(r.content or "", query, TEXT_LIMIT // 3)} for r in found if r.url]


def _web(query: str) -> List[Dict[str, str]]:
    """Поиск по всему интернету через сервис, для которого есть ключ."""
    return _tavily(query) if os.getenv("TAVILY_API_KEY", "").strip() else _ollama(query)


def _news(query: str) -> List[Dict[str, str]]:
    found: List[Any] = []
    # Сначала свежее, если о нём есть что почитать
    for period in (" when:30d", "") if re.search(r"новост|последн|свеж|сегодня", query, re.IGNORECASE) else ("",):
        res = httpx.get("https://news.google.com/rss/search", params={"q": query + period, "hl": "ru", "gl": "KZ", "ceid": "KZ:ru"},
                        headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
        res.raise_for_status()
        found = ET.fromstring(res.content).findall(".//item")
        if len(found) >= 3:
            break
    items = []
    for item in found[:6]:
        day = re.sub(r"^\w+, |\s\d\d:.*$", "", item.findtext("pubDate") or "")
        items.append({"title": item.findtext("title") or "", "url": item.findtext("link") or "", "text": f"Заголовок новости, {day}"})
    return items


def _wiki(query: str, lang: str) -> List[Dict[str, str]]:
    api = f"https://{lang}.wikipedia.org/w/api.php"
    with httpx.Client(headers=HEADERS, timeout=TIMEOUT) as client:
        found = client.get(api, params={"action": "query", "list": "search", "srsearch": query, "srlimit": 1, "format": "json"}).raise_for_status().json()
        titles = [r["title"] for r in found["query"]["search"]]
        if not titles:
            return []
        items = []
        for title in titles:
            pages = client.get(api, params={"action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "format": "json"}).json()
            text = next(iter(pages["query"]["pages"].values())).get("extract", "")
            if text:
                url = f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
                items.append({"title": f"{title} (Википедия)", "url": url, "text": passages(text, query, TEXT_LIMIT // 3)})
        return items


def _rates(query: str) -> List[Dict[str, str]]:
    """Официальный курс Нацбанка Казахстана."""
    today = datetime.now().strftime("%d.%m.%Y")
    res = httpx.get("https://nationalbank.kz/rss/get_rates.cfm", params={"fdate": today}, headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
    res.raise_for_status()
    rates = {i.findtext("title"): i for i in ET.fromstring(res.content).findall(".//item")}
    asked = [code for code, words in CURRENCIES if re.search(words, query, re.IGNORECASE)] or ["USD", "EUR", "RUB"]
    lines = [f"{rates[c].findtext('quant')} {c} = {rates[c].findtext('description')} тенге" for c in asked if c in rates]
    if not lines:
        return []
    return [{"title": "Нацбанк Казахстана", "url": "https://nationalbank.kz/", "text": f"Официальный курс на {today}: " + "; ".join(lines)}]


def search(query: str) -> List[Dict[str, str]]:
    """Ищет во всех доступных источниках сразу. Пустой список: ничего не нашлось."""
    news = re.search(r"новост|сегодня|вчера|последн|кто (?:вы|побед)|курс|20[2-9]\d|вышл|случил|событи", query, re.IGNORECASE)
    results: List[Dict[str, str]] = []
    paid = False
    if has_search_key():
        try:
            results = _web(query)
            paid = bool(results)
        except Exception as e:  # нет денег на счёте или сети: ищем в бесплатных источниках
            print(f"[web] Поиск по всему интернету недоступен: {type(e).__name__}: {e}")
    jobs = []
    if re.search(r"\bкурс\w*\b", query, re.IGNORECASE) and re.search("|".join(w for _, w in CURRENCIES) + "|валют|тенге", query, re.IGNORECASE):
        jobs.append((_rates, (query,)))
    if news or not paid:
        jobs.append((_news, (query,)))
    if not paid:
        jobs += [(_wiki, (query, "ru")), (_wiki, (query, "en"))]
    failed = 0
    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        for (job, _), future in [(j, pool.submit(j[0], *j[1])) for j in jobs]:
            try:
                results += future.result()
            except Exception as e:
                failed += 1
                print(f"[web] {job.__name__}: {type(e).__name__}: {e}")
    if not results and jobs and failed == len(jobs):
        raise WebError("поиск не отвечает, проверь интернет")
    return results


def weather(city: str) -> str:
    """Погода сейчас и на три дня, источник Open-Meteo."""
    with httpx.Client(headers=HEADERS, timeout=TIMEOUT) as client:
        places = client.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": city, "count": 1, "language": "ru"}).json().get("results")
        if not places:
            raise WebError(f"город «{city}» не нашёлся")
        place = places[0]
        data = client.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto", "forecast_days": 3, "wind_speed_unit": "ms",
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_min,temperature_2m_max,precipitation_probability_max",
        }).json()
    now, days = data["current"], data["daily"]
    lines = [
        f"{place['name']}: сейчас {now['temperature_2m']:.0f} °C, {WEATHER.get(now['weather_code'], 'без осадков')}, "
        f"ощущается как {now['apparent_temperature']:.0f} °C, ветер {now['wind_speed_10m']:.0f} м/с.", "",
    ]
    for i, name in enumerate(("Сегодня", "Завтра", "Послезавтра")):
        rain = days["precipitation_probability_max"][i]
        lines.append(
            f"- **{name}:** от {days['temperature_2m_min'][i]:.0f} до {days['temperature_2m_max'][i]:.0f} °C, "
            f"{WEATHER.get(days['weather_code'][i], 'без осадков')}" + (f", вероятность осадков {rain}%" if rain else "")
        )
    return "\n".join(lines)


def clean(text: str) -> str:
    """Одна строка без разметки: для заголовков ссылок."""
    return re.sub(r"[\[\]()<>`*|\n]+", " ", html.unescape(text)).strip()[:90]
