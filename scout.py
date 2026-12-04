"""Serve the supplier workspace and its browser requests."""
from __future__ import annotations

import asyncio
import base64
import binascii
from datetime import date
import importlib.util
import json
import logging
import os
from pathlib import Path
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field, HttpUrl, ValidationError

from src.exporter import export_csv_bytes, export_excel_bytes, export_handoff_bytes
from src.models import ScoredSupplier, SupplierProfile
from src.osm_search import CITY_COORDS, search_osm_food_wholesalers
from src.price_comparator import (
    compare_quotes, get_order_terms_example, get_packaging_example, get_sample_quotes_df, read_buyer_basket,
    read_uploaded_quote, scope_quotes,
)
from src.public_catalog import catalog_path, read_public_catalog
from src.rfq import draft_missing_quote, missing_quote_questions
from src.scoring import catalog_items_for_query, filter_suppliers, rank_suppliers, supplier_covers_region
from src.search_agent import search_web_leads
from src.seed_suppliers import CATEGORIES, REGIONS, get_verified_suppliers
from src.url_parser import parse_supplier_from_html_or_text


WEB = Path(__file__).with_name("web")
STATIC = {
    "/": ("index.html", b"text/html; charset=utf-8"),
    "/workspace.css": ("workspace.css", b"text/css; charset=utf-8"),
    "/workspace.js": ("workspace.js", b"text/javascript; charset=utf-8"),
    "/suppliers.js": ("suppliers.js", b"text/javascript; charset=utf-8"),
    "/quotes.js": ("quotes.js", b"text/javascript; charset=utf-8"),
    "/mark.svg": ("mark.svg", b"image/svg+xml"),
    "/fonts/plex.css": ("fonts/plex.css", b"text/css; charset=utf-8"),
}
STATIC.update({f"/fonts/{font.name}": (f"fonts/{font.name}", b"font/woff2")
               for font in (WEB / "fonts").glob("*.woff2")})
HAS_XLSX = importlib.util.find_spec("openpyxl") is not None
MAX_BODY = 12 * 1024 * 1024
JSON_TYPE = b"application/json; charset=utf-8"
STATUSES = ("Новый", "Отправлен запрос КП", "Ждём прайс", "Прайс получен", "В шорт-листе", "Не подходит")


class SupplierEdit(BaseModel):
    note: str = Field(default="", max_length=1500)
    status: str = "Новый"


class SearchRequest(BaseModel):
    query: str = Field(default="", max_length=200)
    by_article: bool = False
    category: str = "Все категории"
    region: str = "Вся РФ"
    max_moq: int = Field(default=20000, ge=0, le=500000)
    require_certs: bool = True
    require_cold_chain: bool = False
    only_with_certs: bool = False
    added: list[SupplierProfile] = Field(default_factory=list, max_length=50)
    edits: dict[str, SupplierEdit] = Field(default_factory=dict, max_length=100)


class RfqRequest(BaseModel):
    candidate: ScoredSupplier
    query: str = Field(default="", max_length=200)
    region: str = Field(default="Вся РФ", max_length=100)
    volume: str = Field(default="", max_length=300)
    buyer: str = Field(default="Команда закупок", max_length=100)
    channel: Literal["Email", "Telegram / WhatsApp"] = "Email"
    required_specs: str = Field(default="", max_length=700)
    preferred_specs: str = Field(default="", max_length=500)
    delivery_by: date | None = None
    brief_reference: str = Field(default="", max_length=40)


class SearchContext(BaseModel):
    query: str = Field(default="", max_length=200)
    region: str = Field(default="", max_length=100)


class ExportRequest(BaseModel):
    candidates: list[ScoredSupplier] = Field(min_length=1, max_length=70)
    format: Literal["csv", "xlsx", "handoff"] = "csv"
    contexts: dict[str, SearchContext] = Field(default_factory=dict, max_length=70)


class QuoteFile(BaseModel):
    name: str = Field(max_length=180)
    data: str = Field(max_length=MAX_BODY)


class QuoteRequest(BaseModel):
    sample: bool = False
    scenario: Literal["classic", "packaging", "order_terms"] = "classic"
    files: list[QuoteFile] = Field(default_factory=list, max_length=10)
    basket: str = Field(default="", max_length=10000)


class OsmRequest(BaseModel):
    city: str
    query: str = Field(default="", max_length=120)
    category: str = "Все категории"


class SourceRequest(BaseModel):
    url: HttpUrl
    text: str = Field(min_length=20, max_length=40000)
    name: str = Field(default="", max_length=100)
    category: str = "Все категории"
    region: str = "Вся РФ"
    regional_delivery_url: HttpUrl | None = None
    regional_delivery_text: str = Field(default="", max_length=500)


def as_json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def search(request: SearchRequest) -> dict:
    pool = {supplier.id: supplier for supplier in [*request.added, *get_verified_suppliers()]}
    pool.update({profile["id"]: SupplierProfile.model_validate(profile) for profile in read_public_catalog(catalog_path())})
    for supplier_id, edit in request.edits.items():
        if supplier_id in pool:
            pool[supplier_id].user_notes = edit.note
            if edit.status in STATUSES:
                pool[supplier_id].status = edit.status
    filtered = filter_suppliers(
        list(pool.values()), request.category, request.region, request.query,
        request.require_cold_chain, request.only_with_certs, request.by_article,
    )
    ranked = rank_suppliers(
        filtered, request.query, request.category, request.region,
        request.max_moq or None, request.require_certs, request.require_cold_chain,
    )
    ranked.sort(key=lambda item: (
        item.product_match == "category",
        not supplier_covers_region(item.supplier, request.region),
    ))
    contactable = next((
        item.supplier.id for item in ranked
        if item.supplier.status != "Не подходит"
        and (not request.query.strip() or item.product_match != "category")
        and supplier_covers_region(item.supplier, request.region)
        and (item.product_match != "article" or item.supplier.delivery_terms)
        and item.tier != "Высокий риск (ЕГРЮЛ)"
        and (item.supplier.contacts.phone or item.supplier.contacts.email or item.supplier.contacts.website)
    ), None)
    return {
        "candidates": [
            {**item.model_dump(), "quote_questions": missing_quote_questions(item), "tax_terms": item.supplier.tax_terms,
             "matched_items": [product.model_dump() for product in catalog_items_for_query(item.supplier, request.query)],
             "delivery_conflicts": [source.model_dump() for source in item.supplier.conflicting_delivery_thresholds(
                 "" if request.region == "Вся РФ" else request.region)]}
            for item in ranked
        ],
        "first_contact": contactable,
    }


def quote(request: QuoteRequest) -> dict:
    basket = read_buyer_basket(request.basket) if request.basket.strip() and not request.sample else None
    basket_review = None
    if request.sample:
        if request.scenario == "packaging":
            frame, basket = get_packaging_example()
        elif request.scenario == "order_terms":
            frame, basket = get_order_terms_example()
        else:
            frame = get_sample_quotes_df()
    else:
        frames = []
        for upload in request.files:
            path = Path(upload.name)
            extension = path.suffix.casefold()
            if extension not in {".csv", ".xlsx"}:
                raise ValueError(f"Формат файла «{path.name}» должен быть CSV или XLSX.")
            if extension == ".xlsx" and not HAS_XLSX:
                raise ValueError("XLSX пока недоступен. Сохраните таблицу как CSV и загрузите снова.")
            try:
                content = base64.b64decode(upload.data, validate=True)
                frame = read_uploaded_quote(content, path.name, path.stem, buyer_basket=basket is not None)
                frames.append(frame.assign(**{"Файл КП": path.name}))
            except (binascii.Error, ValueError, OSError) as exc:
                raise ValueError(
                    f"Не удалось прочитать «{path.name}». Проверьте формат, колонки «Товар» и «Цена» "
                    "и числовые значения, затем загрузите файл снова."
                ) from exc
        if not frames:
            raise ValueError("Добавьте прайсы или откройте пример.")
        frame = pd.concat(frames, ignore_index=True)
    if basket is not None:
        if frame["Поставщик"].nunique() < 2:
            raise ValueError("Для сравнения нужны предложения минимум двух поставщиков.")
        frame, basket_review = scope_quotes(frame, basket)
    items, totals, summary = compare_quotes(frame, basket)
    offers = frame[["Товар", "Поставщик", "Цена"]].rename(
        columns={"Товар": "sku", "Поставщик": "supplier", "Цена": "price"},
    )
    return {
        "items": json.loads(items.to_json(orient="records")),
        "totals": json.loads(totals.to_json(orient="records")),
        "summary": summary,
        "offers": json.loads(offers.to_json(orient="records")),
        "basket_review": basket_review,
    }


def rfq(request: RfqRequest) -> dict:
    return {"message": draft_missing_quote(
        request.candidate, request.query, request.region,
        request.volume or "объём уточняется",
        request.channel, request.buyer or "Команда закупок",
        required_specs=request.required_specs, preferred_specs=request.preferred_specs,
        delivery_by=request.delivery_by.strftime("%d.%m.%Y") if request.delivery_by else "",
        brief_reference=request.brief_reference,
    )}


def export(request: ExportRequest) -> tuple[bytes, bytes, bytes]:
    if request.format == "csv":
        return export_csv_bytes(request.candidates), b"text/csv; charset=utf-8", b"suppliers.csv"
    if not HAS_XLSX:
        raise ValueError("Для экспорта XLSX требуется OpenPyXL.")
    xlsx_type = b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if request.format == "handoff":
        contexts = {key: (value.query, value.region) for key, value in request.contexts.items()}
        return export_handoff_bytes(request.candidates, contexts), xlsx_type, b"supplier-handoff.xlsx"
    return export_excel_bytes(request.candidates), xlsx_type, b"suppliers.xlsx"


def discover(request: SearchContext) -> dict:
    api_key = os.environ.get("SCOUT_TAVILY_API_KEY", "").strip()
    if not api_key:
        raise ValueError("Веб-поиск не подключён. Можно добавить ссылку и текст страницы поставщика.")
    if not request.query.strip():
        raise ValueError("Укажите товар для веб-поиска.")
    return {"leads": search_web_leads(request.query.strip(), request.region, api_key)}


def osm(request: OsmRequest) -> dict:
    if request.city not in CITY_COORDS:
        raise ValueError("Выберите город из списка OpenStreetMap.")
    profiles, logs = search_osm_food_wholesalers(request.city, request.category, request.query)
    if profiles:
        status = f"Подходящих точек на карте: {len(profiles)}."
    elif logs and logs[-1].startswith("Получено объектов"):
        status = "Подходящих точек пока нет. Уберите товарный фильтр или выберите другой город."
    else:
        status = "OpenStreetMap не ответил. Вы можете добавить поставщика ссылкой и текстом страницы."
    return {"suppliers": [profile.model_dump() for profile in profiles], "status": status}


def source(request: SourceRequest) -> dict:
    delivery_excerpt = request.regional_delivery_text.strip()
    if request.regional_delivery_url and not delivery_excerpt:
        raise ValueError("Добавьте фрагмент страницы с условиями доставки или самовывоза.")
    if delivery_excerpt and (request.region not in REGIONS[1:] or len(delivery_excerpt) < 15):
        raise ValueError("Выберите город и вставьте фрагмент об условиях доставки или самовывоза (от 15 символов).")
    profile = parse_supplier_from_html_or_text(
        str(request.url), request.text.strip(), title=request.name,
        category_hint=request.category, region_hint="Вся РФ" if delivery_excerpt else request.region,
    )
    if delivery_excerpt:
        label = f"Доставка: {request.region}"
        profile.regions_served = [request.region]
        profile.sources[label] = str(request.regional_delivery_url or request.url)
        profile.source_evidence[label] = delivery_excerpt
    return {"supplier": profile.model_dump()}


POST_ROUTES = {
    "/api/search": (SearchRequest, search),
    "/api/quotes": (QuoteRequest, quote),
    "/api/rfq": (RfqRequest, rfq),
    "/api/export": (ExportRequest, export),
    "/api/discover": (SearchContext, discover),
    "/api/osm": (OsmRequest, osm),
    "/api/source": (SourceRequest, source),
}


async def respond(send, status, data, content_type=JSON_TYPE, filename=None):
    headers = [(b"content-type", content_type), (b"content-length", str(len(data)).encode("ascii"))]
    if filename:
        headers.append((b"content-disposition", b"attachment; filename=" + filename))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": data})


async def application(scope, receive, send):
    if scope["type"] != "http":
        raise RuntimeError("The supplier workspace uses HTTP only")
    path, method = scope["path"], scope["method"]
    if method == "GET" and path in STATIC:
        name, content_type = STATIC[path]
        await respond(send, 200, (WEB / name).read_bytes(), content_type)
        return
    if method == "GET" and path == "/api/config":
        await respond(send, 200, as_json({
            "categories": CATEGORIES, "regions": REGIONS, "cities": list(CITY_COORDS),
            "statuses": STATUSES, "xlsx": HAS_XLSX,
            "web_search": bool(os.environ.get("SCOUT_TAVILY_API_KEY", "").strip()),
        }))
        return
    if method != "POST" or path not in POST_ROUTES:
        await respond(send, 404, as_json({"error": "Страница не найдена."}))
        return

    body = bytearray()
    more = True
    while more:
        event = await receive()
        if event["type"] == "http.disconnect":
            return
        body.extend(event.get("body", b""))
        if len(body) > MAX_BODY:
            await respond(send, 413, as_json({"error": "Файлы слишком большие. Уменьшите объём загрузки."}))
            return
        more = event.get("more_body", False)

    model, handler = POST_ROUTES[path]
    try:
        request = model.model_validate_json(body)
        result = await asyncio.to_thread(handler, request)
    except ValidationError:
        await respond(send, 400, as_json({"error": "Проверьте поля и размер введённых данных."}))
    except ValueError as exc:
        await respond(send, 400, as_json({"error": str(exc)}))
    except Exception:
        logging.exception("Workspace request failed: %s", path)
        await respond(send, 500, as_json({"error": "Операция не завершилась. Попробуйте ещё раз."}))
    else:
        if isinstance(result, tuple):
            await respond(send, 200, *result)
        else:
            await respond(send, 200, as_json(result))


if __name__ == "__main__":
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8768)
    args = parser.parse_args()
    uvicorn.run(application, host="127.0.0.1", port=args.port, lifespan="off")
