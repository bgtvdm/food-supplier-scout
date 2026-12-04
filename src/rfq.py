from __future__ import annotations

from src.models import ScoredSupplier
from src.scoring import catalog_items_for_query, get_expected_compliance, is_packaging_category, needs_mercury_or_cold_chain


def missing_quote_questions(scored: ScoredSupplier) -> list[str]:
    documents_question = f"Документы на нужные позиции ({', '.join(get_expected_compliance(scored.supplier))})"
    questions = {
        "прямой телефон или email": "Телефон или email менеджера оптовых продаж",
        "официальный сайт": "Ссылка на официальный сайт или каталог",
        "минимальный объём заказа (MOQ)": "Минимальная сумма или объём заказа",
        "актуальный оптовый прайс-лист": "Актуальный оптовый прайс",
        "подтверждённые декларации/сертификаты": documents_question,
        "сведения о декларациях или сертификатах": documents_question,
        "условия и график доставки": "График, стоимость и условия доставки",
    }
    supplier = scored.supplier
    result = [questions[field] for field in scored.missing_fields if field in questions]
    if supplier.conflicting_delivery_thresholds():
        result.append("Действующий порог бесплатной доставки в нужный город: на сайте указаны разные условия")
    if supplier.catalog_items:
        result.append("Цена, наличие, фасовка и минимальная партия для выбранного артикула и объёма")
    if not supplier.payment_terms:
        result.append("Условия оплаты и возможность отсрочки")
    if supplier.has_cold_chain is None and needs_mercury_or_cold_chain(supplier.category, supplier.subcategories):
        result.append("Температурный режим при доставке")
    if not supplier.tax_terms:
        result.append("Работа с НДС и условия выставления счёта")
    return result


def draft_missing_quote(
    scored: ScoredSupplier,
    product_query: str,
    target_region: str,
    volume: str,
    channel: str,
    buyer: str,
    *,
    required_specs: str = "",
    preferred_specs: str = "",
    delivery_by: str = "",
    brief_reference: str = "",
) -> str:
    product = product_query.strip() or scored.supplier.category.lower()
    supplier = scored.supplier
    documents = ", ".join(get_expected_compliance(supplier))
    questions = [
        "Подтвердите наличие и ближайшую дату отгрузки. Укажите фасовку, кратность и минимальную партию",
        "Укажите цену за единицу, НДС и срок действия КП",
        f"Укажите стоимость и срок доставки в выбранный регион ({target_region})",
        f"Приложите действующие документы для выбранной позиции ({documents})",
    ]
    for item in catalog_items_for_query(supplier, product_query):
        if item.seller_code and not item.manufacturer_code:
            questions.append(f"Подтвердите артикул производителя для позиции продавца {item.seller_code}")
    if supplier.conflicting_delivery_thresholds(target_region):
        questions.append("Подтвердите действующий порог бесплатной доставки: на сайте указаны разные условия")
    if not supplier.payment_terms:
        questions.append("Укажите условия оплаты и возможность отсрочки")
    if needs_mercury_or_cold_chain(supplier.category, supplier.subcategories):
        questions.append("Подтвердите температурный режим при доставке")
    specs = [
        f"{label}: {value.strip()}"
        for label, value in (
            ("Спецификация", brief_reference), ("Обязательные требования", required_specs),
            ("Предпочтения", preferred_specs), ("Доставка до", delivery_by),
        )
        if value.strip()
    ]
    brief = "\n".join(specs) + "\n" if specs else ""
    if specs:
        questions.append("Укажите отклонения и аналоги отдельной строкой")
    if channel == "Telegram / WhatsApp":
        topics = "\n".join(f"• {question}." for question in questions)
        return (
            f"Здравствуйте, {scored.supplier.name}!\n"
            f"Ищем поставщика по запросу «{product}» в регионе {target_region}.\n"
            f"План закупок: {volume.rstrip('.')}.\n{brief}Подскажите, пожалуйста:\n{topics}\n{buyer}"
        )
    topics = "\n".join(f"{index}. {question}." for index, question in enumerate(questions, start=1))
    return (
        f"Тема: Запрос КП · {product} · {target_region}\n\n"
        f"Здравствуйте, {scored.supplier.name}!\n\n"
        f"Нужна поставка по запросу «{product}» в регионе {target_region}. План закупок: {volume.rstrip('.')}.\n{brief}\n"
        f"Подскажите, пожалуйста:\n{topics}\n\nС уважением,\n{buyer}"
    )


def generate_rfq_message(
    scored: ScoredSupplier,
    product_query: str,
    target_region: str,
    volume_hint: str = "регулярные оптовые поставки (начинаем с тестовой партии)",
    channel: str = "Email",
    buyer_company: str = "Команда закупок",
) -> str:
    s = scored.supplier
    product_text = product_query.strip() if product_query.strip() else s.category.lower()
    is_pack = is_packaging_category(s.category)
    needs_cold_chain = needs_mercury_or_cold_chain(s.category, s.subcategories)

    questions = [
        "Актуальный оптовый прайс-лист (желательно в Excel/CSV) и наличие позиций на складе.",
    ]

    if "минимальный объём заказа (MOQ)" in scored.missing_fields:
        questions.append("Минимальную сумму или объём первого и регулярных заказов (MOQ).")
    else:
        questions.append(
            f"Подтвердите актуальность минимального заказа ({s.moq_text}) и возможность тестовой отгрузки."
        )

    if is_pack:
        questions.append(
            "Копии деклараций соответствия ТР ТС 005/2011 (пищевая упаковка), сроки и минимальный тираж при брендировании."
        )
    else:
        questions.append(f"Документы на конкретные позиции ({', '.join(scored.expected_compliance)}).")

    if "условия и график доставки" in scored.missing_fields:
        temp_note = " и температурный режим" if needs_cold_chain else ""
        questions.append(f"График, стоимость доставки{temp_note} в регион: {target_region}.")
    else:
        questions.append(
            f"Ближайший график доставок в регион {target_region} (указано: {s.delivery_terms})."
        )

    questions.append("Условия оплаты (предоплата / отсрочка для постоянных клиентов, работа с НДС).")

    numbered = "\n".join(f"{idx}. {q}" for idx, q in enumerate(questions, start=1))

    if channel == "Telegram / WhatsApp":
        return (
            f"Добрый день, коллеги из {s.name}!\n\n"
            f"Ищем надёжного поставщика по направлению «{product_text}» "
            f"(регион: {target_region}, план: {volume_hint}).\n\n"
            f"Подскажите, пожалуйста:\n"
            f"{numbered}\n\n"
            f"Если условия подойдут, готовы оперативно согласовать тестовую поставку. Спасибо!\n"
            f"— {buyer_company}"
        )

    subject = f"Запрос КП: {product_text} ({target_region})"
    return (
        f"Тема: {subject}\n\n"
        f"Здравствуйте, команда {s.name}!\n\n"
        f"Рассматриваем вашу компанию в качестве поставщика по направлению «{product_text}». "
        f"Регион доставки: {target_region}. Формат работы: {volume_hint}.\n\n"
        f"Просим направить коммерческое предложение и уточнить следующие детали:\n"
        f"{numbered}\n\n"
        f"Будем признательны за ответ в течение 1–2 рабочих дней.\n\n"
        f"С уважением,\n"
        f"{buyer_company}"
    )
