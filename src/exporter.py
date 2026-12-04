from __future__ import annotations

import io
from typing import List
import pandas as pd
from src.models import ScoredSupplier
from src.rfq import missing_quote_questions
from src.scoring import catalog_items_for_query, catalog_mentions_query


def scored_to_dataframe(ranked: List[ScoredSupplier]) -> pd.DataFrame:
    rows = []
    for item in ranked:
        s = item.supplier
        dadata_str = (
            f"{s.dadata.status} ({s.dadata.reg_year or 'н/д'})"
            if s.dadata
            else "Не проверялся"
        )
        rows.append(
            {
                "Приоритет": item.tier,
                "Оценка (0–100)": item.total_score,
                "Покрытие данных (%)": item.data_coverage_pct,
                "Покрытие данных": f"{item.data_coverage_total - len(item.missing_fields)}/{item.data_coverage_total}",
                "Поставщик": s.name,
                "ИНН": s.inn or "—",
                "ЕГРЮЛ (DaData)": dadata_str,
                "Тип": s.supplier_type,
                "Категория": s.category,
                "Город": s.city,
                "Регионы работы": ", ".join(s.regions_served),
                "Мин. заказ (MOQ)": s.moq_text or "Уточнить",
                "Примерная цена": s.price_range or "По запросу",
                "Документы / сертификаты": ", ".join(s.certificates) if s.certificates else "Уточнить",
                "Условия доставки": s.delivery_terms or "Уточнить",
                "Холодовая цепь": "Да" if s.has_cold_chain else ("Не требуется" if s.has_cold_chain is False else "Уточнить"),
                "Условия оплаты": s.payment_terms or "Уточнить",
                "НДС / УСН": s.tax_terms or "Нет данных",
                "Телефон": s.contacts.phone or "",
                "Email": s.contacts.email or "",
                "Мессенджер / ЛК": s.contacts.messenger or "",
                "Сайт": s.contacts.website or "",
                "Источник": s.contacts.source_url or s.contacts.source_name,
                "Источники условий": " | ".join(f"{label}: {url}" for label, url in s.sources.items()),
                "Происхождение": s.data_origin,
                "Статус": s.status,
                "Заметки": s.user_notes,
                "Обоснование оценки": item.decision_reason,
            }
        )
    return pd.DataFrame(rows)


def export_csv_bytes(ranked: List[ScoredSupplier]) -> bytes:
    df = scored_to_dataframe(ranked)
    return df.to_csv(index=False).encode("utf-8-sig")


def export_excel_bytes(ranked: List[ScoredSupplier]) -> bytes:
    return _excel_bytes({"Поставщики": scored_to_dataframe(ranked)})


def export_handoff_bytes(ranked: List[ScoredSupplier], contexts: dict[str, tuple[str, str]]) -> bytes:
    suppliers = []
    offers = []
    evidence = []
    review = []
    for candidate in ranked:
        s = candidate.supplier
        query, region = contexts.get(s.id, ("", ""))
        suppliers.append((s.id, s.name, s.inn, s.city, s.contacts.website, s.contacts.email, s.contacts.phone,
                          s.status, None, "Черновик для ручного переноса"))
        products = catalog_items_for_query(s, query) if query else s.catalog_items
        excerpt = s.source_evidence.get("Товар в каталоге", "")
        excerpt_matches = not query or catalog_mentions_query(excerpt, query)
        position = excerpt if excerpt_matches else None
        if not position and s.data_origin == "public_catalog":
            position = next((name for name in s.subcategories if catalog_mentions_query(name, query)), None)
        if products:
            for product in products:
                codes = " · ".join(filter(None, (product.manufacturer_code, product.seller_code)))
                offers.append((s.id, query, region, product.name, s.moq_text,
                               product.kopecks_per_piece / 100 if product.kopecks_per_piece is not None else None,
                               s.delivery_terms, None, codes or None, "шт." if product.pack_qty else None, None, None,
                               product.pack_qty, product.minimum_qty, product.manufacturer))
                evidence.append((s.id, product.name, product.url, None, s.verified_date, None, s.data_origin))
        else:
            price = (s.source_evidence.get("Цена позиции") or s.price_range) if position or not query else None
            offers.append((s.id, query, region, position or None, s.moq_text, price, s.delivery_terms,
                           None, None, None, None, None, None, None, None))
        sources = dict(s.sources)
        if s.contacts.source_url:
            sources.setdefault("Контакты", s.contacts.source_url)
        for field, url in sources.items():
            if field in {"Товар в каталоге", "Цена позиции"} and not (excerpt_matches or position):
                continue
            evidence.append((s.id, field, url, s.source_evidence.get(field), s.verified_date,
                             "Устарел" if s.source_stale else None, s.data_origin))
        for claim in s.conflicting_delivery_thresholds():
            evidence.append((s.id, claim.label, claim.url, f"{claim.region}: {claim.rubles} ₽",
                             s.verified_date, "Требует уточнения", s.data_origin))
        review.extend((s.id, question) for question in missing_quote_questions(candidate))
        review.append((s.id, "Сверить позицию, артикул, фасовку и единицу измерения с внутренней номенклатурой."))
    return _excel_bytes({
        "Поставщики": pd.DataFrame(suppliers, columns=["Код Scout", "Название в карточке", "ИНН", "Город", "Сайт", "Email", "Телефон", "Статус Scout", "Код контрагента", "Статус передачи"]),
        "Позиции и условия": pd.DataFrame(offers, columns=["Код Scout", "Запрос", "Город доставки из запроса", "Позиция в источнике", "Минимум заказа", "Ориентир цены из карточки", "Доставка из карточки", "Код внутренней позиции", "Артикулы", "Единица цены", "Согласованная цена", "КП действует до", "Штук в упаковке", "Мин. партия, шт.", "Производитель"]),
        "Источники": pd.DataFrame(evidence, columns=["Код Scout", "Поле", "Ссылка", "Фрагмент источника", "Проверено", "Статус источника", "Происхождение"]),
        "На проверку": pd.DataFrame(review, columns=["Код Scout", "Что уточнить"]),
    }, literal_text=True)


def _excel_bytes(sheets: dict[str, pd.DataFrame], *, literal_text: bool = False) -> bytes:
    from openpyxl.styles import Alignment, Font, PatternFill

    buffer = io.BytesIO()
    header_fill = PatternFill(start_color="24292E", end_color="24292E", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, index=False, sheet_name=name)
            ws = writer.sheets[name]
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
            ws.row_dimensions[1].height = 30
            for cell in ws[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(vertical="center", wrap_text=True)

            for col_idx, col_name in enumerate(df.columns, start=1):
                sample_vals = df[col_name].dropna().head(50)
                max_len = max([len(str(col_name))] + [len(str(value)) for value in sample_vals])
                col_letter = ws.cell(row=1, column=col_idx).column_letter
                ws.column_dimensions[col_letter].width = min(max_len + 4, 42)

            if literal_text:
                for row in ws.iter_rows(min_row=2):
                    for cell in row:
                        if isinstance(cell.value, str):
                            cell.data_type = "s"
                            cell.alignment = Alignment(vertical="top", wrap_text=True)

    return buffer.getvalue()
