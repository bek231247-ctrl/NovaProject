from __future__ import annotations

import concurrent.futures
import json
import re
import time
import urllib.parse
from datetime import datetime
from typing import Any

# Курс для корректного сравнения цен, если площадка вернёт цену в рублях
RUB_TO_KZT = 5.5

# Код города Kaspi (КАТО): Актобе = 151010000, Алматы = 750000000, Астана = 710000000
KASPI_CITY_ID = "151010000"

# Кэш результатов в памяти (10 минут)
CACHE_TTL_SECONDS = 600
_SEARCH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

RUSSIAN_MONTHS = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4,
    "ма": 5, "июн": 6, "июл": 7, "август": 8,
    "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}

KASPI_DURATION_MAP = {
    "EXPRESS": (0, "Экспресс (сегодня)"),
    "TODAY": (0, "Сегодня"),
    "TOMORROW": (1, "Завтра"),
    "TILL_2_DAYS": (2, "До 2 дней"),
    "TILL_3_DAYS": (3, "До 3 дней"),
    "TILL_5_DAYS": (5, "До 5 дней"),
    "MORE_THAN_5_DAYS": (7, "Более 5 дней"),
}

BOT_BLOCK_MARKERS = (
    "captcha", "капча", "подтвердите, что вы не робот",
    "доступ ограничен", "access denied", "cloudflare", "antibot",
)


def build_store_links(query: str) -> list[dict[str, str]]:
    """Формирует прямые ссылки на поиск по всем 5 площадкам."""
    q = urllib.parse.quote(query)
    q_google = urllib.parse.quote(f"{query} купить")
    return [
        {"name": "Kaspi", "url": f"https://kaspi.kz/shop/search/?text={q}"},
        {"name": "Ozon", "url": f"https://www.ozon.ru/search/?text={q}"},
        {"name": "Wildberries", "url": f"https://www.wildberries.kz/catalog/0/search.aspx?search={q}"},
        {"name": "AliExpress", "url": f"https://aliexpress.ru/wholesale?SearchText={q}"},
        {"name": "Google", "url": f"https://www.google.com/search?q={q_google}"},
    ]


def _parse_price(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d.,]", "", value).replace(",", ".")
        if cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "")
        try:
            num = float(cleaned)
            return num if num > 0 else None
        except ValueError:
            return None
    return None


def _parse_delivery_days(text: str) -> int | None:
    if not text:
        return None
    low = text.strip().lower()
    if "сегодня" in low or "экспресс" in low:
        return 0
    if "послезавтра" in low:
        return 2
    if "завтра" in low:
        return 1

    m_days = re.search(r"(\d+)\s*(?:[-–]\s*\d+\s*)?дн", low)
    if m_days:
        return int(m_days.group(1))

    m_date = re.search(r"(\d{1,2})\s+([а-яё]+)", low)
    if m_date:
        day = int(m_date.group(1))
        month_word = m_date.group(2)
        for prefix, month_num in RUSSIAN_MONTHS.items():
            if month_word.startswith(prefix):
                now = datetime.now()
                year = now.year
                try:
                    target = datetime(year, month_num, day)
                    if (target - now).days < -1:
                        target = datetime(year + 1, month_num, day)
                    return max(0, (target.date() - now.date()).days)
                except ValueError:
                    return None
    return None


def _normalize_item(
    *,
    store: str,
    title: str,
    price: float | None,
    currency: str,
    delivery_days: int | None,
    delivery_text: str,
    url: str,
    rating: Any = None,
    source: str = "json",
) -> dict[str, Any] | None:
    clean_title = re.sub(r"\s+", " ", (title or "").strip())
    if not clean_title or price is None or price <= 0:
        return None

    cur = (currency or "₸").strip()
    if cur.upper() in ("KZT", "ТГ", "₸"):
        cur = "₸"
        price_kzt = round(price)
    elif cur.upper() in ("RUB", "РУБ", "₽"):
        cur = "₽"
        price_kzt = round(price * RUB_TO_KZT)
    else:
        price_kzt = round(price)

    if delivery_days is None and delivery_text:
        delivery_days = _parse_delivery_days(delivery_text)

    if not delivery_text:
        if delivery_days == 0:
            delivery_text = "Сегодня"
        elif delivery_days == 1:
            delivery_text = "Завтра"
        elif delivery_days is not None:
            delivery_text = f"~{delivery_days} дн."
        else:
            delivery_text = "Уточнить в карточке"

    rating_val = None
    if rating is not None:
        try:
            rating_val = round(float(str(rating).replace(",", ".")), 1)
        except (TypeError, ValueError):
            rating_val = None

    return {
        "store": store,
        "title": clean_title[:140],
        "price": round(price),
        "currency": cur,
        "price_kzt": price_kzt,
        "delivery_days": delivery_days,
        "delivery_text": delivery_text,
        "rating": rating_val,
        "url": url,
        "source": source,
    }


def _extract_kaspi_from_payloads(payloads: list[Any], limit: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def walk(node: Any) -> None:
        if len(items) >= limit:
            return
        if isinstance(node, list):
            for el in node:
                walk(el)
            return
        if not isinstance(node, dict):
            return

        title = node.get("title") or node.get("name")
        price_raw = node.get("unitPrice") or node.get("unitSalePrice") or node.get("price")
        link = node.get("shopLink") or node.get("url")
        if title and price_raw and link and isinstance(link, str) and ("/shop/p/" in link or "kaspi.kz/shop/p/" in link):
            full_url = urllib.parse.urljoin("https://kaspi.kz", link)
            if full_url not in seen_urls:
                price = _parse_price(price_raw)
                dur_code = str(node.get("deliveryDuration") or "").upper()
                d_days, d_text = KASPI_DURATION_MAP.get(dur_code, (None, ""))

                if not d_text:
                    raw_del = node.get("deliveryDate") or node.get("deliveryText") or ""
                    if isinstance(raw_del, str) and raw_del.strip():
                        d_text = raw_del.strip()
                        d_days = _parse_delivery_days(d_text)

                norm = _normalize_item(
                    store="Kaspi",
                    title=str(title),
                    price=price,
                    currency="₸",
                    delivery_days=d_days,
                    delivery_text=d_text,
                    url=full_url,
                    rating=node.get("rating"),
                    source="json",
                )
                if norm:
                    seen_urls.add(full_url)
                    items.append(norm)
            return

        for v in node.values():
            if isinstance(v, (dict, list)):
                walk(v)

    for p in payloads:
        walk(p)
        if len(items) >= limit:
            break
    return items


def _extract_kaspi_from_dom(page: Any, limit: int) -> list[dict[str, Any]]:
    """Быстрое извлечение карточек Kaspi напрямую из DOM, если JSON не перехватился."""
    items: list[dict[str, Any]] = []
    try:
        cards = page.locator(".item-card")
        count = min(cards.count(), limit)
        for i in range(count):
            card = cards.nth(i)
            link_el = card.locator("a.item-card__name-link").first
            price_el = card.locator(".item-card__prices-price").first
            if link_el.count() == 0 or price_el.count() == 0:
                continue
            title = (link_el.inner_text(timeout=1000) or "").strip()
            href = link_el.get_attribute("href", timeout=1000) or ""
            price_text = (price_el.inner_text(timeout=1000) or "").strip()
            full_url = urllib.parse.urljoin("https://kaspi.kz", href) if href else "https://kaspi.kz/shop/"

            delivery_text = ""
            delivery_days = None
            for sel in (
                ".item-card__delivery",
                ".item-card__badges",
                "[class*='delivery']",
            ):
                try:
                    el = card.locator(sel).first
                    if el.count() > 0:
                        txt = (el.inner_text(timeout=400) or "").strip()
                        if txt:
                            delivery_text = re.sub(r"\s+", " ", txt)[:60]
                            delivery_days = _parse_delivery_days(delivery_text)
                            break
                except Exception:
                    continue

            norm = _normalize_item(
                store="Kaspi",
                title=title,
                price=_parse_price(price_text),
                currency="₸",
                delivery_days=delivery_days,
                delivery_text=delivery_text,
                url=full_url,
                source="dom",
            )
            if norm:
                items.append(norm)
    except Exception:
        pass
    return items


def _with_kaspi_city(url: str, city_id: str = KASPI_CITY_ID) -> str:
    """Добавляет параметр города ?c=city_id к URL товара Kaspi."""
    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    if "c" not in qs:
        qs["c"] = [city_id or KASPI_CITY_ID]
    new_query = urllib.parse.urlencode(qs, doseq=True)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))


def _enrich_kaspi_delivery_top_n(
    context: Any,
    items: list[dict[str, Any]],
    top_n: int = 3,
    city_id: str = KASPI_CITY_ID,
) -> None:
    """Дозагружает срок доставки первого (самого дешёвого) продавца для топ-N карточек Kaspi."""
    candidates = [
        it for it in items
        if it.get("store") == "Kaspi"
        and it.get("delivery_days") is None
        and isinstance(it.get("url"), str)
        and "/shop/p/" in it["url"]
    ][:top_n]

    if not candidates:
        return

    page = context.new_page()
    try:
        for it in candidates:
            try:
                target_url = _with_kaspi_city(it["url"], city_id=city_id)
                resp = page.goto(target_url, wait_until="domcontentloaded", timeout=6500)
                if resp is not None and resp.status in (403, 429):
                    continue

                try:
                    page.wait_for_selector("text=/Postomat|Доставка/i", timeout=2500)
                except Exception:
                    page.wait_for_timeout(600)

                body_text = page.inner_text("body", timeout=2000) or ""
                low = body_text.lower()
                if any(m in low for m in BOT_BLOCK_MARKERS):
                    continue

                candidates_text = re.findall(
                    r"(?:postomat|доставка(?:\s+межгород)?|курьер)[^\n]{0,45}?(?:\d{1,2}\s+[а-яё]+|сегодня|завтра|послезавтра|\d+\s*дн\w*)",
                    low,
                )

                # Берём первую валидную дату — она соответствует самому дешёвому продавцу (верхняя строка таблицы)
                for raw_match in candidates_text:
                    cleaned_match = re.sub(r"\s+", " ", raw_match).strip()
                    date_part = re.search(
                        r"(?:сегодня|завтра|послезавтра|\d{1,2}\s+[а-яё]+|\d+\s*дн\w*)",
                        cleaned_match,
                    )
                    parse_target = date_part.group(0) if date_part else cleaned_match
                    days = _parse_delivery_days(parse_target)
                    if days is not None:
                        it["delivery_text"] = parse_target.capitalize()[:60]
                        it["delivery_days"] = days
                        break
            except Exception:
                continue
    finally:
        try:
            page.close()
        except Exception:
            pass


def _extract_ozon_from_payloads(payloads: list[Any], limit: int) -> list[dict[str, Any]]:
    """Извлекает карточки Ozon из перехваченных JSON-ответов (composer-api)."""
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def walk(node: Any) -> None:
        if len(items) >= limit:
            return
        if isinstance(node, list):
            for el in node:
                walk(el)
            return
        if not isinstance(node, dict):
            return

        action = node.get("action")
        link = action.get("link") if isinstance(action, dict) else node.get("link")
        main_state = node.get("mainState")
        if isinstance(link, str) and "/product/" in link and isinstance(main_state, list):
            title = ""
            price_str = ""
            currency = "₽"
            for st in main_state:
                if not isinstance(st, dict):
                    continue
                atom = st.get("atom")
                if not isinstance(atom, dict):
                    continue
                st_type = str(st.get("type") or "")
                if st_type == "textAtom" or "textAtom" in atom:
                    ta = atom.get("textAtom") if isinstance(atom.get("textAtom"), dict) else atom
                    t_val = ta.get("text")
                    if isinstance(t_val, str) and len(t_val) > len(title):
                        title = t_val.strip()
                elif st_type == "priceV2" or "priceV2" in atom:
                    pv2 = atom.get("priceV2") if isinstance(atom.get("priceV2"), dict) else atom
                    p_list = pv2.get("price") or []
                    if isinstance(p_list, list) and p_list and isinstance(p_list[0], dict):
                        price_str = str(p_list[0].get("text") or "")
                        if "₸" in price_str or "тг" in price_str.lower():
                            currency = "₸"
                        elif "₽" in price_str or "руб" in price_str.lower():
                            currency = "₽"

            if title and price_str:
                full_url = urllib.parse.urljoin("https://www.ozon.ru", link.split("?")[0])
                if full_url not in seen_urls:
                    norm = _normalize_item(
                        store="Ozon",
                        title=title,
                        price=_parse_price(price_str),
                        currency=currency,
                        delivery_days=None,
                        delivery_text="",
                        url=full_url,
                        source="json",
                    )
                    if norm:
                        seen_urls.add(full_url)
                        items.append(norm)
            return

        for v in node.values():
            if isinstance(v, (dict, list)):
                walk(v)

    for p in payloads:
        walk(p)
        if len(items) >= limit:
            break
    return items


def _extract_ozon_from_dom(page: Any, limit: int) -> list[dict[str, Any]]:
    """Быстрое извлечение карточек Ozon напрямую из DOM."""
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    try:
        links = page.locator("a[href*='/product/']")
        total = min(links.count(), limit * 4)
        for i in range(total):
            if len(items) >= limit:
                break
            a_el = links.nth(i)
            href = a_el.get_attribute("href", timeout=800) or ""
            if "/product/" not in href:
                continue
            full_url = urllib.parse.urljoin("https://www.ozon.ru", href.split("?")[0])
            if full_url in seen_urls:
                continue

            card_text = (a_el.inner_text(timeout=800) or "").strip()
            if not card_text:
                continue
            m_price = re.search(r"(\d[\d\s]{1,7})\s*(₸|₽)", card_text)
            if not m_price:
                continue

            price = _parse_price(m_price.group(1))
            currency = m_price.group(2)
            parts = [ln.strip() for ln in card_text.splitlines() if len(ln.strip()) > 6]
            title = max(parts, key=len) if parts else ""
            norm = _normalize_item(
                store="Ozon",
                title=title,
                price=price,
                currency=currency,
                delivery_days=None,
                delivery_text="",
                url=full_url,
                source="dom",
            )
            if norm:
                seen_urls.add(full_url)
                items.append(norm)
    except Exception:
        pass
    return items


def _llm_fallback_extract(
    store_name: str,
    page_text: str,
    fallback_url: str,
    model_name: str,
    limit: int,
) -> list[dict[str, Any]]:
    """Быстрый резервный разбор через локальную модель, только если на странице реально есть цены."""
    cleaned = re.sub(r"\s+", " ", page_text or "").strip()
    low = cleaned.lower()

    if len(cleaned) < 150:
        return []
    if any(marker in low for marker in BOT_BLOCK_MARKERS):
        return []
    if not re.search(r"\d[\d\s]{1,7}\s*(?:₸|₽|тг|руб)", low):
        return []

    snippet = cleaned[:2200]

    try:
        import ollama
    except ImportError:
        return []

    prompt = (
        f"Извлеки до {limit} товаров с {store_name} из текста. "
        'Верни СТРОГО JSON: {"items": [{"title": "...", "price": 12500, "currency": "₸", "delivery_text": "завтра", "delivery_days": 1}]}\n'
        'Не выдумывай данные; если срока нет, ставь delivery_text: "" и delivery_days: null.\n\n'
        f"{snippet}"
    )

    kwargs: dict[str, Any] = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "options": {"temperature": 0.0, "num_predict": 350, "num_ctx": 12288},
        "format": "json",
    }
    try:
        resp = ollama.chat(**kwargs, think=False)
    except TypeError:
        try:
            resp = ollama.chat(**kwargs)
        except Exception:
            return []
    except Exception:
        return []

    raw = (resp.message.content or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not m:
            return []
        try:
            parsed = json.loads(m.group(0))
        except json.JSONDecodeError:
            return []

    raw_items = parsed.get("items") if isinstance(parsed, dict) else parsed
    if not isinstance(raw_items, list):
        return []

    out: list[dict[str, Any]] = []
    for row in raw_items[:limit]:
        if not isinstance(row, dict):
            continue
        d_days = row.get("delivery_days")
        if not isinstance(d_days, int):
            d_days = None
        norm = _normalize_item(
            store=store_name,
            title=str(row.get("title") or ""),
            price=_parse_price(row.get("price")),
            currency=str(row.get("currency") or "₸"),
            delivery_days=d_days,
            delivery_text=str(row.get("delivery_text") or ""),
            url=fallback_url,
            source="llm_fallback",
        )
        if norm:
            out.append(norm)
    return out


def _scrape_single_store_thread(
    store_name: str,
    search_url: str,
    url_keywords: tuple[str, ...],
    extractor: Any,
    dom_extractor: Any,
    model_name: str,
    limit: int,
    enrich_top_n: int = 3,
    city_id: str = KASPI_CITY_ID,
) -> tuple[list[dict[str, Any]], str | None]:
    """Запускает отдельный поток Playwright для одной площадки с быстрым выходом при 403/429."""
    from playwright.sync_api import sync_playwright

    t0 = time.perf_counter()
    payloads: list[Any] = []
    items: list[dict[str, Any]] = []
    warning: str | None = None
    blocked_statuses: list[int] = []
    source_tag = "none"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-gpu",
                    "--no-sandbox",
                ],
            )
            try:
                context = browser.new_context(
                    locale="ru-RU",
                    viewport={"width": 1280, "height": 800},
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                )

                if store_name == "Kaspi":
                    context.add_cookies([
                        {
                            "name": "kaspi.storefront.cookie.city",
                            "value": city_id or KASPI_CITY_ID,
                            "domain": ".kaspi.kz",
                            "path": "/",
                        }
                    ])

                # Блокируем тяжёлые медиа-ресурсы для всех вкладок контекста (включая дозагрузку топ-3)
                context.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in ("image", "media", "font")
                    else route.continue_(),
                )

                page = context.new_page()

                def handle_response(response: Any) -> None:
                    try:
                        status = response.status
                        r_url = response.url.lower()
                        is_main_or_api = (
                            r_url.startswith(search_url.lower().split("?")[0])
                            or any(kw in r_url for kw in url_keywords)
                        )
                        if status in (403, 429) and is_main_or_api:
                            blocked_statuses.append(status)
                            return
                        if status != 200:
                            return
                        if not any(kw in r_url for kw in url_keywords):
                            return
                        ctype = (response.headers.get("content-type") or "").lower()
                        if "json" not in ctype and "javascript" not in ctype:
                            return
                        data = response.json()
                        if isinstance(data, (dict, list)):
                            payloads.append(data)
                    except Exception:
                        pass

                page.on("response", handle_response)

                resp = page.goto(search_url, wait_until="domcontentloaded", timeout=10000)
                if resp is not None and resp.status in (403, 429):
                    blocked_statuses.append(resp.status)

                if blocked_statuses:
                    source_tag = f"blocked_{blocked_statuses[0]}"
                    warning = f"{store_name}: площадка заблокировала запрос (HTTP {blocked_statuses[0]})."
                else:
                    for _ in range(32):
                        if blocked_statuses:
                            break
                        if payloads:
                            items = extractor(payloads, limit)
                            if items:
                                source_tag = "json"
                                break
                        page.wait_for_timeout(250)

                    if not items and not blocked_statuses and dom_extractor is not None:
                        items = dom_extractor(page, limit)
                        if items:
                            source_tag = "dom"

                    if not items and not blocked_statuses:
                        try:
                            body_text = page.inner_text("body", timeout=3000)
                        except Exception:
                            body_text = ""
                        items = _llm_fallback_extract(store_name, body_text, search_url, model_name, limit)
                        if items:
                            source_tag = "llm"
                        else:
                            warning = f"{store_name}: товары не получены (защита от ботов или пустая выдача)."
                    elif not items and blocked_statuses:
                        source_tag = f"blocked_{blocked_statuses[0]}"
                        warning = f"{store_name}: площадка заблокировала запрос (HTTP {blocked_statuses[0]})."

                    if items and store_name == "Kaspi" and enrich_top_n > 0:
                        items_sorted_local = sorted(items, key=lambda x: x["price_kzt"])
                        _enrich_kaspi_delivery_top_n(context, items_sorted_local, top_n=enrich_top_n, city_id=city_id)

                context.close()
            finally:
                browser.close()
    except Exception as e:
        source_tag = f"err:{type(e).__name__}"
        warning = f"{store_name}: не удалось загрузить выдачу ({type(e).__name__})."

    elapsed = round(time.perf_counter() - t0, 1)
    print(
        f"[marketplace] {store_name}: найдено {len(items)} ({source_tag}) за {elapsed}с "
        f"| json_hits={len(payloads)} | blocked={blocked_statuses}",
        flush=True,
    )
    return items, warning


def search_marketplaces(
    part_name: str,
    specs: str = "",
    model_name: str = "qwen3.5:4b",
    limit_per_store: int = 6,
    enrich_top_n: int = 3,
    city_id: str = KASPI_CITY_ID,
) -> dict[str, Any]:
    """Ищет предложения на Kaspi с кэшем, ранним выходом и дозагрузкой доставки для топ-N."""
    effective_city = (city_id or KASPI_CITY_ID).strip() or KASPI_CITY_ID
    query = f"{part_name.strip()} {specs.strip()}".strip()
    cache_key = f"{query.lower()}::city{effective_city}::top{enrich_top_n}"

    cached = _SEARCH_CACHE.get(cache_key)
    if cached and (time.time() - cached[0] < CACHE_TTL_SECONDS):
        return {**cached[1], "from_cache": True}

    store_links = build_store_links(query)
    warnings: list[str] = []
    all_items: list[dict[str, Any]] = []

    try:
        import playwright  # noqa: F401
    except ImportError:
        return {
            "query": query,
            "items": [],
            "best_price": None,
            "fastest_delivery": None,
            "store_links": store_links,
            "warnings": [
                "Playwright не установлен. Выполни: python -m pip install playwright && python -m playwright install chromium"
            ],
        }

    q_enc = urllib.parse.quote(query)
    # Ozon на автоматический запрос отвечает 403 (проверено 19.12.2026), поэтому остаётся ссылкой.
    # Его парсеры выше готовы: если появится официальный доступ, добавь площадку сюда.
    targets = [
        (
            "Kaspi",
            f"https://kaspi.kz/shop/search/?text={q_enc}",
            ("product-view", "pl/results", "api/v2", "search"),
            _extract_kaspi_from_payloads,
            _extract_kaspi_from_dom,
        ),
    ]

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        futures = [
            pool.submit(
                _scrape_single_store_thread,
                store_name,
                url,
                keywords,
                extractor,
                dom_extractor,
                model_name,
                limit_per_store,
                enrich_top_n,
                effective_city,
            )
            for store_name, url, keywords, extractor, dom_extractor in targets
        ]
        for fut in concurrent.futures.as_completed(futures):
            try:
                found, warn = fut.result()
                all_items.extend(found)
                if warn:
                    warnings.append(warn)
            except Exception as e:
                warnings.append(f"Ошибка потока поиска: {type(e).__name__}")

    dedup: dict[str, dict[str, Any]] = {}
    for it in all_items:
        key = f"{it['store']}::{it['title'].lower()}::{it['price_kzt']}"
        if key not in dedup:
            dedup[key] = it

    items_sorted = sorted(dedup.values(), key=lambda x: x["price_kzt"])

    best_price = items_sorted[0] if items_sorted else None
    with_delivery = [it for it in items_sorted if it.get("delivery_days") is not None]
    fastest_delivery = (
        min(with_delivery, key=lambda x: (x["delivery_days"], x["price_kzt"]))
        if with_delivery
        else None
    )

    result = {
        "query": query,
        "items": items_sorted,
        "best_price": best_price,
        "fastest_delivery": fastest_delivery,
        "store_links": store_links,
        "warnings": warnings,
    }

    if items_sorted:
        _SEARCH_CACHE[cache_key] = (time.time(), result)

    return result
