from __future__ import annotations

import os
import re
import uuid
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

from src.models import ContactInfo, SupplierProfile

PHONE_RE = re.compile(r"(?:\+7|8)[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
INN_RE = re.compile(r"(?:ИНН|инн)[\s:№\-]*(\d{10}|\d{12})\b")
TG_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/([a-zA-Z0-9_]{4,32})", re.IGNORECASE)
WA_RE = re.compile(r"(?:https?://)?(?:wa\.me|api\.whatsapp\.com/send\?phone=)(\+?\d{10,15})", re.IGNORECASE)

MOQ_SENTENCE_RE = re.compile(
    r"([^.!?\n]{0,70}(?:минимальн\w*\s+(?:сумм\w*|объ[её]м|заказ\w*|парти\w*)|мин\.?\s*заказ|заказ\s+от\s+\d)[^.!?\n]{0,90})",
    re.IGNORECASE,
)
MOQ_RUB_RE = re.compile(r"от\s*(\d[\d\s]{2,7})\s*(?:₽|руб|р\.)", re.IGNORECASE)
PRICE_RE = re.compile(
    r"((?:от\s*)?\d[\d\s]{1,6}(?:[.,]\d+)?(?:\s*[–\-]\s*\d[\d\s]{1,6})?\s*(?:₽|руб\.?)\s*/\s*(?:кг|шт|л|уп|кор|порц))",
    re.IGNORECASE,
)
DELIVERY_SENTENCE_RE = re.compile(
    r"([^.!?\n]{0,40}доставк\w*[^.!?\n]{10,140})",
    re.IGNORECASE,
)
PAYMENT_SENTENCE_RE = re.compile(
    r"([^.!?\n]{0,40}(?:отсрочк\w*|безнал\w*|постоплат\w*|с\s+ндс|оплат\w*\s+по\s+сч[её]т)[^.!?\n]{0,90})",
    re.IGNORECASE,
)

CERT_PATTERNS = [
    ("ТР ТС 021/2011", r"021/2011|тр\s*тс\s*021"),
    ("ТР ТС 005/2011 (упаковка)", r"005/2011|тр\s*тс\s*005"),
    ("Декларация ЕАЭС", r"декларац\w*\s+(?:соответстви\w*|еаэс|таможенн)|сертификат\w*\s+соответстви"),
    ("ХАССП / ISO 22000", r"хассп|haccp|iso\s*22000|исо\s*22000"),
    ("ФГИС «Меркурий»", r"меркури[йяю]|фгис|всд"),
    ("Честный Знак", r"честн\w*\s+знак"),
    ("ЭДО", r"\bэдо\b|диадок|сбис"),
    ("Халяль", r"халяль|halal"),
]

COLD_CHAIN_RE = re.compile(
    r"рефрижератор|мультитемператур|температурн\w*\s+режим|холодов\w*\s+цеп|-18\s*°?c|\+2\s*[…\-]\s*\+6",
    re.IGNORECASE,
)
COLD_CHAIN_EXCLUSION_BEFORE = re.compile(r"\b(?:без|нет)\s+(?:сво\w+\s+|собственн\w+\s+)?$", re.IGNORECASE)
COLD_CHAIN_EXCLUSION_AFTER = re.compile(
    r"^\s+(?:нет\b|не\s+(?:осуществля\w*|предоставля\w*|доставля\w*|использу\w*|соблюда\w*|поддержива\w*|доступ\w*))",
    re.IGNORECASE,
)


def _detect_cold_chain(text: str) -> Optional[bool]:
    statements = set()
    for sentence in re.split(r"[.!?;\n]+", text):
        for match in COLD_CHAIN_RE.finditer(sentence):
            suffix = re.sub(r"^\w+", "", sentence[match.end():])
            excluded = COLD_CHAIN_EXCLUSION_BEFORE.search(sentence[:match.start()]) or COLD_CHAIN_EXCLUSION_AFTER.match(suffix)
            statements.add(not excluded)
    return statements.pop() if len(statements) == 1 else None


def normalize_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned
    return cleaned


def extract_deterministic_hints(text: str) -> Dict[str, List[str]]:
    '''Детерминированно извлекает телефоны, email, мессенджеры и ИНН из сырого текста.'''
    phones = sorted(set(re.sub(r"\s+", " ", p).strip() for p in PHONE_RE.findall(text)))[:4]
    emails = sorted(
        set(
            e.lower()
            for e in EMAIL_RE.findall(text)
            if not e.lower().endswith((".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"))
        )
    )[:4]
    inns = sorted(set(INN_RE.findall(text)))[:2]
    tgs = sorted(set(f"Telegram: @{m}" for m in TG_RE.findall(text) if m.lower() not in ("share", "joinchat")))[:2]
    was = sorted(set(f"WhatsApp: +{m.lstrip('+')}" for m in WA_RE.findall(text)))[:2]
    return {"phones": phones, "emails": emails, "inns": inns, "messengers": tgs + was}


def _detect_certificates(text: str) -> List[str]:
    found = []
    for label, pattern in CERT_PATTERNS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            found.append(label)
    return found


def _infer_category(text: str, user_category: str) -> str:
    if user_category and user_category != "Все категории":
        return user_category
    low = text.lower()
    if any(w in low for w in ("упаковк", "контейнер", "ланч-бокс", "крафт-короб", "одноразов")):
        return "Упаковка для доставки еды"
    if any(w in low for w in ("суши", "ролл", "нори", "васаби", "паназиат", "wok")):
        return "Ингредиенты для суши, роллов и WOK"
    if any(w in low for w in ("кофе в з", "обжарк", "спешелти", "эспрессо")):
        return "Кофе, чай и напитки"
    if any(w in low for w in ("сыроварн", "моцарелл", "молочн", "мясн", "говядин")):
        return "Мясо, сыры и молочная группа"
    return "Мультикатегорийные продукты (HoReCa)"


def _infer_supplier_type(text: str) -> str:
    low = text.lower()
    if any(w in low for w in ("собственное производство", "производитель", "завод", "сыроварня", "обжарщик")):
        return "Производитель"
    if any(w in low for w in ("дистрибьютор", "федеральный поставщик")):
        return "Федеральный дистрибьютор"
    if "импорт" in low:
        return "Импортёр"
    return "Оптовый поставщик"


def _clean_snippet(s: str, max_len: int = 160) -> str:
    cleaned = re.sub(r"\s+", " ", (s or "")).strip(" -–—•|:,;")
    return cleaned[:max_len]


def parse_supplier_from_html_or_text(
    url: str,
    raw_text: str,
    title: str = "",
    meta_desc: str = "",
    extra_links_text: str = "",
    category_hint: str = "Все категории",
    region_hint: str = "Вся РФ",
) -> SupplierProfile:
    '''Чистый детерминированный разбор сайта поставщика без LLM и без API-ключей.'''
    parsed_url = urlparse(url)
    domain = parsed_url.netloc.replace("www.", "") or url
    full_blob = " ".join([title, meta_desc, raw_text, extra_links_text])

    hints = extract_deterministic_hints(full_blob)
    certs = _detect_certificates(full_blob)
    category = _infer_category(full_blob, category_hint)
    supplier_type = _infer_supplier_type(full_blob)

    name = _clean_snippet(re.split(r"[\|\—–\-:]", title)[0], 70) if title else ""
    if len(name) < 3:
        name = domain

    moq_match = MOQ_SENTENCE_RE.search(raw_text)
    moq_text = _clean_snippet(moq_match.group(1), 120) if moq_match else None
    moq_rub_estimate = None
    if moq_text:
        rub_m = MOQ_RUB_RE.search(moq_text)
        if rub_m:
            try:
                moq_rub_estimate = int(re.sub(r"\s+", "", rub_m.group(1)))
            except ValueError:
                moq_rub_estimate = None

    price_matches = PRICE_RE.findall(raw_text)
    price_range = ", ".join(dict.fromkeys(_clean_snippet(p, 40) for p in price_matches[:3])) or None

    dlv_match = DELIVERY_SENTENCE_RE.search(raw_text)
    delivery_terms = _clean_snippet(dlv_match.group(1), 150) if dlv_match else None
    has_cold_chain = _detect_cold_chain("\n".join([title, meta_desc, raw_text, extra_links_text]))

    pay_match = PAYMENT_SENTENCE_RE.search(raw_text)
    payment_terms = _clean_snippet(pay_match.group(1), 120) if pay_match else None

    summary = _clean_snippet(meta_desc, 220) if meta_desc else _clean_snippet(raw_text, 220)

    pros = []
    risks = []
    if hints["phones"] or hints["emails"]:
        pros.append("На сайте найдены прямые контакты для связи")
    if hints["inns"]:
        pros.append(f"Указан ИНН ({hints['inns'][0]}) — можно проверить контрагента")
    if certs:
        pros.append(f"Упомянуты документы/стандарты: {', '.join(certs[:3])}")
    if has_cold_chain:
        pros.append("Заявлена доставка с температурным режимом / рефрижератором")
    if not moq_text:
        risks.append("Минимальный объём заказа (MOQ) на странице не найден — уточнить в RFQ")
    if not price_range:
        risks.append("Открытые цены за единицу не найдены — запросить прайс-лист")
    if not certs:
        risks.append("Документы (ТР ТС / ХАССП / Меркурий) на странице не упомянуты")

    if region_hint not in ("Вся РФ", "Любой регион", ""):
        risks.append(f"Подтвердить доставку в выбранный регион: {region_hint}")

    evidence = {
        label: excerpt
        for label, excerpt in (("Минимальный заказ", moq_text), ("Условия доставки", delivery_terms), ("Прайс", price_range))
        if excerpt
    }
    return SupplierProfile(
        id=f"url-{uuid.uuid4().hex[:8]}",
        name=name,
        inn=hints["inns"][0] if hints["inns"] else None,
        category=category,
        subcategories=[],
        kitchen_formats=[],
        city="Уточнить",
        supplier_type=supplier_type,
        summary=summary or f"Профиль извлечён напрямую с сайта {domain}.",
        contacts=ContactInfo(
            phone=" / ".join(hints["phones"][:2]) if hints["phones"] else None,
            email=hints["emails"][0] if hints["emails"] else None,
            messenger=" / ".join(hints["messengers"][:2]) if hints["messengers"] else None,
            website=f"{parsed_url.scheme}://{parsed_url.netloc}/" if parsed_url.netloc else url,
            source_url=url,
            source_name=f"Прямой разбор сайта ({domain})",
        ),
        moq_text=moq_text,
        moq_rub_estimate=moq_rub_estimate,
        price_range=price_range,
        certificates=certs,
        delivery_terms=delivery_terms,
        has_cold_chain=has_cold_chain,
        payment_terms=payment_terms,
        pros=pros,
        risks=risks,
        sources={label: url for label in evidence},
        source_evidence=evidence,
        data_origin="url_parser",
    )


def fetch_and_parse_supplier_url(
    url: str,
    category_hint: str = "Все категории",
    region_hint: str = "Вся РФ",
    timeout: int = 8,
) -> Tuple[Optional[SupplierProfile], List[str]]:
    '''
    Zero-Key парсинг любого сайта поставщика:
    1. Прямой GET + apparent_encoding (поддержка cp1251) + BeautifulSoup (включая tel:/mailto:/t.me).
    2. Если сайт SPA/JS или закрыт — бесплатный fallback через Jina Reader (r.jina.ai, без ключа).
    3. Детерминированное извлечение профиля поставщика без LLM.
    '''
    import requests
    from bs4 import BeautifulSoup

    logs: List[str] = []
    norm_url = normalize_url(url)
    if not norm_url:
        return None, ["Укажите корректный URL сайта."]

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
        ),
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    }

    title = ""
    meta_desc = ""
    extra_links_text = ""
    raw_text = ""

    logs.append(f"Загрузка страницы: {norm_url}")
    try:
        resp = requests.get(norm_url, headers=headers, timeout=timeout)
        if resp.status_code == 200 and "text/html" in resp.headers.get("content-type", ""):
            if resp.apparent_encoding:
                resp.encoding = resp.apparent_encoding
            soup = BeautifulSoup(resp.text, "html.parser")
            if soup.title and soup.title.string:
                title = soup.title.string.strip()
            meta_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
            if meta_tag and meta_tag.get("content"):
                meta_desc = str(meta_tag["content"]).strip()

            hrefs = []
            for a in soup.find_all("a", href=True):
                h = a["href"].strip()
                if h.startswith(("tel:", "mailto:")) or any(k in h.lower() for k in ("t.me/", "wa.me/", "whatsapp")):
                    hrefs.append(h.replace("tel:", " ").replace("mailto:", " "))
            extra_links_text = " ".join(hrefs)

            for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
                tag.decompose()
            raw_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            logs.append(f"Прямой HTML получен ({len(raw_text)} симв., кодировка: {resp.encoding}).")
        else:
            logs.append(f"Прямой HTTP вернул статус {resp.status_code} — пробую бесплатный Jina Reader...")
    except Exception as exc:
        logs.append(f"Прямой запрос не удался ({type(exc).__name__}) — пробую бесплатный Jina Reader...")

    if len(raw_text) < 300:
        try:
            jina_headers = {"Accept": "text/plain"}
            jina_key = os.getenv("JINA_API_KEY", "").strip()
            if jina_key:
                jina_headers["Authorization"] = f"Bearer {jina_key}"
            j_resp = requests.get(f"https://r.jina.ai/{norm_url}", headers=jina_headers, timeout=12)
            if j_resp.status_code == 200 and len(j_resp.text.strip()) > len(raw_text):
                raw_text = re.sub(r"\s+", " ", j_resp.text)
                if not title:
                    m_title = re.search(r"Title:\s*(.+?)\s+URL Source:", j_resp.text)
                    if m_title:
                        title = m_title.group(1).strip()
                logs.append(f"Jina Reader успешно извлёк текст ({len(raw_text)} симв., 0 ключей).")
        except Exception as exc:
            logs.append(f"Jina Reader недоступен ({type(exc).__name__}).")

    if len(raw_text) < 40 and not title:
        logs.append("Не удалось прочитать контент сайта (возможна строгая защита от ботов).")
        return None, logs

    profile = parse_supplier_from_html_or_text(
        url=norm_url,
        raw_text=raw_text[:18000],
        title=title,
        meta_desc=meta_desc,
        extra_links_text=extra_links_text,
        category_hint=category_hint,
        region_hint=region_hint,
    )
    logs.append(f"Профиль «{profile.name}» собран и готов к скорингу.")
    return profile, logs
