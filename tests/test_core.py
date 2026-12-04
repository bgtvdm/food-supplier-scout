import io
import json
from unittest.mock import patch

import pandas as pd
import pytest

from src.dadata_client import parse_dadata_response
from src.exporter import export_csv_bytes, export_excel_bytes, export_handoff_bytes, scored_to_dataframe
from src.models import ContactInfo, ScoredSupplier, SupplierProfile
from src.osm_search import parse_overpass_elements
from src.price_comparator import compare_quotes, get_order_terms_example, get_sample_quotes_df, read_buyer_basket, read_uploaded_quote, scope_quotes
from src.rfq import generate_rfq_message, missing_quote_questions
from src.scoring import build_executive_recommendation, filter_suppliers, is_packaging_category, matching_catalog_items, rank_suppliers, score_supplier
from src.search_agent import search_web_leads
from src.seed_suppliers import get_verified_suppliers
from src.url_parser import parse_supplier_from_html_or_text


def test_verified_catalog_has_no_fake_domains():
    suppliers = get_verified_suppliers()
    assert len(suppliers) >= 10
    for s in suppliers:
        assert s.contacts.website and ".example" not in s.contacts.website
        assert s.data_origin == "verified_catalog"


def test_packaging_catalog_keeps_entities_and_exact_models_separate():
    suppliers = {item.id: item for item in get_verified_suppliers()}
    upack = suppliers["rf-upack66-ekb"]
    assert upack.inn == "6686058884"
    assert upack.moq_rub_estimate == 1500 and upack.free_delivery_from_rub is None
    assert upack.conflicting_delivery_thresholds() == []
    region, category = upack.city, upack.category
    lid = filter_suppliers(list(suppliers.values()), category, region, "C‑19K", False, False, by_article=True)
    assert {item.id for item in lid} == {"rf-komus-pack", "rf-artplast-ekb", "rf-u2b-ekb"}
    assert [item.model for item in matching_catalog_items(suppliers["rf-artplast-ekb"], "С-19")] == ["С-19"]
    manufacturer_lid, = matching_catalog_items(suppliers["rf-komus-pack"], "1643955")
    assert manufacturer_lid.pack_qty == 420 and manufacturer_lid.minimum_qty is None
    assert manufacturer_lid.private_price and manufacturer_lid.kopecks_per_piece is None
    documented = filter_suppliers(lid, category, region, "С-19К", False, True, by_article=True)
    assert [item.id for item in documented] == ["rf-u2b-ekb"]
    gross = suppliers["rf-grossfood-ekb"]
    assert score_supplier(gross, query="моцарелла").product_match == "catalog"
    assert score_supplier(gross, query="филе куриного бедра").product_match == "catalog"


def test_scout_recommends_sourced_products_and_keeps_region_on_article_search():
    from scout import SearchRequest, search

    def lookup(query, region, by_article=False):
        return search(SearchRequest(query=query, region=region, by_article=by_article))

    with patch("scout.read_public_catalog", return_value=[]):
        mozzarella = lookup("моцарелла", "Екатеринбург")
        boxes = lookup("коробки для пиццы 240мм", "Екатеринбург")
        pepperoni = lookup("пепперони", "Казань")
        moscow = lookup("1643955", "Москва и МО", True)
        impossible = lookup("коробка для пиццы 990 мм", "Екатеринбург")

    assert mozzarella["first_contact"] == "rf-grossfood-ekb"
    assert mozzarella["candidates"][0]["matched_items"][0]["model"] == "EP-708/5729"
    assert [item["supplier"]["id"] for item in boxes["candidates"]] == ["rf-po-karton-ekb"]
    assert boxes["candidates"][0]["product_match"] == "catalog"
    assert pepperoni["first_contact"] == "rf-kazan-delicacies"
    assert [item["supplier"]["id"] for item in moscow["candidates"]] == ["rf-komus-pack"]
    assert moscow["first_contact"] is None
    assert not impossible["candidates"]


def test_scout_finds_a_known_article_inside_a_purchase_description():
    from scout import SearchRequest, search

    with patch("scout.read_public_catalog", return_value=[]):
        for query in ("Комус С-19К", "1 000 оригинальных крышек Комус C‑19K для ресторана"):
            result = search(SearchRequest(query=query, region="Екатеринбург"))
            matches = {
                item["supplier"]["id"]: [product["model"] for product in item["matched_items"]]
                for item in result["candidates"] if item["product_match"] == "article"
            }
            assert matches == {key: ["С-19К"] for key in ("rf-u2b-ekb", "rf-artplast-ekb", "rf-komus-pack")}
        excluded = search(SearchRequest(query="крышка кроме С-19К", region="Екатеринбург"))
    assert all(item["product_match"] != "article" for item in excluded["candidates"])


def test_regional_shipping_disagreement_surfaces_as_a_quote_question():
    supplier = next(item for item in get_verified_suppliers() if item.id == "rf-u2b-ekb")
    claims = supplier.conflicting_delivery_thresholds("Екатеринбург")
    assert {claim.rubles for claim in claims} == {1500, 3000}
    assert len({claim.url for claim in claims}) == 2
    assert supplier.conflicting_delivery_thresholds("Казань") == []
    scored = score_supplier(supplier, query="С-19К", target_region="Екатеринбург")
    assert scored.product_match == "article"
    assert abs(sum(scored.contact_weights.values()) - 100) < 0.2
    assert "условия и график доставки" in scored.missing_fields
    assert any("порог бесплатной доставки" in q for q in missing_quote_questions(scored))


def test_web_discovery_keeps_order_and_treats_provider_results_as_links():
    with patch("requests.post") as post:
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"results": [
            {"title": "Поставщик", "url": "https://first.example/product", "content": "Unverified"},
            {"title": "Повтор", "url": "https://first.example/product"},
            {"title": "Некорректная ссылка", "url": "javascript:void(0)"},
            {"url": "https://second.example/delivery"},
        ]}
        result = search_web_leads("коробки 330 мм", "Екатеринбург", "fixture")
        assert result == [
            {"title": "Поставщик", "url": "https://first.example/product"},
            {"title": "second.example", "url": "https://second.example/delivery"},
        ]
        assert post.call_args.kwargs["json"]["search_depth"] == "basic"
        assert post.call_args.kwargs["allow_redirects"] is False
        post.return_value.status_code = 429
        with pytest.raises(ValueError, match="сейчас недоступен"):
            search_web_leads("коробки", "Екатеринбург", "fixture")


def test_handoff_has_evidence_and_leaves_contract_fields_empty():
    from openpyxl import load_workbook

    supplier = SupplierProfile(
        id="pilot", name="=2+2", city="Екатеринбург", category="Упаковка для доставки еды",
        price_range="Витрина: 21 ₽/шт", source_stale=True,
        sources={"Товар в каталоге": "https://supplier.example/product"},
        source_evidence={"Товар в каталоге": "Коробки 300 × 300 × 40 мм"},
    )
    contents = export_handoff_bytes([score_supplier(supplier)], {"pilot": ("Коробки 300 мм", "Екатеринбург")})
    book = load_workbook(io.BytesIO(contents))
    assert book.sheetnames == ["Поставщики", "Позиции и условия", "Источники", "На проверку"]
    assert book["Поставщики"]["B2"].value == "=2+2"
    assert book["Поставщики"]["B2"].data_type == "s"
    assert book["Поставщики"]["I2"].value is None
    assert book["Позиции и условия"]["B2"].value == "Коробки 300 мм"
    assert book["Позиции и условия"]["F2"].value == "Витрина: 21 ₽/шт"
    assert book["Позиции и условия"]["K2"].value is None
    assert book["Источники"]["F2"].value == "Устарел"
    assert book["Источники"]["C2"].value == "https://supplier.example/product"
    assert book["На проверку"].max_row > 2


def test_procureiq_fair_scoring_excludes_missing_commercial_from_denominator():
    sup = SupplierProfile(
        id="t-1",
        name="Тест Дистрибьютор",
        inn="7729409940",
        category="Мясо, сыры и молочная группа",
        city="Москва и МО",
        regions_served=["Москва и МО"],
        contacts=ContactInfo(phone="+7 (495) 111-22-33", website="https://test.ru"),
        certificates=["ХАССП", "ФГИС «Меркурий»", "ТР ТС 021/2011"],
        delivery_terms="Ежедневная доставка рефрижератором",
        has_cold_chain=True,
    )
    scored = score_supplier(sup, query="сыр", category="Мясо, сыры и молочная группа", target_region="Москва и МО")
    assert scored.breakdown["Цена и MOQ"] is None
    assert scored.evaluated_criteria_count == 4
    assert scored.total_score >= 80
    assert scored.data_coverage_pct == 67


def test_category_aware_scoring_does_not_penalize_packaging_for_cold_chain():
    suppliers = get_verified_suppliers()
    pack = [s for s in suppliers if is_packaging_category(s.category)]
    without_cold = rank_suppliers(pack, category="Упаковка для доставки еды", require_cold_chain=False)
    with_cold = rank_suppliers(pack, category="Упаковка для доставки еды", require_cold_chain=True)
    assert without_cold[0].total_score == with_cold[0].total_score
    assert "ТР ТС 005/2011" in " ".join(without_cold[0].expected_compliance)


def test_zero_key_url_parser_extracts_contacts_inn_moq_and_certs():
    raw_text = (
        "ООО УралСыр — производитель моцареллы для пиццы в Екатеринбурге. ИНН 6670123456. "
        "Минимальный заказ от 12 000 руб. Цена от 590 ₽/кг. "
        "Ежедневная доставка рефрижератором по Екатеринбургу. "
        "Работаем в ФГИС Меркурий, ХАССП, декларация ТР ТС 021/2011, ЭДО. "
        "Отсрочка платежа 14 дней с НДС. Тел. +7 (343) 555-44-33, sales@uralsyr.ru, t.me/uralsyr_b2b"
    )
    prof = parse_supplier_from_html_or_text(
        url="https://uralsyr.ru/horeca",
        raw_text=raw_text,
        title="УралСыр — сыры для HoReCa",
        region_hint="Екатеринбург",
    )
    assert prof.name == "УралСыр"
    assert prof.inn == "6670123456"
    assert prof.moq_rub_estimate == 12000
    assert prof.has_cold_chain is True
    assert "+7 (343) 555-44-33" in (prof.contacts.phone or "")
    assert prof.contacts.email == "sales@uralsyr.ru"
    assert "Telegram: @uralsyr_b2b" in (prof.contacts.messenger or "")
    assert any("Меркурий" in c for c in prof.certificates)
    assert any("ХАССП" in c for c in prof.certificates)
    assert prof.price_range and "590" in prof.price_range
    assert prof.sources["Условия доставки"] == "https://uralsyr.ru/horeca"
    assert "рефрижератором" in prof.source_evidence["Условия доставки"]


def test_pasted_product_evidence_keeps_the_packaging_size_filter():
    category = "Упаковка для доставки еды"
    candidate = parse_supplier_from_html_or_text(
        "https://supplier.example/catalog",
        "Коробка для пиццы 240*240*40мм. Доставка по Екатеринбургу по согласованию.",
        category_hint=category, region_hint="Екатеринбург",
    )
    assert filter_suppliers([candidate], category, "Екатеринбург", "коробка для пиццы 240 мм", False, False) == [candidate]
    assert filter_suppliers([candidate], category, "Екатеринбург", "коробка для пиццы 330 мм", False, False) == []


def test_scout_labels_a_matching_pasted_excerpt_without_assuming_regional_delivery():
    from scout import SearchRequest, SourceRequest, search, source

    url = "https://supplier.example/coffee"
    pasted = source(SourceRequest(
        url=url, name="Обжарщик",
        text="Кофе Гватемала декаф, фильтр. Доставка транспортной компанией. sales@supplier.example",
        region="Санкт-Петербург и ЛО",
    ))
    with patch("scout.read_public_catalog", return_value=[]):
        response = search(SearchRequest(query="декаф", region="Санкт-Петербург и ЛО", added=[pasted["supplier"]]))

    candidate, = response["candidates"]
    assert candidate["product_match"] == "catalog"
    assert candidate["supplier"]["contacts"]["source_url"] == url
    assert candidate["supplier"]["sources"]["Товар в каталоге"] == url
    assert "Кофе Гватемала декаф" in candidate["supplier"]["source_evidence"]["Товар в каталоге"]
    assert candidate["supplier"]["regions_served"] == []
    assert response["first_contact"] is None


def test_scout_retains_separate_delivery_evidence_for_the_selected_city():
    from openpyxl import load_workbook
    from scout import SearchRequest, SourceRequest, search, source

    product_url = "https://supplier.example/catalog/mozzarella"
    delivery_url = "https://supplier.example/shipping"
    excerpt = "Осуществляем доставку по Казани с понедельника по пятницу."
    pasted = source(SourceRequest.model_validate({
        "url": product_url,
        "name": "Поставщик сыров",
        "text": "Сыр Моцарелла Пицца 1000 г. Заказы: sales@supplier.example",
        "region": "Казань",
        "regional_delivery_url": delivery_url,
        "regional_delivery_text": excerpt,
    }))["supplier"]

    with patch("scout.get_verified_suppliers", return_value=[]), patch("scout.read_public_catalog", return_value=[]):
        for region, selected in (("Казань", pasted["id"]), ("Екатеринбург", None)):
            result = search(SearchRequest(query="моцарелла", region=region, added=[pasted]))
            assert result["first_contact"] == selected
        unrelated = search(SearchRequest(query="круассаны", region="Казань", added=[pasted]))
        assert unrelated["first_contact"] is None

    assert pasted["regions_served"] == ["Казань"]
    assert pasted["sources"]["Доставка: Казань"] == delivery_url
    assert pasted["source_evidence"]["Доставка: Казань"] == excerpt
    assert pasted["contacts"]["source_url"] == product_url
    candidate = ScoredSupplier.model_validate(result["candidates"][0])
    exported = export_handoff_bytes([candidate], {candidate.supplier.id: ("моцарелла", "Казань")})
    workbook = load_workbook(io.BytesIO(exported))
    assert any(row[1:4] == ("Доставка: Казань", delivery_url, excerpt)
               for row in workbook["Источники"].iter_rows(min_row=2, values_only=True))


def test_pasted_negative_cold_chain_does_not_pass_the_required_filter():
    supplier = parse_supplier_from_html_or_text(
        "https://supplier.example/poultry", "Куриное бедро оптом. Доставка рефрижератором не осуществляется."
    )
    assert supplier.has_cold_chain is False
    assert not filter_suppliers([supplier], "Все категории", "Вся РФ", "куриное бедро", True, False)
    positive = parse_supplier_from_html_or_text(
        "https://supplier.example/poultry", "Куриное бедро оптом, доставка рефрижератором без доплаты."
    )
    assert positive.has_cold_chain is True


def test_edi_does_not_count_as_product_document_evidence():
    supplier = parse_supplier_from_html_or_text(
        "https://supplier.example/", "Поставки упаковки для еды. Работаем через ЭДО и выставляем УПД."
    )
    scored = score_supplier(supplier)
    assert "ЭДО" in supplier.certificates
    assert "сведения о декларациях или сертификатах" in scored.missing_fields
    assert any("Документы на нужные позиции" in item for item in missing_quote_questions(scored))
    assert not filter_suppliers([supplier], "Все категории", "Вся РФ", "", False, True)

    supplier.certificates.append("Декларация ЕАЭС ТР ТС 005/2011")
    assert filter_suppliers([supplier], "Все категории", "Вся РФ", "", False, True) == [supplier]


def test_osm_overpass_parser_filters_food_wholesalers():
    mock_elements = [
        {
            "type": "node",
            "id": 12345,
            "tags": {
                "name": "ФудСити Опт Продукты",
                "shop": "wholesale",
                "wholesale": "food",
                "phone": "+7 495 000 11 22",
                "website": "foodcity-test.ru",
                "addr:street": "Калужское шоссе",
                "addr:housenumber": "10",
            },
        },
        {
            "type": "node",
            "id": 99999,
            "tags": {"name": "СтройМатериалы Мега", "shop": "wholesale", "wholesale": "building_materials"},
        },
    ]
    profiles = parse_overpass_elements(mock_elements, city="Москва и МО")
    assert len(profiles) == 1
    assert profiles[0].name == "ФудСити Опт Продукты"
    assert profiles[0].contacts.website == "https://foodcity-test.ru"
    assert profiles[0].data_origin == "osm_map"


def test_price_comparator_landed_cost_and_csv_upload():
    df = get_sample_quotes_df()
    sku_comp, sup_totals, summary = compare_quotes(df)
    assert len(sku_comp) == 4
    assert len(sup_totals) == 3
    assert summary["best_single_total"] > 0
    assert summary["split_total"] > 0

    csv_sample = "Товар;Цена;Кол-во;Доставка\nМоцарелла;610;10;500\nРис;3500;2;500\n".encode("utf-8-sig")
    parsed_df = read_uploaded_quote(csv_sample, "quote_a.csv", default_supplier_name="Поставщик А")
    assert len(parsed_df) == 2
    assert parsed_df["Цена"].iloc[0] == 610


def test_order_terms_calculate_full_and_split_orders_from_the_master_fixture():
    frame, basket = get_order_terms_example()
    scoped, _ = scope_quotes(frame, basket)
    _, _, summary = compare_quotes(scoped, basket)
    assert summary["best_single_total"] == 47600
    assert summary["split_total"] == 48100
    assert summary["order_terms"]["single"]["delivery"] == {"Пример А": 0}
    assert summary["order_terms"]["split"]["delivery"] == {"Пример А": 1000, "Пример Б": 1500}
    rounded, = summary["order_terms"]["rounded_offers"]
    assert (rounded["quantity"], rounded["extra"], rounded["goods"]) == (1260, 260, 21659.40)

    frame.loc[frame["Поставщик"] == "Пример Б", "Доставка"] = None
    scoped, _ = scope_quotes(frame, basket)
    _, _, summary = compare_quotes(scoped, basket)
    assert summary["delivery_break_even"] == [{"supplier": "Пример Б", "fee_at_parity": 1000.0}]
    assert "Пример Б" not in summary["order_terms"]["split"]["delivery"]


def test_order_terms_import_keeps_missing_prices_and_enforces_the_minimum_and_threshold():
    inputs = (
        ("A", "Коробка;10;шт;1260;;420;12600;12600\nКрышка;;шт;;;;;"),
        ("B", "Коробка;9;шт;;0;420;11341;\nКрышка;2;шт;;0;1;11341;"),
    )
    header = "Товар;Цена;Ед. изм.;Кол-во;Доставка;Кратность;Минимум заказа;Бесплатная доставка от\n"
    frame = pd.concat([read_uploaded_quote((header + text).encode(), f"{name}.csv", name, buyer_basket=True)
                       for name, text in inputs], ignore_index=True)
    basket = read_buyer_basket("Коробка;шт;1000\nКрышка;шт;1")
    scoped, review = scope_quotes(frame, basket)
    _, _, summary = compare_quotes(scoped, basket)
    assert summary["best_single_supplier"] == "B"
    assert summary["best_single_total"] == 11342
    assert summary["split_total"] is None
    assert review["conflicts"][0]["reason"] == "Цена в КП отсутствует."
    assert summary["order_terms"]["review"][0]["minimum"] == 12600

    box_only, _ = scope_quotes(frame, {"Коробка": ("шт", 1000)})
    _, _, summary = compare_quotes(box_only, {"Коробка": ("шт", 1000)})
    assert summary["best_single_total"] == 12600
    assert summary["order_terms"]["single"]["delivery"] == {"A": 0}
    assert summary["order_terms"]["review"][1]["gap"] == 1


def test_buyer_basket_excludes_extra_products_and_incompatible_offers():
    basket = read_buyer_basket("Товар\tЕд. изм.\tКол-во\nКоробка 300\tшт\t1 000\nВкладыш\tшт\t1 000")
    quote_a = "Товар;Цена;Ед. изм.;Кол-во;Доставка\nКоробка 300;22;шт;1000;0\nВкладыш;2;шт;1000;0\nБумага;1;кг;10;0\n"
    quote_b = "Товар;Цена;Ед. изм.;Кол-во;Доставка\nКОРОБКА  300;18;шт;;100\nВкладыш;1;уп;1000;100\n"
    frame = pd.concat([read_uploaded_quote(text.encode(), f"{name}.csv", name, buyer_basket=True)
                       for name, text in (("A", quote_a), ("B", quote_b))], ignore_index=True)
    scoped, review = scope_quotes(frame, basket)
    items, _, summary = compare_quotes(scoped, basket)
    assert items["Товар"].tolist() == ["Коробка 300", "Вкладыш"]
    assert summary["best_single_supplier"] == "A"
    assert summary["best_single_total"] == 24000
    assert summary["split_total"] == 20100
    assert review["outside_basket"] == review["price_list_lines"] == review["conflict_count"] == 1
    assert "уп" in review["conflicts"][0]["reason"]


def test_buyer_basket_keeps_unquoted_items_and_rejects_amount_mismatches():
    basket = read_buyer_basket("Сыр;кг;10,5\nРис;кг;4")
    quote_csv = "Товар;Цена;Ед. изм.;Кол-во;Доставка\nСыр;400;кг;10;0\nРис;500;мешок;4;0\n"
    frame = read_uploaded_quote(quote_csv.encode(), "a.csv", "A", buyer_basket=True)
    scoped, review = scope_quotes(frame, basket)
    items, totals, summary = compare_quotes(scoped, basket)
    assert items["Товар"].tolist() == ["Сыр", "Рис"]
    assert totals.empty and summary["best_single_total"] is None and summary["split_total"] is None
    assert review["conflict_count"] == 2
    assert "10.5" in review["conflicts"][0]["reason"]
    with pytest.raises(ValueError, match="повторно"):
        read_buyer_basket("Сыр;кг;2\nсыр;кг;3")


def test_price_comparison_picks_a_split_with_lower_total_delivery_cost():
    df = pd.DataFrame(
        [
            ("Сыр", "A", "кг", 10, 1, 0),
            ("Рис", "A", "кг", 18, 1, 0),
            ("Сыр", "B", "кг", 1, 1, 100),
            ("Рис", "C", "кг", 4, 1, 1),
        ],
        columns=["Товар", "Поставщик", "Ед. изм.", "Цена", "Кол-во", "Доставка"],
    )
    rows, _, summary = compare_quotes(df)
    assert summary["best_single_supplier"] == "A"
    assert summary["best_single_total"] == 28
    assert summary["split_total"] == 15
    assert summary["savings_if_split"] == 13
    assert rows.set_index("Товар").loc["Сыр", "Поставщик в сценарии разделения"] == "A"


def test_csv_quote_summary_serializes_for_the_browser():
    first = "Товар;Цена;Кол-во;Доставка\nСыр;10;20;0\nРис;20;20;0\n".encode("utf-8")
    second = "Товар;Цена;Кол-во;Доставка\nСыр;8;20;5\nРис;22;20;5\n".encode("utf-8")
    quotes = pd.concat([read_uploaded_quote(first, "a.csv", "A"), read_uploaded_quote(second, "b.csv", "B")])
    summary = json.loads(json.dumps(compare_quotes(quotes)[2]))
    assert summary["split_total"] == 565
    assert summary["savings_if_split"] == 35


def test_quote_with_unconfirmed_delivery_cannot_win_basket():
    cheap = "Товар;Цена;Кол-во\nСыр;10000;1\n".encode("utf-8")
    confirmed = "Товар;Цена;Кол-во;Доставка\nСыр;10500;1;0\n".encode("utf-8")
    frame = pd.concat([read_uploaded_quote(cheap, "a.csv", "A"), read_uploaded_quote(confirmed, "b.csv", "B")])
    items, totals, summary = compare_quotes(frame)
    assert items.iloc[0]["Лучший поставщик"] == "A"
    assert pd.isna(totals.set_index("Поставщик").loc["A", "Итого Landed Cost (₽)"])
    assert summary["best_single_supplier"] == "B"
    assert summary["delivery_unknown_suppliers"] == ["A"]
    assert summary["delivery_benchmark_total"] == 10500
    assert summary["delivery_break_even"] == [{"supplier": "A", "fee_at_parity": 500}]


def test_delivery_break_even_uses_best_delivered_basket_and_excludes_partial_quotes():
    quotes = pd.DataFrame(
        [
            ("Сыр", "A", "кг", 10, 1, 0), ("Рис", "A", "кг", 18, 1, 0),
            ("Рис", "B", "кг", 4, 1, 1),
            ("Сыр", "Равно", "кг", 10, 1, None), ("Рис", "Равно", "кг", 5, 1, None),
            ("Сыр", "Дороже", "кг", 10, 1, None), ("Рис", "Дороже", "кг", 7.25, 1, None),
            ("Сыр", "Частичное КП", "кг", 2, 1, None),
        ],
        columns=["Товар", "Поставщик", "Ед. изм.", "Цена", "Кол-во", "Доставка"],
    )
    _, _, summary = compare_quotes(quotes)
    assert summary["delivery_benchmark_total"] == 15
    assert summary["delivery_break_even"] == [
        {"supplier": "Равно", "fee_at_parity": 0},
        {"supplier": "Дороже", "fee_at_parity": -2.25},
    ]
    assert "Частичное КП" in summary["delivery_unknown_suppliers"]

    quotes["Доставка"] = float("nan")
    _, _, summary = compare_quotes(quotes)
    assert summary["delivery_benchmark_total"] is None
    assert summary["delivery_break_even"] == []


def test_quote_shows_split_alternative_when_one_supplier_has_every_lowest_price():
    frame = get_sample_quotes_df().iloc[:6].copy()
    frame.loc[frame["Поставщик"].str.startswith("Поставщик A"), "Цена"] = 1
    _, _, summary = compare_quotes(frame)
    assert summary["best_single_total"] == 60
    assert summary["split_total"] == 25920
    assert summary["savings_if_split"] == 60 - 25920


def test_price_comparison_does_not_rank_a_partial_quote_as_full_basket():
    df = pd.DataFrame(
        [("Сыр", "A", "кг", 10, 1, 2), ("Рис", "B", "кг", 8, 1, 3)],
        columns=["Товар", "Поставщик", "Ед. изм.", "Цена", "Кол-во", "Доставка"],
    )
    _, _, summary = compare_quotes(df)
    assert summary["best_single_supplier"] is None
    assert summary["best_single_total"] is None
    assert summary["split_total"] == 23
    assert summary["savings_if_split"] is None

    df.loc[1, "Товар"] = "Сыр"
    df.loc[1, "Кол-во"] = 2
    with pytest.raises(ValueError, match="одинаковые единицы"):
        compare_quotes(df)


def test_dadata_response_parser():
    mock_payload = {
        "suggestions": [
            {
                "value": "ООО «МАРР РУССИЯ»",
                "data": {
                    "inn": "7729409940",
                    "ogrn": "1037729000000",
                    "okved": "46.32",
                    "state": {"status": "ACTIVE", "registration_date": 1041379200000},
                    "address": {"value": "г Москва"},
                },
            }
        ]
    }
    chk = parse_dadata_response(mock_payload, "7729409940")
    assert chk is not None
    assert chk.status == "ACTIVE"
    assert chk.reg_year == 2003


def test_rfq_and_exports():
    suppliers = get_verified_suppliers()
    ranked = rank_suppliers(suppliers)
    rec = build_executive_recommendation(ranked)
    assert "Приоритет №1" in rec

    pack_item = next(r for r in ranked if is_packaging_category(r.supplier.category))
    rfq = generate_rfq_message(pack_item, "контейнеры для суши", "Москва и МО", channel="Email")
    assert "ТР ТС 005/2011" in rfq and "Меркурий" not in rfq

    df = scored_to_dataframe(ranked)
    assert "Покрытие данных (%)" in df.columns
    assert export_csv_bytes(ranked).startswith(b"\xef\xbb\xbf")
    assert len(export_excel_bytes(ranked)) > 4500


def test_scout_rfq_asks_each_supplier_for_a_comparable_offer():
    from scout import RfqRequest, rfq

    suppliers = {item.id: item for item in get_verified_suppliers()}
    for supplier_id in ("rf-u2b-ekb", "rf-artplast-ekb"):
        candidate = score_supplier(suppliers[supplier_id], query="С-19К", target_region="Екатеринбург")
        for channel in ("Email", "Telegram / WhatsApp"):
            message = rfq(RfqRequest(
                candidate=candidate, query="С-19К", region="Екатеринбург", volume="1 000 шт.", channel=channel,
            ))["message"]
            for requirement in ("1 000 шт.", "цену за единицу", "НДС", "фасовку", "минимальную партию",
                                "наличие", "стоимость и срок доставки", "срок действия КП", "ТР ТС 005/2011"):
                assert requirement in message
            assert ("порог бесплатной доставки" in message) == (supplier_id == "rf-u2b-ekb")


def test_handoff_uses_the_same_text_matches_as_search():
    from openpyxl import load_workbook
    from scout import SearchRequest, search

    gross = next(item for item in get_verified_suppliers() if item.id == "rf-grossfood-ekb")
    artplast = next(item for item in get_verified_suppliers() if item.id == "rf-artplast-ekb")
    for supplier, query, expected, unrelated in (
        (gross, "филе куриного бедра", "Филе куриного бедра", "моцарелла"),
        (artplast, "крышка для суши", "Крышка для суши С-19К", "без крышки"),
    ):
        with patch("scout.read_public_catalog", return_value=[]):
            result = search(SearchRequest(query=query, region="Екатеринбург"))["candidates"]
        candidate = next(item for item in result if item["supplier"]["id"] == supplier.id)
        scored = score_supplier(supplier, query=query, target_region="Екатеринбург")
        book = load_workbook(io.BytesIO(export_handoff_bytes([scored], {supplier.id: (query, "Екатеринбург")})))
        position, = list(book["Позиции и условия"].values)[1:]
        assert expected in position[3]
        assert unrelated not in position[3]
        if candidate["matched_items"]:
            assert [item["name"] for item in candidate["matched_items"]] == [position[3]]
