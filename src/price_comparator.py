from __future__ import annotations

import csv
import io
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from itertools import combinations, product
from math import isfinite, prod
from typing import Dict, List, Optional, Tuple
import pandas as pd


MAX_EXACT_SUPPLIERS = 10
MAX_ORDER_ASSIGNMENTS = 20_000
PACK_STEP = "Кратность"
ORDER_MINIMUM = "Минимум заказа"
FREE_SHIPPING = "Бесплатная доставка от"
ORDER_COLUMNS = (PACK_STEP, ORDER_MINIMUM, FREE_SHIPPING)


COLUMN_ALIASES = {
    "sku": ("товар", "наименование", "позиция", "продукт", "sku", "name", "item"),
    "supplier": ("поставщик", "компания", "supplier", "vendor"),
    "unit": ("ед", "ед. изм", "единица", "unit"),
    "price": ("цена", "цена за ед", "цена, руб", "цена, ₽", "цена (₽)", "прайс", "стоимость", "price"),
    "qty": ("кол-во", "количество", "объём", "объем", "заказ", "qty", "quantity"),
    "delivery": ("доставка", "логистика", "delivery", "shipping"),
}


def get_sample_quotes_df() -> pd.DataFrame:
    '''Демонстрационная таблица прайсов (КП) для мгновенной проверки калькулятора без загрузки файлов.'''
    return pd.DataFrame(
        [
            {"Товар": "Моцарелла для пиццы 45% (1 кг)", "Поставщик": "Поставщик A (КП пример)", "Ед. изм.": "кг", "Цена": 640, "Кол-во": 40, "Доставка": 0},
            {"Товар": "Моцарелла для пиццы 45% (1 кг)", "Поставщик": "Поставщик B (КП пример)", "Ед. изм.": "кг", "Цена": 605, "Кол-во": 40, "Доставка": 2200},
            {"Товар": "Моцарелла для пиццы 45% (1 кг)", "Поставщик": "Поставщик C (КП пример)", "Ед. изм.": "кг", "Цена": 625, "Кол-во": 40, "Доставка": 900},
            {"Товар": "Творожный сыр Cremette (2 кг)", "Поставщик": "Поставщик A (КП пример)", "Ед. изм.": "уп", "Цена": 1390, "Кол-во": 20, "Доставка": 0},
            {"Товар": "Творожный сыр Cremette (2 кг)", "Поставщик": "Поставщик B (КП пример)", "Ед. изм.": "уп", "Цена": 1320, "Кол-во": 20, "Доставка": 2200},
            {"Товар": "Творожный сыр Cremette (2 кг)", "Поставщик": "Поставщик C (КП пример)", "Ед. изм.": "уп", "Цена": 1410, "Кол-во": 20, "Доставка": 900},
            {"Товар": "Крафт-контейнер для суши 750 мл", "Поставщик": "Поставщик A (КП пример)", "Ед. изм.": "шт", "Цена": 8.8, "Кол-во": 1000, "Доставка": 0},
            {"Товар": "Крафт-контейнер для суши 750 мл", "Поставщик": "Поставщик B (КП пример)", "Ед. изм.": "шт", "Цена": 9.8, "Кол-во": 1000, "Доставка": 2200},
            {"Товар": "Крафт-контейнер для суши 750 мл", "Поставщик": "Поставщик C (КП пример)", "Ед. изм.": "шт", "Цена": 10.4, "Кол-во": 1000, "Доставка": 900},
            {"Товар": "Рис для суши (мешок 25 кг)", "Поставщик": "Поставщик A (КП пример)", "Ед. изм.": "мешок", "Цена": 3950, "Кол-во": 4, "Доставка": 0},
            {"Товар": "Рис для суши (мешок 25 кг)", "Поставщик": "Поставщик B (КП пример)", "Ед. изм.": "мешок", "Цена": 3800, "Кол-во": 4, "Доставка": 2200},
            {"Товар": "Рис для суши (мешок 25 кг)", "Поставщик": "Поставщик C (КП пример)", "Ед. изм.": "мешок", "Цена": 3890, "Кол-во": 4, "Доставка": 900},
        ]
    )


def get_packaging_example() -> tuple[pd.DataFrame, dict[str, tuple[str, float]]]:
    box = "Коробка для пиццы 300 × 300 × 40 мм"
    liner = "Вкладыш для коробки"
    quotes = pd.DataFrame([
        (box, "Пример А", "шт", 22, 1000, 0), (liner, "Пример А", "шт", 2, 1000, 0),
        (box, "Пример Б", "шт", 18, None, 100), (liner, "Пример Б", "уп", 1, 1000, 100),
        ("Коробка для пиццы 330 мм", "Пример Б", "шт", 15, 1000, 100),
        (box, "Пример В", "шт", 18, 1000, None), (liner, "Пример В", "шт", 1.5, 1000, None),
    ], columns=["Товар", "Поставщик", "Ед. изм.", "Цена", "Кол-во", "Доставка"])
    return quotes, {box: ("шт", 1000), liner: ("шт", 1000)}


def get_order_terms_example() -> tuple[pd.DataFrame, dict[str, tuple[str, float]]]:
    cheese, rice, kit = "Сыр", "Рис", "Комплект упаковки"
    quotes = pd.DataFrame([
        (cheese, "Пример А", "кг", 540, 2, 10_000, 1_000, 40_000),
        (rice, "Пример А", "кг", 120, 5, 10_000, 1_000, 40_000),
        (kit, "Пример А", "шт", 20, 100, 10_000, 1_000, 40_000),
        (cheese, "Пример Б", "кг", 490, 2, 18_000, 1_500, 30_000),
        (rice, "Пример Б", "кг", 140, 5, 18_000, 1_500, 30_000),
        (kit, "Пример Б", "шт", 22, 100, 18_000, 1_500, 30_000),
        (rice, "Пример В", "кг", 100, 25, 24_000, 1_500, 30_000),
        (kit, "Пример В", "шт", 17.19, 420, 24_000, 1_500, 30_000),
    ], columns=["Товар", "Поставщик", "Ед. изм.", "Цена", PACK_STEP, ORDER_MINIMUM, "Доставка", FREE_SHIPPING])
    return quotes.assign(**{"Кол-во": float("nan")}), {cheese: ("кг", 40), rice: ("кг", 50), kit: ("шт", 1000)}


def _match_column(columns: List[str], key: str) -> Optional[str]:
    aliases = COLUMN_ALIASES[key]
    by_label = {str(col).strip().casefold().rstrip("."): col for col in columns}
    exact = next((by_label[alias] for alias in aliases if alias in by_label), None)
    if exact is not None:
        return exact
    return next(
        (col for label, col in by_label.items() if any(label.startswith((alias + " ", alias + ",", alias + "(")) for alias in aliases)),
        None,
    )


def _read_number(series: pd.Series) -> pd.Series:
    normalized = series.astype("string").str.replace(r"(?i)\s|₽|руб\.?", "", regex=True)
    return pd.to_numeric(normalized.str.replace(",", ".", regex=False), errors="coerce")


def read_uploaded_quote(file_bytes: bytes, filename: str, default_supplier_name: str, *, buyer_basket: bool = False) -> pd.DataFrame:
    '''Читает .xlsx или .csv прайс-лист и нормализует колонки в единый формат.'''
    if filename.lower().endswith(".csv"):
        try:
            df = pd.read_csv(io.BytesIO(file_bytes), sep=None, engine="python", encoding="utf-8-sig")
        except Exception:
            df = pd.read_csv(io.BytesIO(file_bytes), sep=";", encoding="cp1251")
    else:
        df = pd.read_excel(io.BytesIO(file_bytes))

    df = df.dropna(how="all")
    cols = list(df.columns)
    sku_col = _match_column(cols, "sku")
    price_col = _match_column(cols, "price")
    if not sku_col or not price_col:
        raise ValueError(
            f"В файле «{filename}» не найдены обязательные колонки «Товар» и «Цена». "
            f"Найдены колонки: {', '.join(map(str, cols))}"
        )

    sup_col = _match_column(cols, "supplier")
    unit_col = _match_column(cols, "unit")
    qty_col = _match_column(cols, "qty")
    dlv_col = _match_column(cols, "delivery")

    out = pd.DataFrame()
    out["Товар"] = df[sku_col].astype("string").str.strip()
    out["Поставщик"] = df[sup_col].astype("string").str.strip() if sup_col else default_supplier_name
    out["Ед. изм."] = df[unit_col].astype("string").str.strip() if unit_col else ("" if buyer_basket else "ед.")
    out["Цена"] = _read_number(df[price_col])
    quantity = df[qty_col] if qty_col else pd.Series(index=df.index, dtype="float64")
    out["Кол-во"] = _read_number(quantity if buyer_basket else quantity.fillna(1.0))
    out["Доставка"] = _read_number(df[dlv_col]) if dlv_col else float("nan")
    labels = {str(col).strip().casefold(): col for col in cols}
    for label in ORDER_COLUMNS:
        column = next((labels[key] for key in (label.casefold(), label.casefold() + " (₽)") if key in labels), None)
        if column is None:
            continue
        out[label] = _read_number(df[column])
        if (df[column].notna() & out[label].isna()).any():
            raise ValueError(f"В колонке «{label}» есть некорректное число.")
    invalid_delivery = dlv_col is not None and (df[dlv_col].notna() & out["Доставка"].isna()).any()
    invalid_quantity = (quantity.notna() & out["Кол-во"].isna()).any()
    invalid_price = (df[price_col].notna() & out["Цена"].isna()).any()
    required = ["Товар", "Поставщик"] if buyer_basket else ["Товар", "Поставщик", "Цена", "Ед. изм.", "Кол-во"]
    if out.empty or out[required].isna().any().any() or out[required].eq("").any().any() or invalid_delivery or invalid_quantity or invalid_price:
        raise ValueError(f"В файле «{filename}» нет позиций или есть строки с пустым товаром, ценой или некорректным числом.")
    return out.reset_index(drop=True)


def has_order_terms(df: pd.DataFrame) -> bool:
    return any(label in df and df[label].notna().any() for label in ORDER_COLUMNS)


def _rounded_quantity(qty: float, step: float | None) -> Decimal:
    quantity = Decimal(str(qty))
    if pd.isna(step):
        return quantity
    increment = Decimal(str(step))
    if not increment.is_finite() or increment <= 0:
        raise ValueError("Кратность должна быть положительным числом.")
    return (quantity / increment).to_integral_value(rounding=ROUND_CEILING) * increment


def read_buyer_basket(text: str) -> dict[str, tuple[str, float]]:
    text = text.strip().lstrip("\ufeff")
    if not text.strip():
        raise ValueError("Добавьте хотя бы одну позицию в корзину.")
    delimiter = "\t" if "\t" in text.splitlines()[0] else ";"
    basket = {}
    names = set()
    try:
        rows = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
        for number, row in enumerate(rows, start=1):
            fields = [" ".join(field.split()) for field in row]
            if not any(fields) or (number == 1 and [field.casefold() for field in fields] == ["товар", "ед. изм.", "кол-во"]):
                continue
            try:
                name, unit, quantity = fields
                qty = float(quantity.replace(" ", "").replace(",", "."))
                if not name or not unit or not isfinite(qty) or qty <= 0:
                    raise ValueError
            except ValueError:
                raise ValueError(f"Строка {number} корзины: укажите товар, единицу и количество больше нуля.") from None
            if name.casefold() in names:
                raise ValueError(f"Строка {number} корзины: товар «{name}» указан повторно.")
            names.add(name.casefold())
            basket[name] = (unit, qty)
    except csv.Error:
        raise ValueError("Не удалось разобрать строки корзины. Используйте табуляцию или точку с запятой.") from None
    if not 1 <= len(basket) <= 100:
        raise ValueError("Добавьте от 1 до 100 позиций в корзину.")
    return basket


def scope_quotes(df: pd.DataFrame, basket: dict[str, tuple[str, float]]) -> tuple[pd.DataFrame, dict]:
    if has_order_terms(df):
        df = df.copy()
        for label in ("Доставка", ORDER_MINIMUM, FREE_SHIPPING):
            if label not in df:
                continue
            for supplier, group in df.groupby("Поставщик"):
                values = group[label].dropna().unique()
                if len(values) > 1:
                    raise ValueError(f"У «{supplier}» в колонке «{label}» разные значения. Укажите одно условие на заказ.")
                if len(values):
                    df.loc[group.index, label] = values[0]
    names = {sku.casefold(): sku for sku in basket}
    accepted = []
    conflicts = []
    excluded = 0
    priced = 0
    for row in df.to_dict("records"):
        sku = names.get(" ".join(row["Товар"].split()).casefold())
        if sku is None:
            excluded += 1
            continue
        unit, qty = basket[sku]
        offered_unit = "" if pd.isna(row["Ед. изм."]) else row["Ед. изм."].strip()
        offered_qty = row["Кол-во"]
        if pd.isna(row["Цена"]):
            reason = "Цена в КП отсутствует."
        elif offered_unit.casefold() != unit.casefold():
            reason = f"Ед. изм. в КП: {offered_unit or 'нет данных'}. В корзине: {unit}."
        elif pd.notna(offered_qty) and Decimal(str(offered_qty)) != (needed := _rounded_quantity(qty, row.get(PACK_STEP))):
            reason = f"Объём в КП: {offered_qty:g}. Требуется заказать: {needed:g}."
        else:
            priced += int(pd.isna(offered_qty))
            accepted.append(dict(row, **{"Товар": sku, "Ед. изм.": unit, "Кол-во": qty}))
            continue
        conflicts.append({"sku": sku, "supplier": row["Поставщик"], "reason": reason})
    return pd.DataFrame(accepted, columns=df.columns), {
        "outside_basket": excluded, "price_list_lines": priced, "conflict_count": len(conflicts), "conflicts": conflicts[:30],
    }


def _cents(value: Decimal) -> int:
    cents = int((value * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if cents > 90_000_000_000_000:
        raise ValueError("Сумма превышает допустимый размер расчёта.")
    return cents


def _order_terms(group: pd.DataFrame) -> dict:
    terms = {}
    for label in ("Доставка", ORDER_MINIMUM, FREE_SHIPPING):
        values = group[label].dropna().unique() if label in group else []
        if len(values) > 1:
            raise ValueError(f"У «{group['Поставщик'].iloc[0]}» указаны разные значения «{label}».")
        value = values[0] if len(values) else None
        if value is not None and (not isfinite(value) or value < 0):
            raise ValueError(f"В колонке «{label}» есть недопустимое значение.")
        terms[label] = _cents(Decimal(str(value))) if value is not None else None
    return terms


def _delivery_fee(goods: int, terms: dict) -> int | None:
    threshold = terms[FREE_SHIPPING]
    return 0 if threshold is not None and goods >= threshold else terms["Доставка"]


def _order_scenarios(offers_by_sku: list, terms_by_supplier: dict) -> tuple[dict, dict, dict]:
    if prod(map(len, offers_by_sku)) > MAX_ORDER_ASSIGNMENTS:
        raise ValueError(f"Больше {MAX_ORDER_ASSIGNMENTS:,} вариантов распределения. Сократите число позиций или поставщиков.".replace(",", " "))
    best = {}
    conditional = {}
    for assignment in product(*offers_by_sku):
        subtotals = {}
        for line in assignment:
            supplier = line["supplier"]
            subtotals[supplier] = subtotals.get(supplier, 0) + line["cents"]
        if any(goods < (terms_by_supplier[supplier][ORDER_MINIMUM] or 0) for supplier, goods in subtotals.items()):
            continue
        fees = {supplier: _delivery_fee(goods, terms_by_supplier[supplier]) for supplier, goods in subtotals.items()}
        unresolved = [supplier for supplier, fee in fees.items() if fee is None]
        if len(unresolved) > 1:
            continue
        subtotal = sum(subtotals.values()) + sum(fee for fee in fees.values() if fee is not None)
        if unresolved:
            supplier = unresolved[0]
            conditional[supplier] = min(subtotal, conditional.get(supplier, subtotal))
            continue
        kind = "single" if len(subtotals) == 1 else "split"
        if kind not in best or (subtotal, len(subtotals)) < (best[kind][0], len(best[kind][2])):
            best[kind] = (subtotal, assignment, fees)

    def serialize(kind: str) -> dict:
        if kind not in best:
            return {}
        total, lines, fees = best[kind]
        return {
            "total": total / 100,
            "lines": [{**{key: value for key, value in line.items() if key != "cents"}, "goods": line["cents"] / 100} for line in lines],
            "delivery": {supplier: fee / 100 for supplier, fee in fees.items()},
        }

    return serialize("single"), serialize("split"), conditional


def compare_quotes(df: pd.DataFrame, basket: Optional[dict[str, tuple[str, float]]] = None) -> Tuple[pd.DataFrame, pd.DataFrame, Dict]:
    '''
    Сравнивает прайсы нескольких поставщиков с учётом логистики (Landed Cost):
    - sku_comparison: лучший поставщик по каждой позиции и % экономии
    - supplier_totals: полная стоимость корзины при покупке у одного поставщика
    - summary: лучший единый поставщик vs оптимальный сплит + экономия в рублях
    '''
    work = df.copy()
    if basket is None and (work.empty or work["Поставщик"].nunique() < 2):
        raise ValueError("Для сравнения нужны предложения минимум двух поставщиков.")
    for column in ("Цена", "Кол-во", "Доставка"):
        values = work[column].dropna() if column == "Доставка" else work[column]
        if values.isna().any() or not values.map(isfinite).all() or (values < 0).any():
            raise ValueError(f"В колонке «{column}» есть недопустимые значения.")
    if (work["Цена"] == 0).any() or (work["Кол-во"] == 0).any():
        raise ValueError("Цена и количество должны быть больше нуля.")
    if work.duplicated(["Поставщик", "Товар"]).any():
        raise ValueError("У одного поставщика есть две строки для одного товара. Оставьте одну сопоставимую позицию.")
    if (work.groupby("Товар")[["Ед. изм.", "Кол-во"]].nunique() > 1).any().any():
        raise ValueError("Для каждого товара укажите одинаковые единицы измерения и объём во всех предложениях.")
    with_terms = has_order_terms(work)
    if with_terms and basket is None:
        raise ValueError("Для расчёта кратности и условий заказа заполните корзину закупки.")
    work["Сумма товара"] = work["Цена"] * work["Кол-во"]
    order_lines = {}
    if with_terms:
        for row in work.to_dict("records"):
            supplier, sku = row["Поставщик"], row["Товар"]
            demand = row["Кол-во"]
            purchased = _rounded_quantity(demand, row.get(PACK_STEP))
            if purchased > Decimal("1e15"):
                raise ValueError("Количество превышает допустимый размер расчёта.")
            cents = _cents(purchased * Decimal(str(row["Цена"])))
            order_lines[supplier, sku] = {
                "supplier": supplier, "sku": sku, "unit": row["Ед. изм."],
                "demand": demand, "quantity": float(purchased),
                "extra": float(purchased - Decimal(str(demand))), "price": row["Цена"], "cents": cents,
                "step": row[PACK_STEP] if pd.notna(row.get(PACK_STEP)) else None,
                "source": row.get("Файл КП"),
            }

    sup_groups = []
    dlv_map = {}
    delivery_unknown = []
    terms_by_supplier = {}
    order_review = []
    for sup, g in work.groupby("Поставщик"):
        gap = 0
        if with_terms:
            terms = terms_by_supplier[sup] = _order_terms(g)
            goods = sum(order_lines[sup, sku]["cents"] for sku in g["Товар"])
            gap = max(0, (terms[ORDER_MINIMUM] or 0) - goods)
            fee = _delivery_fee(goods, terms)
            goods_sum = goods / 100
            delivery_fee = fee / 100 if fee is not None else None
            order_review.append({
                "supplier": sup, "goods": goods_sum, "gap": gap / 100,
                "minimum": terms[ORDER_MINIMUM] / 100 if terms[ORDER_MINIMUM] is not None else None,
                "free_from": terms[FREE_SHIPPING] / 100 if terms[FREE_SHIPPING] is not None else None,
                "base_fee": terms["Доставка"] / 100 if terms["Доставка"] is not None else None,
            })
        else:
            goods_sum = float(g["Сумма товара"].sum())
            fees = g["Доставка"].dropna().unique()
            if len(fees) > 1:
                raise ValueError(f"У «{sup}» указаны разные суммы доставки. Укажите одну стоимость отгрузки.")
            delivery_fee = round(float(fees[0]), 2) if len(fees) else None
        if delivery_fee is None:
            delivery_unknown.append(sup)
        else:
            dlv_map[sup] = delivery_fee
        sup_groups.append(
            {
                "Поставщик": sup,
                "Позиций в КП": int(g["Товар"].nunique()),
                "Товары (₽)": round(goods_sum, 2),
                "Доставка (₽)": delivery_fee,
                "Итого Landed Cost (₽)": None if delivery_fee is None or gap else round(goods_sum + delivery_fee, 2),
            }
        )
    total_columns = ["Поставщик", "Позиций в КП", "Товары (₽)", "Доставка (₽)", "Итого Landed Cost (₽)"]
    supplier_totals = pd.DataFrame(sup_groups, columns=total_columns).sort_values("Итого Landed Cost (₽)").reset_index(drop=True)

    sku_rows = []
    offers_by_sku = []
    grouped = {sku: group for sku, group in work.groupby("Товар")}
    for sku in basket if basket is not None else grouped:
        if sku not in grouped:
            unit, quantity = basket[sku]
            offers_by_sku.append([])
            sku_rows.append({"Товар": sku, "Ед. изм.": unit, "Кол-во": quantity})
            continue
        g = grouped[sku]
        g_sorted = g.sort_values("Цена")
        best = g_sorted.iloc[0]
        worst = g_sorted.iloc[-1]
        spread_pct = round(((worst["Цена"] - best["Цена"]) / worst["Цена"]) * 100.0, 1) if worst["Цена"] > 0 else 0.0
        if with_terms:
            offers_by_sku.append([order_lines[supplier, sku] for supplier in g_sorted["Поставщик"]])
        else:
            confirmed = g_sorted[g_sorted["Поставщик"].isin(dlv_map)]
            offers_by_sku.append(list(confirmed[["Поставщик", "Сумма товара"]].itertuples(index=False, name=None)))
        sku_rows.append(
            {
                "Товар": sku,
                "Ед. изм.": best["Ед. изм."],
                "Кол-во": best["Кол-во"],
                "Лучший поставщик": best["Поставщик"],
                "Лучшая цена (₽)": round(float(best["Цена"]), 2),
                "Макс. цена среди КП (₽)": round(float(worst["Цена"]), 2),
                "Экономия по позиции (%)": spread_pct,
            }
        )
    sku_comparison = pd.DataFrame(sku_rows)

    all_skus_count = len(sku_rows)
    full_basket_sups = supplier_totals[
        (supplier_totals["Позиций в КП"] == all_skus_count) & supplier_totals["Итого Landed Cost (₽)"].notna()
    ]
    best_single = None if full_basket_sups.empty else full_basket_sups.iloc[0]
    best_single_total = None if best_single is None else float(best_single["Итого Landed Cost (₽)"])
    best_single_name = None if best_single is None else str(best_single["Поставщик"])

    exact = with_terms or len(dlv_map) <= MAX_EXACT_SUPPLIERS
    split_total = None
    split_assignments = []
    if with_terms:
        single_order, split_order, conditional = _order_scenarios(offers_by_sku, terms_by_supplier)
        best_single_total = single_order.get("total")
        best_single_name = next(iter(single_order["delivery"])) if single_order else None
        split_total = split_order.get("total")
        split_assignments = [(line["supplier"], line["goods"]) for line in split_order.get("lines", [])]
    elif exact:
        for size in range(2, len(dlv_map) + 1):
            for group in combinations(dlv_map, size):
                allowed = set(group)
                available = [[offer for offer in offers if offer[0] in allowed] for offers in offers_by_sku]
                if not all(available):
                    continue
                assignments = [options[0] for options in available]
                used = {supplier for supplier, _ in assignments}
                if len(used) < 2:
                    if size != 2 or len(assignments) < 2:
                        continue
                    changes = [
                        (options[1][1] - options[0][1], index)
                        for index, options in enumerate(available) if len(options) > 1
                    ]
                    if not changes:
                        continue
                    _, index = min(changes)
                    assignments[index] = available[index][1]
                    used = allowed
                total = round(float(sum(cost for _, cost in assignments) + sum(dlv_map[supplier] for supplier in used)), 2)
                if split_total is None or total < split_total:
                    split_total, split_assignments = total, assignments
    elif all(offers_by_sku):
        assignments = [offers[0] for offers in offers_by_sku]
        used = {supplier for supplier, _ in assignments}
        if len(used) > 1:
            split_total = round(float(sum(cost for _, cost in assignments) + sum(dlv_map[supplier] for supplier in used)), 2)
            split_assignments = assignments

    sku_comparison["Поставщик в сценарии разделения"] = [s for s, _ in split_assignments] if split_assignments else "—"
    split_count = len({supplier for supplier, _ in split_assignments})
    savings = None if best_single_total is None or split_total is None else round(best_single_total - split_total, 2)
    delivery_benchmark_total = min((total for total in (best_single_total, split_total) if total is not None), default=None)
    delivery_break_even = []
    if delivery_benchmark_total is not None:
        if with_terms:
            delivery_break_even = [
                {"supplier": supplier, "fee_at_parity": (_cents(Decimal(str(delivery_benchmark_total))) - subtotal) / 100}
                for supplier, subtotal in conditional.items()
            ]
        else:
            delivery_break_even = [
                {"supplier": row["Поставщик"], "fee_at_parity": round(delivery_benchmark_total - row["Товары (₽)"], 2)}
                for row in sup_groups
                if row["Доставка (₽)"] is None and row["Позиций в КП"] == all_skus_count
            ]
        delivery_break_even.sort(key=lambda row: row["fee_at_parity"], reverse=True)
    if best_single_name is None and split_total is None:
        recommendation = "Полную стоимость корзины пока подтвердить нельзя. Проверьте покрытие позиций, минимумы заказа и доставку." if with_terms else "Полную стоимость корзины пока подтвердить нельзя. Проверьте покрытие позиций и доставку."
    elif best_single_name is None:
        recommendation = f"Полную корзину закрывает заказ у {split_count} поставщиков с указанной доставкой."
    elif savings is not None and savings > 0:
        recommendation = f"Разделение заказа на {split_count} поставщиков дешевле на {savings:,.2f} ₽ с учётом доставки."
    elif savings == 0:
        recommendation = f"Стоимость одинакова. «{best_single_name}» может закрыть всю корзину одной отгрузкой."
    else:
        recommendation = f"Из рассчитанных вариантов дешевле заказать всю корзину у «{best_single_name}»."
    if not exact:
        recommendation += " Для этого числа поставщиков разделение рассчитано по минимальной цене позиции."
    if delivery_unknown and not with_terms:
        recommendation += f" Уточните стоимость доставки у поставщиков: {', '.join(delivery_unknown)}."

    summary = {
        "best_single_supplier": best_single_name,
        "best_single_total": best_single_total,
        "split_total": split_total,
        "split_suppliers_count": split_count,
        "savings_if_split": savings,
        "delivery_unknown_suppliers": delivery_unknown,
        "delivery_benchmark_total": delivery_benchmark_total,
        "delivery_break_even": delivery_break_even,
        "recommend_strategy": recommendation,
    }
    if with_terms:
        summary["order_terms"] = {
            "single": single_order, "split": split_order, "review": order_review,
            "rounded_offers": [
                {**{key: value for key, value in line.items() if key != "cents"}, "goods": line["cents"] / 100}
                for line in order_lines.values() if line["extra"] > 0
            ],
        }
    return sku_comparison, supplier_totals, summary
