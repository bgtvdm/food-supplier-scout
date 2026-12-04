from __future__ import annotations

import os
from typing import Dict, List
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from src.dadata_client import verify_inn_dadata
from src.exporter import export_csv_bytes, export_excel_bytes, scored_to_dataframe
from src.models import ScoredSupplier, ScoringWeights, SupplierProfile
from src.osm_search import CITY_COORDS, search_osm_food_wholesalers
from src.price_comparator import compare_quotes, get_sample_quotes_df, read_uploaded_quote
from src.rfq import generate_rfq_message
from src.scoring import build_executive_recommendation, filter_suppliers, is_packaging_category, rank_suppliers
from src.search_agent import run_live_supplier_search
from src.seed_suppliers import CATEGORIES, REGIONS, get_verified_suppliers
from src.url_parser import fetch_and_parse_supplier_url

load_dotenv()

st.set_page_config(
    page_title="Food Supplier Scout — поставщики для HoReCa",
    layout="wide",
    initial_sidebar_state="collapsed",
)

CUSTOM_CSS = '''
<style>
[data-testid="stMainBlockContainer"] {
    max-width: 77rem;
    padding-top: 3.25rem;
}
[data-testid="stMainBlockContainer"] h1 {
    font-size: 2.45rem;
    line-height: 1.05;
    letter-spacing: -.037em;
}
[role="tab"] { min-height: 2.8rem; }
[role="tab"] p { font-weight: 600; }
[data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
@media (max-width: 640px) {
    [data-testid="stMainBlockContainer"] { padding-top: 2.5rem; }
    [data-testid="stMainBlockContainer"] h1 { font-size: 1.9rem; }
}
.badge-green {
    background-color: #E6F4EA;
    color: #137333;
    padding: 3px 10px;
    border-radius: 999px;
    font-weight: 600;
    font-size: 0.82rem;
}
.badge-amber {
    background-color: #FEF7E0;
    color: #B06000;
    padding: 3px 10px;
    border-radius: 999px;
    font-weight: 600;
    font-size: 0.82rem;
}
.badge-orange {
    background-color: #FCE8E6;
    color: #C5221F;
    padding: 3px 10px;
    border-radius: 999px;
    font-weight: 600;
    font-size: 0.82rem;
}
</style>
'''
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

STATUS_OPTIONS = ["Новый", "Отправлен запрос КП", "Ждём прайс", "В шорт-листе", "Не подходит"]
ORIGIN_LABELS = {
    "verified_catalog": "Каталог",
    "url_parser": "Разобран по URL (0 ключей)",
    "osm_map": "Карта OSM (0 ключей)",
    "live_ai": "Live AI-поиск",
}


def init_state() -> None:
    if "suppliers_pool" not in st.session_state:
        st.session_state.suppliers_pool = get_verified_suppliers()
    if "custom_suppliers" not in st.session_state:
        st.session_state.custom_suppliers = []
    if "osm_results" not in st.session_state:
        st.session_state.osm_results = []
    if "notes_store" not in st.session_state:
        st.session_state.notes_store = {}
    if "status_store" not in st.session_state:
        st.session_state.status_store = {}
    if "dadata_store" not in st.session_state:
        st.session_state.dadata_store = {}
    if "quotes_df" not in st.session_state:
        st.session_state.quotes_df = None


def apply_user_edits(suppliers: List[SupplierProfile]) -> List[SupplierProfile]:
    updated = []
    seen_ids = set()
    for s in suppliers:
        if s.id in seen_ids:
            continue
        seen_ids.add(s.id)
        copy_s = s.model_copy(deep=True)
        if copy_s.id in st.session_state.notes_store:
            copy_s.user_notes = st.session_state.notes_store[copy_s.id]
        if copy_s.id in st.session_state.status_store:
            copy_s.status = st.session_state.status_store[copy_s.id]
        if copy_s.id in st.session_state.dadata_store:
            copy_s.dadata = st.session_state.dadata_store[copy_s.id]
        updated.append(copy_s)
    return updated


def render_badge(tier: str, color: str) -> str:
    css_class = {
        "green": "badge-green",
        "amber": "badge-amber",
        "orange": "badge-orange",
    }.get(color, "badge-amber")
    return f'<span class="{css_class}">{tier}</span>'


def set_search_filters(query: str, category: str, region: str) -> None:
    st.session_state.update(product_query=query, product_category=category, product_region=region)


def save_supplier_edit(store: str, supplier_id: str, widget_key: str) -> None:
    st.session_state[store][supplier_id] = st.session_state[widget_key]


def main() -> None:
    init_state()

    st.title("Поставщики для HoReCa")
    st.write("Подберите поставщика по товару и городу, проверьте условия и подготовьте запрос КП.")

    with st.sidebar:
        st.header("Критерии закупки")
        max_moq = st.number_input(
            "Допустимый минимум заказа, ₽ (0 — любой)",
            min_value=0,
            max_value=500000,
            value=20000,
            step=5000,
        )
        require_certs = st.checkbox(
            "Требовать документы (ЕАЭС / Меркурий / ХАССП)",
            value=True,
        )
        require_cold_chain = st.checkbox(
            "Обязательна холодовая цепь (для еды)", value=False
        )
        only_with_certs = st.checkbox("Скрыть без данных о документах", value=False)

        with st.expander("Веса оценки", expanded=False):
            st.caption("Покрытие показывает, какая часть ключевых условий известна.")
            w_rel = st.slider("Релевантность и регион", 0.0, 1.0, 0.30, 0.05)
            w_com = st.slider("Цена и MOQ", 0.0, 1.0, 0.25, 0.05)
            w_cmp = st.slider("Документы (категорийные)", 0.0, 1.0, 0.20, 0.05)
            w_log = st.slider("Логистика и доставка", 0.0, 1.0, 0.15, 0.05)
            w_cnt = st.slider("Контакты и реквизиты", 0.0, 1.0, 0.10, 0.05)

        weights = ScoringWeights(
            relevance=w_rel,
            commercial=w_com,
            compliance=w_cmp,
            logistics=w_log,
            contacts=w_cnt,
        )

        st.divider()
        with st.expander("Настройки внешнего поиска", expanded=False):
            st.caption("Ключи нужны для веб-поиска с моделью и проверки ИНН в ЕГРЮЛ.")
            llm_provider = st.selectbox(
                "LLM-провайдер",
                ["gemini", "groq", "openrouter", "openai"],
                index=0,
                help="Gemini AI Studio поддерживает нативный Google Search Grounding (достаточно 1 ключа).",
            )
            default_llm_env = {
                "gemini": "GEMINI_API_KEY",
                "groq": "GROQ_API_KEY",
                "openrouter": "OPENROUTER_API_KEY",
                "openai": "OPENAI_API_KEY",
            }[llm_provider]
            llm_key = st.text_input(f"{llm_provider.upper()} API Key", value=os.getenv(default_llm_env, ""), type="password")
            exa_key = st.text_input("Exa AI Key ($10/мес бесплатно)", value=os.getenv("EXA_API_KEY", ""), type="password")
            tavily_key = st.text_input("Tavily Key (1 000/мес бесплатно)", value=os.getenv("TAVILY_API_KEY", ""), type="password")
            dadata_key = st.text_input("DaData Key (ЕГРЮЛ по ИНН, 10k/день)", value=os.getenv("DADATA_API_KEY", ""), type="password")

    col1, col2, col3 = st.columns([2.2, 1.7, 1.4])
    with col1:
        product_query = st.text_input(
            "Товар или ключевые слова",
            placeholder="Моцарелла, нори, контейнеры…",
            key="product_query",
        )
    with col2:
        category = st.selectbox("Категория", CATEGORIES, key="product_category")
    with col3:
        region = st.selectbox("Город или регион", REGIONS, key="product_region")

    presets = [
        ("Моцарелла · Екатеринбург", "моцарелла", CATEGORIES[3], "Екатеринбург"),
        ("Суши и WOK · Москва", "суши", CATEGORIES[2], "Москва и МО"),
        ("Упаковка для суши", "суши", CATEGORIES[4], REGIONS[0]),
        ("Кофе · Екатеринбург", "кофе", CATEGORIES[5], "Екатеринбург"),
    ]
    for column, (label, *values) in zip(st.columns(len(presets)), presets):
        column.button(label, on_click=set_search_filters, args=tuple(values), use_container_width=True)
    st.button("Сбросить фильтры поиска", on_click=set_search_filters, args=("", CATEGORIES[0], REGIONS[0]))
    with st.expander("Поиск по открытым сайтам с моделью"):
        if not llm_key:
            st.caption("Для этого режима укажите ключ модели в настройках. Каталог, разбор сайта и поиск по OSM доступны сразу.")
        live_ai_clicked = st.button("Найти в интернете", disabled=not llm_key)

    if live_ai_clicked:
        with st.status("Проверяем открытые источники…", expanded=True) as box:
            try:
                live_res, logs = run_live_supplier_search(
                    product_query=product_query,
                    category=category,
                    region=region,
                    extra_requirements="холодовая цепь" if require_cold_chain else "",
                    llm_provider=llm_provider,
                    api_key=llm_key,
                    exa_api_key=exa_key,
                    tavily_api_key=tavily_key,
                )
                for line in logs:
                    st.write("• " + line)
                if live_res:
                    st.session_state.custom_suppliers = live_res + st.session_state.custom_suppliers
                    box.update(label=f"Добавлено поставщиков: {len(live_res)}", state="complete")
                else:
                    box.update(label="Поставщики не найдены", state="complete")
            except Exception as exc:
                st.error(f"Поиск завершился с ошибкой: {exc}")
                box.update(label="Поиск недоступен", state="error")

    combined_pool = apply_user_edits(st.session_state.custom_suppliers + st.session_state.suppliers_pool)
    filtered = filter_suppliers(
        combined_pool,
        category=category,
        region=region,
        query=product_query,
        require_cold_chain=require_cold_chain,
        only_with_certs=only_with_certs,
    )

    ranked: List[ScoredSupplier] = rank_suppliers(
        filtered,
        query=product_query,
        category=category,
        target_region=region,
        max_moq_rub=max_moq if max_moq > 0 else None,
        require_certs=require_certs,
        require_cold_chain=require_cold_chain,
        weights=weights,
    )

    tab_cards, tab_url, tab_osm, tab_prices, tab_compare, tab_rfq = st.tabs(
        [
            "Поставщики", "Добавить сайт", "Базы на карте", "Сравнить прайсы", "Сравнить поставщиков", "Запрос КП",
        ]
    )

    with tab_cards:
        if not ranked:
            st.info("По этим условиям поставщиков пока нет. Измените товар или регион либо добавьте сайт поставщика.")
        else:
            with st.container(border=True):
                st.subheader("С кем связаться")
                st.markdown(build_executive_recommendation(ranked))
            st.caption(f"В выдаче: {len(ranked)} · Оценка учитывает известные условия · Покрытие показывает полноту данных")
        for item in ranked:
            s = item.supplier
            with st.container(border=True):
                head_l, head_m, head_r = st.columns([3.4, 1.0, 1.0])
                with head_l:
                    origin_tag = ORIGIN_LABELS.get(s.data_origin, s.data_origin)
                    inn_tag = f" • ИНН `{s.inn}`" if s.inn else ""
                    st.subheader(s.name)
                    st.markdown(render_badge(item.tier, item.tier_color), unsafe_allow_html=True)
                    st.caption(
                        f"{s.supplier_type} • {s.category}{inn_tag} • 📍 {s.city} • _{origin_tag}_"
                    )
                with head_m:
                    st.metric("Оценка", f"{item.total_score}/100")
                with head_r:
                    st.metric("Покрытие данных", f"{item.data_coverage_pct}%")

                if s.summary:
                    st.write(s.summary)

                if s.dadata:
                    st.success(
                        f"🏛 ЕГРЮЛ (DaData): **{s.dadata.legal_name}** • Статус: **{s.dadata.status}** "
                        f"• ОГРН: `{s.dadata.ogrn or '—'}` • ОКВЭД: `{s.dadata.okved or '—'}` • Год рег.: `{s.dadata.reg_year or '—'}`"
                    )

                c1, c2, c3 = st.columns(3)
                with c1:
                    st.markdown("**Коммерческие условия**")
                    st.write(f"• **Минимальный заказ:** {s.moq_text or 'Уточнить'}")
                    st.write(f"• **Цена:** {s.price_range or 'По запросу'}")
                    st.write(f"• **Оплата:** {s.payment_terms or 'Уточнить'}")
                with c2:
                    st.markdown("**Логистика и документы**")
                    st.write(f"• **Доставка:** {s.delivery_terms or 'Уточнить'}")
                    if s.regions_served:
                        st.caption("Регионы: " + ", ".join(s.regions_served))
                    cold_lbl = (
                        "Не требуется (упаковка)"
                        if is_packaging_category(s.category)
                        else ("Да" if s.has_cold_chain else "Уточнить")
                    )
                    st.write(f"• **Холодовая цепь:** {cold_lbl}")
                    certs_str = ", ".join(s.certificates) if s.certificates else "Не указаны (уточнить)"
                    st.write(f"• **Документы:** {certs_str}")
                with c3:
                    st.markdown("**Контакты и источник**")
                    st.write(f"• **Телефон:** {s.contacts.phone or 'Через сайт / ЛК'}")
                    st.write(f"• **Email:** {s.contacts.email or 'Через форму на сайте'}")
                    if s.contacts.messenger:
                        st.write(f"• **Канал:** {s.contacts.messenger}")
                    if s.contacts.website and s.contacts.website.startswith(("https://", "http://")):
                        st.link_button("Сайт поставщика", s.contacts.website)
                    if s.contacts.source_url and s.contacts.source_url.startswith(("https://", "http://")):
                        st.link_button("Первоисточник", s.contacts.source_url, help=s.contacts.source_name)
                    for label, url in s.sources.items():
                        st.link_button(label, url)

                with st.expander("🔍 Разбор скора, ЕГРЮЛ, плюсы/риски и личные заметки"):
                    b_cols = st.columns(5)
                    for col, (k, v) in zip(b_cols, item.breakdown.items()):
                        col.metric(k, f"{v}/100" if v is not None else "н/д (не штрафуется)")

                    st.caption(
                        f"Оценено критериев: {item.evaluated_criteria_count}/{item.total_criteria_count} • "
                        f"Регламент для категории: {', '.join(item.expected_compliance)}"
                    )

                    if s.inn:
                        if st.button(f"🏛 Проверить ИНН {s.inn} в ЕГРЮЛ (DaData)", key=f"dadata_btn_{s.id}"):
                            chk, msg = verify_inn_dadata(s.inn, api_key=dadata_key)
                            if chk:
                                st.session_state.dadata_store[s.id] = chk
                                st.rerun()
                            else:
                                st.info(msg)

                    pr_col, rk_col = st.columns(2)
                    with pr_col:
                        st.markdown("**Плюсы:**")
                        for p in (s.pros or ["Нет явных отметок"]):
                            st.write(f"✅ {p}")
                    with rk_col:
                        st.markdown("**Риски и что уточнить:**")
                        risks_all = list(s.risks) + [f"Уточнить: {m}" for m in item.missing_fields]
                        for r in (risks_all or ["Критичных пробелов не выявлено"]):
                            st.write(f"⚠️ {r}")

                    st.divider()
                    st_col, note_col = st.columns([1.2, 2.8])
                    with st_col:
                        curr_idx = STATUS_OPTIONS.index(s.status) if s.status in STATUS_OPTIONS else 0
                        status_key = f"status_{s.id}"
                        st.selectbox(
                            "Статус работы", STATUS_OPTIONS, index=curr_idx, key=status_key,
                            on_change=save_supplier_edit, args=("status_store", s.id, status_key),
                        )
                    with note_col:
                        note_key = f"note_{s.id}"
                        st.text_area(
                            "Заметки закупщика",
                            value=s.user_notes,
                            placeholder="Например: запросили прайс на моцареллу и доставку 3 раза в неделю...",
                            key=note_key,
                            height=80,
                            on_change=save_supplier_edit,
                            args=("notes_store", s.id, note_key),
                        )

    with tab_url:
        st.subheader("Добавить поставщика с сайта")
        st.write("Укажите ссылку на страницу компании или её контакты. Найденные данные появятся в карточке вместе со ссылкой на источник.")
        u_col1, u_col2, u_col3 = st.columns([2.5, 1.3, 1.2])
        with u_col1:
            input_url = st.text_input("URL сайта поставщика", placeholder="https://example-horeca.ru/contacts")
        with u_col2:
            url_cat = st.selectbox("Категория (опционально)", CATEGORIES, index=0, key="url_cat")
        with u_col3:
            url_reg = st.selectbox("Регион", REGIONS, index=0, key="url_reg")

        if st.button("🔎 Разобрать сайт и добавить в шорт-лист", type="primary"):
            if not input_url.strip():
                st.warning("Введите URL сайта.")
            else:
                with st.status("🌐 Парсинг сайта без API-ключей...", expanded=True) as status_box:
                    prof, logs = fetch_and_parse_supplier_url(input_url, category_hint=url_cat, region_hint=url_reg)
                    for line in logs:
                        st.write("• " + line)
                    if prof:
                        st.session_state.custom_suppliers.insert(0, prof)
                        status_box.update(label=f"✅ Поставщик «{prof.name}» добавлен в шорт-лист!", state="complete")
                        st.success("Перейдите на вкладку «📋 Карточки и заметки» или «✉️ Запрос КП (RFQ)», чтобы увидеть оценку и сгенерировать письмо.")
                    else:
                        status_box.update(label="⚠️ Не удалось прочитать сайт", state="error")

    with tab_osm:
        st.subheader("Оптовые базы и склады")
        st.write("Найдите точки в OpenStreetMap и добавьте подходящие в список поставщиков.")
        o_col1, o_col2, o_col3 = st.columns([1.6, 1.8, 1.2])
        with o_col1:
            osm_city = st.selectbox("Город для гео-поиска", list(CITY_COORDS.keys()), index=0)
        with o_col2:
            osm_filter = st.text_input("Фильтр по названию/профилю (опционально)", placeholder="Например: мясо, рыба, овощи, кофе, упаковка...")
        with o_col3:
            st.write("")
            st.write("")
            osm_clicked = st.button("🗺️ Найти базы на карте", type="primary", use_container_width=True)

        if osm_clicked:
            with st.status(f"🌍 Запрос к OpenStreetMap для «{osm_city}»...", expanded=True) as box:
                osm_profiles, osm_logs = search_osm_food_wholesalers(
                    city=osm_city, category_hint=category, filter_text=osm_filter
                )
                for line in osm_logs:
                    st.write("• " + line)
                st.session_state.osm_results = osm_profiles
                if osm_profiles:
                    box.update(label=f"✅ Найдено оптовых точек: {len(osm_profiles)}", state="complete")
                else:
                    box.update(label="⚠️ Точки не найдены или сервер Overpass занят", state="error")

        if st.session_state.osm_results:
            st.markdown(f"**Найдено на карте ({len(st.session_state.osm_results)}):**")
            for idx, op in enumerate(st.session_state.osm_results):
                with st.container(border=True):
                    oc1, oc2 = st.columns([3.2, 1.4])
                    with oc1:
                        st.markdown(f"**{op.name}** — _{op.city}_")
                        st.write(op.summary)
                        st.caption(
                            f"Тел.: {op.contacts.phone or '—'} • Сайт: {op.contacts.website or '—'} • "
                            f"[Открыть на карте OSM]({op.contacts.source_url})"
                        )
                    with oc2:
                        if st.button("➕ В шорт-лист", key=f"add_osm_{idx}", use_container_width=True):
                            st.session_state.custom_suppliers.insert(0, op)
                            st.toast(f"«{op.name}» добавлен в шорт-лист!")
                        if op.contacts.website:
                            if st.button("🔍 Обогатить сайт", key=f"enrich_osm_{idx}", use_container_width=True):
                                enriched, _ = fetch_and_parse_supplier_url(op.contacts.website, region_hint=op.city)
                                if enriched:
                                    enriched.name = op.name
                                    st.session_state.custom_suppliers.insert(0, enriched)
                                    st.toast(f"«{op.name}» обогащён с сайта и добавлен!")
                                else:
                                    st.warning("Сайт не отдал контент — добавьте базовую карточку кнопкой выше.")

    with tab_prices:
        st.subheader("Стоимость корзины с доставкой")
        st.write(
            "Загрузите прайсы двух и более поставщиков в XLSX или CSV. Обязательные колонки — «Товар» и «Цена». "
            "Укажите одинаковые названия, объёмы и единицы измерения для сопоставимых товаров. «Доставка» — стоимость одной отгрузки всей части заказа у поставщика."
        )

        pc1, pc2 = st.columns([2.4, 1.2])
        with pc1:
            uploaded_files = st.file_uploader(
                "Загрузите файлы КП / прайс-листов (.xlsx, .csv)",
                type=["xlsx", "csv"],
                accept_multiple_files=True,
            )
        with pc2:
            st.write("")
            st.write("")
            if st.button("📊 Загрузить пример КП (для теста)", use_container_width=True):
                st.session_state.quotes_df = get_sample_quotes_df()

        quotes = st.session_state.quotes_df
        if uploaded_files:
            frames = []
            for uf in uploaded_files:
                try:
                    default_name = os.path.splitext(uf.name)[0]
                    frames.append(read_uploaded_quote(uf.getvalue(), uf.name, default_supplier_name=default_name))
                except Exception as exc:
                    st.error(str(exc))
            quotes = pd.concat(frames, ignore_index=True) if len(frames) == len(uploaded_files) else None

        quote_result = None
        if quotes is not None:
            try:
                quote_result = compare_quotes(quotes)
            except ValueError as exc:
                st.warning(str(exc))

        if quote_result:
            sku_comp, sup_totals, q_summary = quote_result
            st.info(q_summary["recommend_strategy"])
            qm1, qm2, qm3 = st.columns(3)
            single, split, savings = (q_summary[key] for key in ("best_single_total", "split_total", "savings_if_split"))
            qm1.metric("Вся корзина у одного", f"{single:,.2f} ₽" if single is not None else "—")
            qm2.metric("Разделённый заказ", f"{split:,.2f} ₽" if split is not None else "—")
            qm3.metric("Экономия при разделении", f"{savings:,.2f} ₽" if savings is not None else "—")

            st.markdown("**Итог по поставщикам (товар + доставка):**")
            st.dataframe(sup_totals, use_container_width=True, hide_index=True)
            st.markdown("**Сравнение по каждой позиции:**")
            st.dataframe(sku_comp, use_container_width=True, hide_index=True)

    with tab_compare:
        if not ranked:
            st.info("Нет поставщиков для сравнения.")
        else:
            st.subheader("Сравнение поставщиков")
            names_map = {f"{r.supplier.name} (скор {r.total_score}, покрытие {r.data_coverage_pct}%)": r for r in ranked}
            default_sel = list(names_map.keys())[:2]
            selected_labels = st.multiselect(
                "Выберите 2–4 поставщиков",
                options=list(names_map.keys()),
                default=default_sel,
                max_selections=4,
            )
            if len(selected_labels) >= 2:
                sel_items = [names_map[lbl] for lbl in selected_labels]
                rows = {
                    "Справедливый скор": [f"{r.total_score}/100 ({r.tier})" for r in sel_items],
                    "Покрытие данных": [f"{r.data_coverage_pct}%" for r in sel_items],
                    "ИНН": [r.supplier.inn or "—" for r in sel_items],
                    "Тип": [r.supplier.supplier_type for r in sel_items],
                    "Регионы": [", ".join(r.supplier.regions_served[:5]) for r in sel_items],
                    "MOQ": [r.supplier.moq_text or "Уточнить" for r in sel_items],
                    "Цена": [r.supplier.price_range or "По запросу" for r in sel_items],
                    "Документы": [", ".join(r.supplier.certificates) if r.supplier.certificates else "Уточнить" for r in sel_items],
                    "Доставка": [r.supplier.delivery_terms or "Уточнить" for r in sel_items],
                    "Источники": [r.supplier.contacts.source_url or "—" for r in sel_items],
                    "Контакты": [
                        " / ".join(filter(None, [r.supplier.contacts.phone, r.supplier.contacts.email, r.supplier.contacts.website]))
                        for r in sel_items
                    ],
                    "Заметки": [r.supplier.user_notes or "—" for r in sel_items],
                }
                st.table(pd.DataFrame(rows, index=[r.supplier.name for r in sel_items]).T)
            else:
                st.info("Выберите хотя бы двух поставщиков. При необходимости расширьте фильтры поиска.")

            st.divider()
            st.subheader("📊 Сводная таблица и экспорт")
            df = scored_to_dataframe(ranked)
            st.dataframe(df, use_container_width=True, hide_index=True)

            dl1, dl2, _ = st.columns([1.2, 1.2, 3.0])
            with dl1:
                st.download_button(
                    "📥 Скачать Excel (.xlsx)",
                    data=export_excel_bytes(ranked),
                    file_name="food_suppliers_shortlist.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                )
            with dl2:
                st.download_button(
                    "📥 Скачать CSV (.csv)",
                    data=export_csv_bytes(ranked),
                    file_name="food_suppliers_shortlist.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

    with tab_rfq:
        if not ranked:
            st.info("Выберите хотя бы одного поставщика для генерации запроса КП.")
        else:
            st.caption(
                "Генератор автоматически добавляет вопросы по недостающим полям выбранного поставщика и подстраивает требования документов под категорию (ТР ТС 021/2011 vs ТР ТС 005/2011)."
            )
            rfq_col1, rfq_col2, rfq_col3 = st.columns([2, 1.3, 1.7])
            with rfq_col1:
                rfq_options = [f"{r.supplier.name} ({r.total_score}/100)" for r in ranked]
                target_label = st.selectbox("Поставщик", options=rfq_options)
                selected_rfq = next(r for r in ranked if f"{r.supplier.name} ({r.total_score}/100)" == target_label)
            with rfq_col2:
                channel = st.radio("Канал", ["Email", "Telegram / WhatsApp"], horizontal=True)
            with rfq_col3:
                buyer_company = st.text_input("Подпись / компания", value="Команда закупок")

            volume_hint = st.text_input(
                "Ожидаемый объём закупок",
                value="регулярные поставки 2–4 раза в неделю, начинаем с тестовой партии",
            )

            msg = generate_rfq_message(
                scored=selected_rfq,
                product_query=product_query,
                target_region=region,
                volume_hint=volume_hint,
                channel=channel,
                buyer_company=buyer_company,
            )
            st.text_area("Готовое сообщение (можно отредактировать и скопировать)", value=msg, height=270)

            hints = []
            if selected_rfq.supplier.contacts.email:
                hints.append(f"Email: `{selected_rfq.supplier.contacts.email}`")
            if selected_rfq.supplier.contacts.phone:
                hints.append(f"Тел.: `{selected_rfq.supplier.contacts.phone}`")
            if selected_rfq.supplier.contacts.website:
                hints.append(f"Сайт: {selected_rfq.supplier.contacts.website}")
            if hints:
                st.markdown("**Куда отправить:** " + " • ".join(hints))


if __name__ == "__main__":
    main()
