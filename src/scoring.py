from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple
from src.models import CatalogItem, ScoredSupplier, ScoringWeights, SupplierProfile


def _normalize_text(value: str) -> str:
    return (value or "").strip().lower().replace("ё", "е")


def is_packaging_category(category: str) -> bool:
    c = _normalize_text(category)
    return "упаковк" in c or "тара" in c or "посуд" in c


def matching_catalog_items(supplier: SupplierProfile, query: str, *, in_text: bool = False) -> List[CatalogItem]:
    def key(value: str) -> str:
        return re.sub(r"[\s\-‐‑–—]+", "", value.casefold()).translate(str.maketrans("ck", "ск"))

    requested = key(query)
    identifiers = {requested} if requested else set()
    if in_text:
        words = re.findall(r"\w+(?:[-‐‑–—/]\w+)*", query.casefold())
        for index, word in enumerate(words):
            identifier = key(word)
            if index and words[index - 1] in {"не", "без", "кроме"}:
                continue
            if len(identifier) >= (5 if identifier.isdecimal() else 4) and any(char.isdecimal() for char in identifier):
                identifiers.add(identifier)
    return [item for item in supplier.catalog_items if identifiers.intersection(
        key(code) for code in (item.model, item.manufacturer_code, item.seller_code) if code
    )]


def catalog_mentions_query(text: str, query: str) -> bool:
    query = re.sub(r"(?<=\d)(?=мм\b)", " ", _normalize_text(query))
    text = _normalize_text(text)
    if not _matches_packaging_size(query, text):
        return False
    query = re.sub(r"(?<=\d)\s*[xх×*]\s*(?=\d)", " ", query)
    words = ["коробк" if word in {"коробка", "коробки", "коробку", "коробок"} else word
             for word in re.findall(r"\w+", query)
             if len(word) >= 3 and word not in {"для", "оптом", "упаковка"}]
    return bool(words) and all(word in text for word in words)


def catalog_items_for_query(supplier: SupplierProfile, query: str) -> List[CatalogItem]:
    return matching_catalog_items(supplier, query, in_text=True) or [
        item for item in supplier.catalog_items if catalog_mentions_query(item.name, query)
    ]


def _matches_packaging_size(query: str, assortment: str) -> bool:
    sizes = r"\b\d{2,4}(?:\s*[xх×*]\s*\d{2,4}){1,2}(?=\b|мм\b)"
    requested = [re.findall(r"\d+", size) for size in re.findall(sizes, query)]
    published = [re.findall(r"\d+", size) for size in re.findall(sizes, assortment)]
    if requested:
        return all(any(size[:len(dimensions)] == dimensions for size in published) for dimensions in requested)
    sides = re.findall(r"\b(\d{2,4})\s*мм\b", query)
    return all(any(side in size[:2] for size in published) for side in sides)


def supplier_covers_region(supplier: SupplierProfile, region: str) -> bool:
    region = _normalize_text(region)
    coverage = _normalize_text(" ".join([supplier.city, *supplier.regions_served]))
    return region in ("вся рф", "любой регион", "") or region in coverage or "вся рф" in coverage


def _conformity_mentions(supplier: SupplierProfile) -> List[str]:
    return [
        statement for statement in supplier.certificates
        if re.search(r"декларац|сертификац|сертификат|\biso\b|\bтр\s*тс\b", statement, re.I)
        and not re.search(r"уточнит|не указан|не найден|не подтверж|отсутств", statement, re.I)
    ]


def filter_suppliers(
    suppliers: List[SupplierProfile],
    category: str,
    region: str,
    query: str,
    require_cold_chain: bool,
    only_with_certs: bool,
    by_article: bool = False,
) -> List[SupplierProfile]:
    result = []
    normalized_query = re.sub(r"(?<=\d)(?=мм\b)", " ", _normalize_text(query))
    pizza_boxes = re.search(r"\bкороб(?:ка|ки|ку|ок)\s+для\s+пицц", normalized_query)
    tokens = [
        token for token in re.findall(r"\w+", re.sub(r"(?<=\d)\s*[xх×]\s*(?=\d)", " ", normalized_query))
        if len(token) >= 3 and token not in {"для", "или", "оптом"}
    ]
    region = _normalize_text(region)

    for supplier in suppliers:
        exact = matching_catalog_items(supplier, query, in_text=not by_article)
        if by_article and not exact:
            continue
        added = supplier.data_origin in ("url_parser", "osm_map", "live_ai")
        packaging = is_packaging_category(supplier.category)
        if pizza_boxes and not packaging:
            continue
        if only_with_certs and not (_conformity_mentions(supplier) or any(item.declaration_numbers for item in (exact or supplier.catalog_items))):
            continue
        if packaging:
            pasted_excerpt = supplier.summary if supplier.data_origin == "url_parser" else ""
            assortment = _normalize_text(" ".join([
                *supplier.subcategories, supplier.source_evidence.get("Товар в каталоге", ""), pasted_excerpt,
                *(item.name for item in supplier.catalog_items),
            ]))
            if not _matches_packaging_size(normalized_query, assortment):
                continue
        if not added:
            multiple_categories = "мультикатегорийн" in supplier.category.lower()
            if category != "Все категории" and supplier.category != category and not (
                multiple_categories and not is_packaging_category(category)
            ):
                continue
            if require_cold_chain and not is_packaging_category(supplier.category) and not supplier.has_cold_chain:
                continue
            if not supplier_covers_region(supplier, region) and not (exact and supplier.supplier_type == "Производитель"):
                continue
            description = _normalize_text(" ".join([
                supplier.name, supplier.category, *supplier.subcategories, supplier.summary, supplier.delivery_terms or "",
            ]))
            if tokens and not exact:
                if supplier.data_origin == "public_catalog":
                    names = _normalize_text(" ".join(supplier.subcategories))
                    catalog_tokens = ["коробк" if token in {"коробка", "коробки", "коробку", "коробок"} else token
                                      for token in tokens]
                    if not all(token in names for token in catalog_tokens):
                        continue
                elif not any(token in description for token in tokens) and not any(
                    catalog_mentions_query(item.name, query) for item in supplier.catalog_items
                ):
                    continue
        result.append(supplier)
    return result


def needs_mercury_or_cold_chain(category: str, subcategories: List[str]) -> bool:
    blob = _normalize_text(category + " " + " ".join(subcategories))
    keywords = ("мяс", "сыр", "молоч", "рыб", "лосос", "кревет", "моцарелл", "полуфабрикат", "суши", "horeca")
    return (not is_packaging_category(category)) and any(k in blob for k in keywords)


def get_expected_compliance(supplier: SupplierProfile) -> List[str]:
    if is_packaging_category(supplier.category):
        return ["Декларация ЕАЭС ТР ТС 005/2011 (упаковка)"]
    if needs_mercury_or_cold_chain(supplier.category, supplier.subcategories):
        return ["Декларация на товар по применимости (ТР ТС 021/2011)", "эВСД по применимости"]
    return ["Декларация на товар по применимости (ТР ТС 021/2011)"]


def _compute_relevance_score(
    supplier: SupplierProfile,
    query: str,
    category: str,
    target_region: str,
) -> float:
    score = 50.0
    q = _normalize_text(query)
    cat = _normalize_text(category)
    reg = _normalize_text(target_region)

    searchable = _normalize_text(
        " ".join(
            [
                supplier.name,
                supplier.category,
                " ".join(supplier.subcategories),
                " ".join(supplier.kitchen_formats),
                supplier.summary,
                supplier.supplier_type,
            ]
        )
    )

    if cat and cat != "все категории":
        if cat in _normalize_text(supplier.category):
            score += 20.0
        elif "мультикатегорийн" in _normalize_text(supplier.category) and not is_packaging_category(category):
            score += 12.0

    if q:
        tokens = [t for t in q.replace(",", " ").split() if len(t) >= 3]
        if tokens:
            hits = sum(1 for t in tokens if t in searchable)
            score += min(20.0, (hits / len(tokens)) * 20.0)
    else:
        score += 15.0

    regions_joined = _normalize_text(" ".join([supplier.city] + supplier.regions_served))
    if not reg or reg in ("вся рф", "любой регион"):
        score += 10.0
    elif reg in _normalize_text(supplier.city):
        score += 15.0
    elif reg in regions_joined or "вся рф" in regions_joined:
        score += 10.0
    else:
        score -= 18.0

    return max(0.0, min(100.0, score))


def _compute_commercial_score(
    supplier: SupplierProfile,
    max_moq_rub: Optional[int] = None,
) -> Optional[float]:
    '''ProcureIQ pattern: если нет открытых коммерческих данных, возвращаем None (не штрафуем в знаменателе).'''
    published_price = supplier.price_range or any(item.kopecks_per_piece is not None for item in supplier.catalog_items)
    has_any = bool(supplier.moq_text or published_price or supplier.payment_terms)
    if not has_any:
        return None

    score = 60.0
    if published_price:
        score += 15.0
    if supplier.moq_text:
        score += 10.0

    if max_moq_rub and supplier.moq_rub_estimate is not None:
        if supplier.moq_rub_estimate <= max_moq_rub:
            score += 15.0
        elif supplier.moq_rub_estimate <= max_moq_rub * 1.5:
            score += 0.0
        else:
            score -= 20.0
    elif supplier.moq_rub_estimate is not None:
        if supplier.moq_rub_estimate <= 15000:
            score += 15.0
        elif supplier.moq_rub_estimate <= 35000:
            score += 8.0

    if supplier.payment_terms and any(
        kw in _normalize_text(supplier.payment_terms)
        for kw in ("отсроч", "ндс", "безнал", "эдо", "договор")
    ):
        score += 10.0

    return max(0.0, min(100.0, score))


def _compute_compliance_score(
    supplier: SupplierProfile,
    require_certs: bool = False,
) -> Optional[float]:
    mentions = _conformity_mentions(supplier)
    has_numbers = any(item.declaration_numbers for item in supplier.catalog_items)
    if not mentions and not has_numbers:
        return 25.0 if require_certs else None

    certs_joined = _normalize_text(" ".join(mentions))
    is_pack = is_packaging_category(supplier.category)
    score = 60.0

    if is_pack:
        if "005/2011" in certs_joined or "еаэс" in certs_joined:
            score += 25.0
        if "iso" in certs_joined:
            score += 15.0
    else:
        if "021/2011" in certs_joined or "еаэс" in certs_joined:
            score += 15.0
        if "хассп" in certs_joined or "haccp" in certs_joined or "iso 22000" in certs_joined:
            score += 10.0

    if supplier.dadata and supplier.dadata.status == "ACTIVE":
        score += 5.0
    elif supplier.dadata and supplier.dadata.status in ("LIQUIDATED", "BANKRUPT"):
        score = 5.0

    return max(0.0, min(100.0, score))


def _compute_logistics_score(
    supplier: SupplierProfile,
    target_region: str,
    require_cold_chain: bool = False,
) -> Optional[float]:
    is_pack = is_packaging_category(supplier.category)
    has_any = bool(supplier.delivery_terms or supplier.has_cold_chain is not None)
    if not has_any and not (require_cold_chain and not is_pack):
        return None

    score = 60.0
    reg = _normalize_text(target_region)

    if supplier.delivery_terms:
        score += 15.0
        dlv = _normalize_text(supplier.delivery_terms)
        if "бесплатн" in dlv and not supplier.conflicting_delivery_thresholds():
            score += 10.0
        if any(k in dlv for k in ("ежедневн", "24 ч", "следующий день", "1-2 дн", "региональных филиалов")):
            score += 10.0

    if not is_pack:
        if require_cold_chain:
            score += 15.0 if supplier.has_cold_chain else -35.0
        elif supplier.has_cold_chain:
            score += 10.0

    if reg and reg not in ("вся рф", "любой регион"):
        if reg in _normalize_text(supplier.city):
            score += 10.0
        elif reg in _normalize_text(" ".join(supplier.regions_served)):
            score += 5.0

    return max(0.0, min(100.0, score))


def _compute_contacts_score(supplier: SupplierProfile) -> float:
    score = 30.0
    if supplier.contacts.website:
        score += 20.0
    if supplier.contacts.phone:
        score += 20.0
    if supplier.contacts.email or supplier.contacts.messenger:
        score += 15.0
    if supplier.inn:
        score += 15.0
    return max(0.0, min(100.0, score))


def _compute_data_coverage(supplier: SupplierProfile) -> Tuple[int, List[str], int]:
    checks = [
        (bool(supplier.contacts.phone or supplier.contacts.email), "прямой телефон или email"),
        (bool(supplier.contacts.website), "официальный сайт"),
        (bool(supplier.moq_text), "минимальный объём заказа (MOQ)"),
        (bool(supplier.price_range) or any(item.kopecks_per_piece is not None for item in supplier.catalog_items), "актуальный оптовый прайс-лист"),
        (
            bool(_conformity_mentions(supplier)) or any(item.declaration_numbers for item in supplier.catalog_items),
            "сведения о декларациях или сертификатах",
        ),
        (bool(supplier.delivery_terms) and not supplier.conflicting_delivery_thresholds(), "условия и график доставки"),
    ]
    present = sum(1 for ok, _ in checks if ok)
    missing = [label for ok, label in checks if not ok]
    pct = round((present / len(checks)) * 100)
    return int(pct), missing, len(checks)


def score_supplier(
    supplier: SupplierProfile,
    query: str = "",
    category: str = "Все категории",
    target_region: str = "Вся РФ",
    max_moq_rub: Optional[int] = None,
    require_certs: bool = False,
    require_cold_chain: bool = False,
    weights: Optional[ScoringWeights] = None,
) -> ScoredSupplier:
    w = weights or ScoringWeights()

    raw_scores: Dict[str, Tuple[Optional[float], float]] = {
        "Релевантность": (_compute_relevance_score(supplier, query, category, target_region), w.relevance),
        "Цена и MOQ": (_compute_commercial_score(supplier, max_moq_rub=max_moq_rub), w.commercial),
        "Документы": (_compute_compliance_score(supplier, require_certs=require_certs), w.compliance),
        "Логистика": (
            _compute_logistics_score(supplier, target_region=target_region, require_cold_chain=require_cold_chain),
            w.logistics,
        ),
        "Контакты и реквизиты": (_compute_contacts_score(supplier), w.contacts),
    }

    weighted_sum = 0.0
    active_weight_sum = 0.0
    breakdown: Dict[str, Optional[int]] = {}
    evaluated_count = 0

    for label, (val, weight) in raw_scores.items():
        if val is not None:
            breakdown[label] = int(round(val))
            weighted_sum += val * weight
            active_weight_sum += weight
            evaluated_count += 1
        else:
            breakdown[label] = None

    total = round(weighted_sum / active_weight_sum) if active_weight_sum > 0 else 50
    coverage_pct, missing, coverage_total = _compute_data_coverage(supplier)

    if supplier.dadata and supplier.dadata.status in ("LIQUIDATED", "BANKRUPT"):
        tier = "Высокий риск (ЕГРЮЛ)"
        tier_color = "orange"
    elif total >= 76 and coverage_pct >= 50:
        tier = "Связаться первым"
        tier_color = "green"
    elif total >= 60 and coverage_pct >= 33:
        tier = "Запасной вариант"
        tier_color = "amber"
    else:
        tier = "Требует уточнений"
        tier_color = "orange"

    reasons = []
    if (breakdown["Релевантность"] or 0) >= 78:
        reasons.append("сильное совпадение по категории и региону")
    if supplier.inn:
        dadata_note = f" ({supplier.dadata.status})" if supplier.dadata else ""
        reasons.append(f"ИНН {supplier.inn}{dadata_note}")
    document_mentions = _conformity_mentions(supplier)
    if document_mentions:
        reasons.append(f"заявленные документы: {', '.join(document_mentions[:2])}")
    if supplier.moq_text:
        reasons.append(f"MOQ: {supplier.moq_text}")
    if supplier.has_cold_chain and not is_packaging_category(supplier.category):
        reasons.append("есть холодовая цепь")
    if missing:
        reasons.append(f"уточнить в RFQ: {', '.join(missing[:2])}")

    decision_reason = (
        "; ".join(reasons).capitalize() + "."
        if reasons
        else "Базовый профиль собран, рекомендуется запросить КП."
    )

    if supplier.data_origin == "url_parser" and supplier.contacts.source_url and catalog_mentions_query(supplier.summary, query):
        supplier = supplier.model_copy(update={
            "source_evidence": {**supplier.source_evidence, "Товар в каталоге": supplier.summary},
            "sources": {**supplier.sources, "Товар в каталоге": supplier.contacts.source_url},
        })
    product_evidence = [supplier.source_evidence.get("Товар в каталоге", ""), *(part.name for part in supplier.catalog_items)]
    if supplier.data_origin == "public_catalog":
        product_evidence.extend(supplier.subcategories)
    return ScoredSupplier(
        supplier=supplier,
        total_score=int(total),
        data_coverage_pct=coverage_pct,
        data_coverage_total=coverage_total,
        evaluated_criteria_count=evaluated_count,
        total_criteria_count=len(raw_scores),
        tier=tier,
        tier_color=tier_color,
        breakdown=breakdown,
        contact_weights={label: round(100 * weight / active_weight_sum, 1)
                         for label, (value, weight) in raw_scores.items() if value is not None and active_weight_sum},
        product_match="article" if matching_catalog_items(supplier, query, in_text=True) else (
            "catalog" if any(catalog_mentions_query(text, query) for text in product_evidence) else "category"
        ),
        missing_fields=missing,
        expected_compliance=get_expected_compliance(supplier),
        decision_reason=decision_reason,
    )


def rank_suppliers(
    suppliers: List[SupplierProfile],
    query: str = "",
    category: str = "Все категории",
    target_region: str = "Вся РФ",
    max_moq_rub: Optional[int] = None,
    require_certs: bool = False,
    require_cold_chain: bool = False,
    weights: Optional[ScoringWeights] = None,
) -> List[ScoredSupplier]:
    scored = [
        score_supplier(
            s,
            query=query,
            category=category,
            target_region=target_region,
            max_moq_rub=max_moq_rub,
            require_certs=require_certs,
            require_cold_chain=require_cold_chain,
            weights=weights,
        )
        for s in suppliers
    ]
    return sorted(scored, key=lambda x: (x.total_score, x.data_coverage_pct), reverse=True)


def build_executive_recommendation(ranked: List[ScoredSupplier]) -> str:
    if not ranked:
        return "По текущим фильтрам поставщики не найдены. Попробуйте расширить регион, разобрать сайт по URL или найти базы на карте OSM."

    top = [
        item for item in ranked
        if item.supplier.status != "Не подходит"
        and item.tier != "Высокий риск (ЕГРЮЛ)"
        and (item.supplier.contacts.phone or item.supplier.contacts.email or item.supplier.contacts.website)
    ][:2]
    if not top:
        return "В выдаче пока нет кандидата для первого контакта. Проверьте карточки и добавьте другие источники."
    lines = []
    primary = top[0]
    lines.append(
        f"**Приоритет №1 — {primary.supplier.name} · {primary.total_score}/100 · покрытие {primary.data_coverage_pct}%.** "
        f"{primary.decision_reason}"
    )
    if len(top) > 1:
        backup = top[1]
        lines.append(
            f"**Альтернатива — {backup.supplier.name} · {backup.total_score}/100 · покрытие {backup.data_coverage_pct}%.** "
            f"{backup.decision_reason}"
        )

    all_missing = []
    for item in top:
        for m in item.missing_fields:
            if m not in all_missing:
                all_missing.append(m)

    if all_missing:
        lines.append(
            f"**Что уточнить при первом контакте:** {', '.join(all_missing[:3])}. Черновик письма во вкладке «Запрос КП»."
        )
    else:
        lines.append(
            "**Следующий шаг:** отправьте запрос на тестовую отгрузку и актуальный прайс-лист топ-2 кандидатам."
        )

    return "\n\n".join(lines)
