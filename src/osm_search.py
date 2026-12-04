from __future__ import annotations

import uuid
from typing import Dict, List, Tuple

from src.models import ContactInfo, SupplierProfile

CITY_COORDS: Dict[str, Tuple[float, float, int]] = {
    "Москва и МО": (55.7558, 37.6173, 35000),
    "Санкт-Петербург и ЛО": (59.9343, 30.3351, 30000),
    "Екатеринбург": (56.8389, 60.6057, 25000),
    "Казань": (55.7961, 49.1064, 25000),
    "Краснодар": (45.0355, 38.9753, 25000),
    "Ростов-на-Дону": (47.2357, 39.7015, 25000),
    "Новосибирск": (55.0084, 82.9357, 25000),
    "Нижний Новгород": (56.2965, 43.9361, 25000),
}

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

FOOD_KEYWORDS = (
    "продукт", "опт", "база", "horeca", "хорека", "мяс", "рыб", "сыр", "молоч",
    "овощ", "фрукт", "бакале", "кофе", "чай", "упаков", "тара", "кондитер", "food",
    "гастро", "хлеб", "мука", "напитк", "суши", "пицц", "замороз",
)


def parse_overpass_elements(
    elements: List[Dict],
    city: str,
    category_hint: str = "Все категории",
    filter_text: str = "",
) -> List[SupplierProfile]:
    '''Преобразует сырой JSON-ответ Overpass API в список SupplierProfile.'''
    profiles: List[SupplierProfile] = []
    seen_names = set()
    f_low = (filter_text or "").strip().lower().replace("ё", "е")

    for el in elements:
        tags = el.get("tags") or {}
        name = (tags.get("name") or tags.get("brand") or "").strip()
        if not name:
            continue
        norm_key = name.lower()
        if norm_key in seen_names:
            continue

        wholesale_tag = (tags.get("wholesale") or "").lower()
        desc_blob = " ".join(
            [
                name,
                wholesale_tag,
                tags.get("description", ""),
                tags.get("shop", ""),
                tags.get("office", ""),
            ]
        ).lower().replace("ё", "е")

        is_food_related = (
            any(k in desc_blob for k in FOOD_KEYWORDS)
            or any(k in wholesale_tag for k in ("food", "dairy", "meat", "fish", "coffee", "beverages", "packaging", "produce"))
        )
        if not is_food_related:
            continue

        if f_low and f_low not in desc_blob:
            continue

        seen_names.add(norm_key)

        el_type = el.get("type", "node")
        el_id = el.get("id", "")
        osm_url = f"https://www.openstreetmap.org/{el_type}/{el_id}" if el_id else "https://www.openstreetmap.org/"

        phone = tags.get("phone") or tags.get("contact:phone")
        email = tags.get("email") or tags.get("contact:email")
        website = tags.get("website") or tags.get("contact:website")
        if website and not website.startswith(("http://", "https://")):
            website = "https://" + website

        addr_parts = [
            tags.get("addr:city"),
            tags.get("addr:street"),
            tags.get("addr:housenumber"),
        ]
        address = ", ".join(p for p in addr_parts if p)
        hours = tags.get("opening_hours")

        summary_bits = ["Оптовая точка / база из открытой карты OpenStreetMap."]
        if address:
            summary_bits.append(f"Адрес: {address}.")
        if hours:
            summary_bits.append(f"Режим работы: {hours}.")
        if tags.get("description"):
            summary_bits.append(tags["description"])

        cat = (
            category_hint
            if category_hint != "Все категории"
            else ("Упаковка для доставки еды" if "упаков" in desc_blob or "тара" in desc_blob else "Мультикатегорийные продукты (HoReCa)")
        )

        pros = ["Точка отмечена на карте OpenStreetMap"]
        if website:
            pros.append("Есть сайт — можно в 1 клик дообогатить карточку через Zero-Key парсер")
        risks = ["Подтвердить работу точки, способ отгрузки, ассортимент и оптовые условия"]

        profiles.append(
            SupplierProfile(
                id=f"osm-{el_id or uuid.uuid4().hex[:8]}",
                name=name,
                category=cat,
                city=city,
                supplier_type="Оптовая база",
                summary=" ".join(summary_bits),
                contacts=ContactInfo(
                    phone=phone,
                    email=email,
                    website=website,
                    source_url=osm_url,
                    source_name="OpenStreetMap (Overpass API, 0 ключей)",
                ),
                pros=pros,
                risks=risks,
                data_origin="osm_map",
            )
        )

    return profiles


def search_osm_food_wholesalers(
    city: str,
    category_hint: str = "Все категории",
    filter_text: str = "",
    limit: int = 20,
) -> Tuple[List[SupplierProfile], List[str]]:
    '''Живой Zero-Key поиск продовольственных оптовых баз по городу через OpenStreetMap Overpass API.'''
    import requests

    logs: List[str] = []
    if city not in CITY_COORDS:
        return [], [f"Для города «{city}» выберите конкретный мегаполис из списка (Москва, СПб, Екб, Казань и др.)."]

    lat, lon, radius = CITY_COORDS[city]
    query = (
        f"[out:json][timeout:8];\n"
        f"(\n"
        f'  nwr["shop"="wholesale"](around:{radius},{lat},{lon});\n'
        f'  nwr["wholesale"~"food|dairy|meat|fish|coffee|beverages|packaging|produce|groceries",i](around:{radius},{lat},{lon});\n'
        f");\n"
        f"out center tags {max(limit * 3, 60)};\n"
    )

    last_error = ""
    for endpoint in OVERPASS_ENDPOINTS:
        logs.append(f"Запрос к OpenStreetMap Overpass ({endpoint.split('/')[2]}) для «{city}» (радиус {radius // 1000} км)...")
        try:
            resp = requests.post(
                endpoint,
                data={"data": query},
                headers={"User-Agent": "FoodSupplierScout/3.0 (Goulash.tech Test Task)"},
                timeout=(3, 10),
            )
            if resp.status_code == 200:
                data = resp.json()
                elements = data.get("elements", [])
                profiles = parse_overpass_elements(
                    elements, city=city, category_hint=category_hint, filter_text=filter_text
                )[:limit]
                logs.append(f"Получено объектов OSM: {len(elements)} → отфильтровано food/HoReCa баз: {len(profiles)}.")
                return profiles, logs
            last_error = f"HTTP {resp.status_code}"
        except Exception as exc:
            last_error = str(exc)

    logs.append(f"Публичные серверы Overpass временно не ответили ({last_error}). Попробуйте повторить через 10 секунд.")
    return [], logs
