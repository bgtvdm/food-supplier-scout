from __future__ import annotations

import json
import os
import re
import uuid
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from src.models import ContactInfo, SupplierProfile
from src.url_parser import extract_deterministic_hints, fetch_and_parse_supplier_url

SYSTEM_EXTRACTION_PROMPT = '''Ты — AI-аналитик по закупкам в сфере food-индустрии РФ (HoReCa, рестораны доставки, пищевое производство).
Извлеки структурированный список РЕАЛЬНЫХ поставщиков продуктов питания, ингредиентов или упаковки из предоставленных веб-источников.

ПРАВИЛА СТРОГОЙ ДОСТОВЕРНОСТИ (ZERO HALLUCINATION):
1. Никогда не выдумывай телефоны, email, ИНН, цены, сертификаты или минимальный заказ. Если факта нет в источнике — ставь null (или []).
2. Отбрасывай статьи, новости, вакансии и общие списки — оставляй только реальные компании (производители, дистрибьюторы, оптовые базы, импортёры).
3. Всегда сохраняй реальный URL в contacts.source_url и официальный сайт в contacts.website.
4. Для каждого поставщика укажи 1–3 конкретных плюса (pros) и 1–2 риска/пробела (risks).

Верни СТРОГО валидный JSON:
{
  "suppliers": [
    {
      "name": "Название компании",
      "inn": null,
      "category": "Категория",
      "subcategories": ["товар 1", "товар 2"],
      "kitchen_formats": ["Пицца", "Суши и роллы"],
      "city": "Город базирования",
      "regions_served": ["Город", "Вся РФ"],
      "supplier_type": "Федеральный дистрибьютор | Производитель | Импортёр | Оптовый поставщик",
      "summary": "1-2 предложения о специализации",
      "contacts": {
        "phone": null,
        "email": null,
        "messenger": null,
        "website": "https://...",
        "source_url": "https://...",
        "source_name": "Домен / источник"
      },
      "moq_text": null,
      "moq_rub_estimate": null,
      "price_range": null,
      "certificates": [],
      "delivery_terms": null,
      "has_cold_chain": null,
      "payment_terms": null,
      "pros": [],
      "risks": []
    }
  ]
}
'''


def _build_search_queries(product_query: str, category: str, region: str) -> List[str]:
    base = product_query.strip() if product_query.strip() else category
    region_part = "" if region in ("Вся РФ", "Любой регион", "") else region
    return [
        f"поставщик {base} оптом HoReCa {region_part} прайс контакты".strip(),
        f"производитель дистрибьютор {base} оптом {region_part} доставка минимальный заказ".strip(),
    ]


def search_web_leads(product: str, region: str, api_key: str) -> list[dict[str, str]]:
    import requests

    location = "" if region in ("Вся РФ", "Любой регион") else region
    try:
        response = requests.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"query": f"{product} {location} оптом поставщик доставка".strip(), "search_depth": "basic",
                  "max_results": 5, "auto_parameters": False, "include_answer": False},
            timeout=(3, 7), allow_redirects=False,
        )
        if response.status_code != 200:
            raise ValueError
        payload = response.json()
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise ValueError
    except (requests.RequestException, ValueError):
        raise ValueError("Веб-поиск сейчас недоступен. Проверьте подключение провайдера или добавьте источник вручную.") from None

    leads = {}
    for result in results[:5]:
        if not isinstance(result, dict) or not isinstance(url := result.get("url"), str) or len(url) > 2000:
            continue
        try:
            page = urlsplit(url)
        except ValueError:
            continue
        if page.scheme in {"http", "https"} and page.hostname and not page.username and not page.password:
            title = result.get("title")
            leads.setdefault(url, {"title": title[:200] if isinstance(title, str) and title.strip() else page.hostname, "url": url})
    return list(leads.values())


def _search_exa(queries: List[str], exa_key: str, max_results: int = 8) -> List[Dict]:
    '''Exa AI Search ($10 бесплатных кредитов/мес без карты) — возвращает выдачу сразу с текстом страниц.'''
    import requests

    seen_urls = set()
    collected: List[Dict] = []
    for q in queries:
        resp = requests.post(
            "https://api.exa.ai/search",
            headers={"x-api-key": exa_key, "Content-Type": "application/json"},
            json={
                "query": q,
                "numResults": max(4, max_results // len(queries) + 1),
                "contents": {"text": {"maxCharacters": 2500}},
            },
            timeout=15,
        )
        if resp.status_code != 200:
            continue
        for item in resp.json().get("results", []):
            url = item.get("url", "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                collected.append(
                    {
                        "title": item.get("title", ""),
                        "url": url,
                        "content": item.get("text", ""),
                        "has_full_text": True,
                    }
                )
    return collected[:max_results]


def _search_tavily(queries: List[str], tavily_key: str, max_results: int = 8) -> List[Dict]:
    from tavily import TavilyClient

    client = TavilyClient(api_key=tavily_key)
    seen_urls = set()
    collected: List[Dict] = []
    for q in queries:
        resp = client.search(
            query=q,
            search_depth="advanced",
            max_results=max(4, max_results // len(queries) + 2),
            include_raw_content=False,
        )
        for item in resp.get("results", []):
            url = item.get("url", "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                collected.append(
                    {
                        "title": item.get("title", ""),
                        "url": url,
                        "content": item.get("content", ""),
                        "has_full_text": False,
                    }
                )
    return collected[:max_results]


def _search_ddgs(queries: List[str], max_results: int = 8) -> List[Dict]:
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS

    seen_urls = set()
    collected: List[Dict] = []
    with DDGS() as ddgs:
        for q in queries:
            try:
                results = list(ddgs.text(q, region="ru-ru", max_results=5))
            except Exception:
                results = []
            for item in results:
                url = item.get("href", "")
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    collected.append(
                        {
                            "title": item.get("title", ""),
                            "url": url,
                            "content": item.get("body", ""),
                            "has_full_text": False,
                        }
                    )
    return collected[:max_results]


def _parse_json_from_llm(raw_text: str) -> dict:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _extract_openai_compatible(
    context_blob: str,
    user_request: str,
    api_key: str,
    model: str,
    base_url: Optional[str] = None,
) -> dict:
    '''Поддерживает OpenAI, Groq (бесплатный без карты) и OpenRouter (:free).'''
    from openai import OpenAI

    kwargs = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = base_url
    client = OpenAI(**kwargs)

    req_params = {
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": SYSTEM_EXTRACTION_PROMPT},
            {
                "role": "user",
                "content": f"Запрос пользователя: {user_request}\n\nСобранные веб-источники:\n{context_blob}",
            },
        ],
    }
    if not base_url or "groq.com" in base_url:
        req_params["response_format"] = {"type": "json_object"}

    response = client.chat.completions.create(**req_params)
    return _parse_json_from_llm(response.choices[0].message.content or "{}")


def _extract_with_gemini(context_blob: str, user_request: str, api_key: str, model: str) -> dict:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=model,
        contents=f"Запрос пользователя: {user_request}\n\nСобранные веб-источники:\n{context_blob}",
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_EXTRACTION_PROMPT,
            temperature=0.1,
            response_mime_type="application/json",
        ),
    )
    return _parse_json_from_llm(response.text or "{}")


def _search_and_extract_gemini_grounded(user_request: str, api_key: str, model: str) -> dict:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = (
        f"Найди через Google Search 5–7 РЕАЛЬНЫХ российских B2B-поставщиков по запросу:\n"
        f"{user_request}\n\n"
        f"Собери только подтверждённые факты с их официальных сайтов и верни строго JSON по схеме из системной инструкции."
    )
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_EXTRACTION_PROMPT,
            temperature=0.1,
            tools=[types.Tool(google_search=types.GoogleSearch())],
        ),
    )
    return _parse_json_from_llm(response.text or "{}")


def _normalize_profiles(parsed: dict, default_category: str) -> List[SupplierProfile]:
    suppliers: List[SupplierProfile] = []
    for raw in parsed.get("suppliers", []):
        try:
            contacts_data = raw.get("contacts") or {}
            profile = SupplierProfile(
                id=f"live-{uuid.uuid4().hex[:8]}",
                name=raw.get("name") or "Поставщик без названия",
                inn=raw.get("inn"),
                category=raw.get("category")
                or (default_category if default_category != "Все категории" else "Мультикатегорийные продукты (HoReCa)"),
                subcategories=raw.get("subcategories") or [],
                kitchen_formats=raw.get("kitchen_formats") or [],
                city=raw.get("city") or "Уточнить",
                regions_served=raw.get("regions_served") or [],
                supplier_type=raw.get("supplier_type") or "Оптовый поставщик",
                summary=raw.get("summary") or "",
                contacts=ContactInfo(
                    phone=contacts_data.get("phone"),
                    email=contacts_data.get("email"),
                    messenger=contacts_data.get("messenger"),
                    website=contacts_data.get("website"),
                    source_url=contacts_data.get("source_url") or contacts_data.get("website"),
                    source_name=contacts_data.get("source_name") or "Live AI-поиск",
                ),
                moq_text=raw.get("moq_text"),
                moq_rub_estimate=raw.get("moq_rub_estimate"),
                price_range=raw.get("price_range"),
                certificates=raw.get("certificates") or [],
                delivery_terms=raw.get("delivery_terms"),
                has_cold_chain=raw.get("has_cold_chain"),
                payment_terms=raw.get("payment_terms"),
                pros=raw.get("pros") or [],
                risks=raw.get("risks") or [],
                data_origin="live_ai",
            )
            suppliers.append(profile)
        except Exception:
            continue
    return suppliers


def run_live_supplier_search(
    product_query: str,
    category: str,
    region: str,
    extra_requirements: str = "",
    llm_provider: str = "gemini",
    api_key: Optional[str] = None,
    exa_api_key: Optional[str] = None,
    tavily_api_key: Optional[str] = None,
    max_sources: int = 7,
) -> Tuple[List[SupplierProfile], List[str]]:
    '''
    Мультипровайдерный Live AI-пайплайн с поддержкой бесплатных тарифов без карты:
    - LLM: gemini (Google Search Grounding), groq, openrouter, openai
    - Search: Exa AI ($10/мес бесплатно), Tavily (1 000/мес), ddgs fallback
    '''
    logs: List[str] = []
    user_request = (
        f"Категория: {category}. Товар: {product_query or category}. "
        f"Регион: {region}. Доп. требования: {extra_requirements or 'нет'}."
    )

    exa_key = (exa_api_key or os.getenv("EXA_API_KEY") or "").strip()
    tavily_key = (tavily_api_key or os.getenv("TAVILY_API_KEY") or "").strip()

    env_map = {
        "gemini": "GEMINI_API_KEY",
        "groq": "GROQ_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "openai": "OPENAI_API_KEY",
    }
    resolved_key = (api_key or os.getenv(env_map.get(llm_provider, "GEMINI_API_KEY")) or "").strip()
    if not resolved_key:
        raise ValueError(f"Укажите API-ключ для провайдера {llm_provider.upper()}.")

    if llm_provider == "gemini" and not exa_key and not tavily_key:
        model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        logs.append(f"Запущен нативный Google Search Grounding через Gemini ({model_name})...")
        parsed = _search_and_extract_gemini_grounded(user_request, api_key=resolved_key, model=model_name)
        suppliers = _normalize_profiles(parsed, category)
        logs.append(f"Структурировано поставщиков: {len(suppliers)}.")
        return suppliers, logs

    queries = _build_search_queries(product_query, category, region)
    logs.append(f"Запросы: {' | '.join(queries)}")

    if exa_key:
        logs.append("Поиск источников через Exa AI (сразу с текстом страниц)...")
        raw_sources = _search_exa(queries, exa_key=exa_key, max_results=max_sources)
    elif tavily_key:
        logs.append("Поиск источников через Tavily Search API...")
        raw_sources = _search_tavily(queries, tavily_key=tavily_key, max_results=max_sources)
    else:
        logs.append("Поиск источников через ddgs fallback (для стабильности на облаке лучше Exa/Tavily или Gemini)...")
        raw_sources = _search_ddgs(queries, max_results=max_sources)

    if not raw_sources:
        logs.append("Поисковая выдача пуста.")
        return [], logs

    enriched_chunks = []
    for idx, src in enumerate(raw_sources, start=1):
        snippet = src["content"]
        if not src.get("has_full_text"):
            parsed_prof, _ = fetch_and_parse_supplier_url(src["url"], category_hint=category, region_hint=region, timeout=5)
            extra = parsed_prof.summary if parsed_prof else ""
            blob_for_hints = f"{snippet} {extra} {parsed_prof.contacts.phone if parsed_prof else ''} {parsed_prof.contacts.email if parsed_prof else ''} {parsed_prof.inn if parsed_prof else ''}"
        else:
            extra = ""
            blob_for_hints = snippet

        hints = extract_deterministic_hints(blob_for_hints)
        enriched_chunks.append(
            f"--- ИСТОЧНИК #{idx} ---\n"
            f"Заголовок: {src['title']}\n"
            f"URL: {src['url']}\n"
            f"Regex-подсказки: телефоны={hints['phones']}, email={hints['emails']}, ИНН={hints['inns']}\n"
            f"Контент: {(snippet + ' ' + extra)[:2600]}\n"
        )
    context_blob = "\n".join(enriched_chunks)

    if llm_provider == "gemini":
        model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        logs.append(f"Извлечение через Gemini ({model_name})...")
        parsed = _extract_with_gemini(context_blob, user_request, api_key=resolved_key, model=model_name)
    elif llm_provider == "groq":
        model_name = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        logs.append(f"Извлечение через Groq ({model_name})...")
        parsed = _extract_openai_compatible(
            context_blob, user_request, api_key=resolved_key, model=model_name, base_url="https://api.groq.com/openai/v1"
        )
    elif llm_provider == "openrouter":
        model_name = os.getenv("OPENROUTER_MODEL", "openrouter/free")
        logs.append(f"Извлечение через OpenRouter ({model_name})...")
        parsed = _extract_openai_compatible(
            context_blob, user_request, api_key=resolved_key, model=model_name, base_url="https://openrouter.ai/api/v1"
        )
    else:
        model_name = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        logs.append(f"Извлечение через OpenAI ({model_name})...")
        parsed = _extract_openai_compatible(context_blob, user_request, api_key=resolved_key, model=model_name)

    suppliers = _normalize_profiles(parsed, category)
    logs.append(f"Структурировано поставщиков: {len(suppliers)}.")
    return suppliers, logs
