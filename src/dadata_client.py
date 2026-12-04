from __future__ import annotations

import datetime
import os
from typing import Optional, Tuple

from src.models import DaDataCheck


def parse_dadata_response(payload: dict, inn: str) -> Optional[DaDataCheck]:
    suggestions = payload.get("suggestions") or []
    if not suggestions:
        return None
    item = suggestions[0]
    data = item.get("data") or {}
    state = data.get("state") or {}
    address_obj = data.get("address") or {}

    reg_year = None
    reg_ts = state.get("registration_date")
    if isinstance(reg_ts, (int, float)) and reg_ts > 0:
        try:
            reg_year = datetime.datetime.fromtimestamp(reg_ts / 1000.0, tz=datetime.timezone.utc).year
        except Exception:
            reg_year = None

    return DaDataCheck(
        inn=data.get("inn") or inn,
        legal_name=item.get("value"),
        status=state.get("status"),
        ogrn=data.get("ogrn"),
        address=address_obj.get("value"),
        okved=data.get("okved"),
        reg_year=reg_year,
    )


def verify_inn_dadata(inn: str, api_key: Optional[str] = None) -> Tuple[Optional[DaDataCheck], str]:
    '''
    Бесплатная проверка контрагента РФ по ИНН через DaData (до 10 000 запросов/день бесплатно).
    Возвращает (DaDataCheck | None, сообщение статуса).
    '''
    import requests

    clean_inn = "".join(ch for ch in (inn or "") if ch.isdigit())
    if len(clean_inn) not in (10, 12):
        return None, "ИНН должен содержать 10 или 12 цифр."

    key = (api_key or os.getenv("DADATA_API_KEY") or "").strip()
    if not key:
        return None, "Не указан бесплатный DADATA_API_KEY (до 10 000 проверок/день на dadata.ru)."

    try:
        resp = requests.post(
            "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Token {key}",
            },
            json={"query": clean_inn},
            timeout=8,
        )
        if resp.status_code != 200:
            return None, f"DaData вернула HTTP {resp.status_code}."
        check = parse_dadata_response(resp.json(), clean_inn)
        if not check:
            return None, f"Компания с ИНН {clean_inn} не найдена в ЕГРЮЛ."
        return check, f"Проверено в ЕГРЮЛ: {check.legal_name} (статус: {check.status})."
    except Exception as exc:
        return None, f"Ошибка запроса к DaData: {exc}"
