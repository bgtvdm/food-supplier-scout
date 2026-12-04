function loadFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: file.name, data: reader.result.split(",")[1] });
    reader.onerror = () => reject(new Error(`Не удалось прочитать «${file.name}». Выберите файл заново.`));
    reader.readAsDataURL(file);
  });
}

const quoteCost = "Итого Landed Cost (₽)";
const quotePriceFormatter = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 20 });
const quoteSupplierPlural = new Intl.PluralRules("ru-RU");

function formatData(value, missing = unknown) {
  if (value === null || value === undefined) return missing;
  return typeof value === "number" ? quotePriceFormatter.format(value) : value;
}

function downloadFile(file, name) {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function setQuoteFiles(files) {
  state.quoteFiles = [...files];
  $("#upload-selection").hidden = !state.quoteFiles.length;
  $("#file-list").textContent = state.quoteFiles.map((file) => file.name).join(" · ");
  if (state.quoteFiles.length) setMessage("#quote-status");
}

function renderQuote(result, sample) {
  const { summary, totals, items, offers, basket_review: review } = result;
  const orderTerms = summary.order_terms;
  const suppliers = totals.map((record) => record["Поставщик"]);
  const prices = new Map(offers.map(({ sku }) => [sku, new Map()]));
  for (const { sku, supplier, price } of offers) prices.get(sku).set(supplier, price);
  const splitSuppliers = new Set(items.map((item) => item["Поставщик в сценарии разделения"]));
  const splitDelivery = orderTerms
    ? Object.values(orderTerms.split.delivery ?? {}).reduce((sum, fee) => sum + fee, 0)
    : totals.filter((row) => splitSuppliers.has(row["Поставщик"]))
      .reduce((sum, row) => sum + row["Доставка (₽)"], 0);
  const singleDelivery = totals.find((row) => row["Поставщик"] === summary.best_single_supplier)?.["Доставка (₽)"];
  const splitSupplierForm = { one: "поставщик", few: "поставщика", many: "поставщиков" };
  const splitCaption = `${summary.split_suppliers_count} ${splitSupplierForm[quoteSupplierPlural.select(summary.split_suppliers_count)]}`;
  const difference = summary.savings_if_split;
  const sums = [
    ["Вся корзина у одного", summary.best_single_total, summary.best_single_supplier, singleDelivery],
    ["Разделённый заказ", summary.split_total, summary.split_total === null ? "" : splitCaption, summary.split_total === null ? undefined : splitDelivery],
    [difference < 0 ? "Переплата при разделении" : "Экономия при разделении", difference === null ? null : Math.abs(difference), "", undefined],
  ];
  const supplierTotals = totals.map((record) => [
    record["Поставщик"], `${record["Позиций в КП"]}/${items.length}`, record["Товары (₽)"],
    record["Доставка (₽)"], record[quoteCost],
  ]);
  const unitRows = items.map((item) => [
    item["Товар"], item["Кол-во"], item["Ед. изм."],
    ...suppliers.map((supplier) => prices.get(item["Товар"])?.get(supplier) ?? null),
    item["Поставщик в сценарии разделения"] === "—" ? null : item["Поставщик в сценарии разделения"],
  ]);
  const costHeaders = ["Поставщик", "Позиций в КП", "Товары, ₽", "Доставка, ₽", "Итого с доставкой, ₽"];
  const unitHeaders = ["Товар", "Кол-во", "Ед. изм.", ...suppliers, "Поставщик при разделении"];
  const winner = (price, row) => {
    const offered = row.slice(3, -1).filter(Number.isFinite);
    return new Set(offered).size > 1 && price === Math.min(...offered);
  };
  const cell = (value, css = "", missing) => `<td class="${css}${value === null ? " unknown" : ""}">${escapeHtml(formatData(value, missing))}</td>`;
  const table = (title, headers, rows) => `<section class="quote-table"><h2>${title}</h2><div class="table-shell" role="region" aria-label="${title}" tabindex="0"><table class="data-table">
    <thead><tr>${headers.map((header) => `<th scope="col">${escapeHtml(header)}</th>`).join("")}</tr></thead>
    <tbody>${rows.join("")}</tbody></table></div></section>`;
  const costTable = table(orderTerms ? "Суммы при заказе всех доступных позиций" : "Стоимость по поставщикам", costHeaders,
    supplierTotals.map(([name, count, goods, delivery, total]) =>
      `<tr><th scope="row">${escapeHtml(name)}</th>${cell(count, "mono")}${cell(goods, "mono")}${cell(delivery, "mono", "Уточнить")}${cell(total, name === summary.best_single_supplier ? "mono winner" : "mono", orderTerms ? "См. условия заказа" : "Ждём цену доставки")}</tr>`));
  const unitTable = table("Цены по позициям, ₽ за единицу", unitHeaders, unitRows.map((row) =>
    `<tr><th scope="row">${escapeHtml(row[0])}</th>${cell(row[1], "mono")}${cell(row[2])}${row.slice(3, -1).map((price) => cell(price, winner(price, row) ? "mono winner" : "mono", "Нет в прайсе")).join("")}${cell(row.at(-1))}</tr>`));
  const deliveryRows = (summary.delivery_break_even ?? []).map(({ supplier, fee_at_parity: fee }) => {
    const note = fee < 0 ? `Даже с бесплатной доставкой дороже на ${money.format(-fee)}` :
      fee === 0 ? "Бесплатная доставка даст ту же сумму" :
        `Дешевле при доставке меньше ${money.format(fee)}. При ${money.format(fee)} суммы равны.`;
    return [supplier, fee, note];
  });
  const deliveryTitle = deliveryRows.length ? `Порог доставки для полной корзины · ориентир ${money.format(summary.delivery_benchmark_total)}` : "";
  const deliveryTable = deliveryRows.length ? table(deliveryTitle, ["Поставщик", "Условие по доставке"], deliveryRows.map(([name, , note]) =>
    `<tr><th scope="row">${escapeHtml(name)}</th>${cell(note)}</tr>`)) : "";
  const uncovered = items.filter((item) => !prices.has(item["Товар"])).map((item) => item["Товар"]);
  const checks = review ? [
    review.outside_basket && `Строк вне корзины: ${review.outside_basket}.`,
    review.conflict_count && `Исключено из-за цены, единицы или объёма: ${review.conflict_count}.`,
    review.price_list_lines && `Строк по цене за единицу без объёма в КП: ${review.price_list_lines}. Проверьте цену и наличие на нужное количество.`,
    uncovered.length && `Нет сопоставимого КП: ${uncovered.join(", ")}.`,
  ].filter(Boolean) : [];
  const conflictRows = review?.conflicts?.map(({ sku, supplier, reason }) => [sku, supplier, reason]) ?? [];
  const conflictHeaders = ["Товар", "Поставщик", "Расхождение"];
  const conflictTable = conflictRows.length ? table("Что уточнить в КП", conflictHeaders, conflictRows.map(([sku, supplier, reason]) =>
    `<tr><th scope="row">${escapeHtml(sku)}</th>${cell(supplier)}${cell(reason)}</tr>`)) : "";

  const orderTables = [];
  if (orderTerms) {
    checks.push("Каждая позиция закреплена за одним поставщиком. Количество округляется до ближайшей допустимой кратности. Пустые кратность, минимум и порог доставки не задают ограничений. Проверьте НДС, наличие и срок действия КП.");
    const lineHeaders = ["Товар", "Поставщик", "Ед.", "Нужно", "Кратность", "Заказать", "Излишек", "Цена за ед., ₽", "Товары, ₽", "Файл КП"];
    const lineRows = (lines) => lines.map(({ sku, supplier, unit, demand, step, quantity, extra, price, goods, source }) =>
      [sku, supplier, unit, demand, step, quantity, extra, price, goods, source]);
    for (const [title, plan] of [["Вся корзина у одного", orderTerms.single], ["Разделённый заказ", orderTerms.split]]) {
      if (!plan.lines) continue;
      orderTables.push({
        title: `Состав заказа · ${title.toLowerCase()}`,
        headers: lineHeaders,
        rows: lineRows(plan.lines),
      }, {
        title: `Доставка по заказу · ${title.toLowerCase()}`,
        headers: ["Поставщик", "Доставка, ₽"],
        rows: Object.entries(plan.delivery),
      });
    }
    if (orderTerms.rounded_offers.length) orderTables.push({
      title: "Предложения с округлением по кратности",
      headers: lineHeaders,
      rows: lineRows(orderTerms.rounded_offers),
    });
    if (orderTerms.review.length) orderTables.push({
      title: "Условия заказа",
      headers: ["Поставщик", "Доступные товары, ₽", "Минимум заказа, ₽", "До минимума, ₽", "Доставка до порога, ₽", "Бесплатная доставка от, ₽"],
      rows: orderTerms.review.map(({ supplier, goods, minimum, gap, base_fee, free_from }) =>
        [supplier, goods, minimum, minimum === null ? null : gap, base_fee, free_from]),
    });
  }
  const orderDetails = orderTables.map(({ title, headers, rows }) => table(title, headers, rows.map(([first, ...rest]) =>
    `<tr><th scope="row">${escapeHtml(first)}</th>${rest.map((value) => cell(value)).join("")}</tr>`))).join("");

  $("#quote-result").innerHTML = `<div class="quote-summary">${sums.map(([name, value, caption, delivery], index) => {
    const best = value !== null && ((index === 0 && (summary.savings_if_split ?? 0) <= 0) ||
      (index === 1 && (summary.best_single_total === null || summary.savings_if_split > 0)));
    return `<div${best ? ' class="winner"' : ""}><span class="muted">${name}</span><strong>${value === null ? unknown : money.format(value)}</strong>
      ${value !== null && delivery !== undefined ? `<small>${escapeHtml(caption)} · доставка ${money.format(delivery)}</small>` : ""}</div>`;
  }).join("")}</div>${checks.length ? `<ul class="quote-review">${checks.map((check) => `<li>${escapeHtml(check)}</li>`).join("")}</ul>` : ""}${deliveryTable}${orderDetails}${unitTable}${costTable}${conflictTable}`;
  state.quoteResult = { sums, costHeaders, supplierTotals, unitHeaders, unitRows, deliveryTitle, deliveryRows, checks, conflictHeaders, conflictRows, orderTables, sample };
  $("#quote-export").disabled = false;
  setMessage("#quote-status", `${sample ? "Тестовый набор. " : ""}${summary.recommend_strategy}`);
}

async function calculateQuote(sample, scenario = "classic") {
  if (state.quoteRunning) return;
  state.quoteRunning = true;
  const buttons = ["#quote-submit", "#quote-example", "#quote-packaging-example", "#quote-order-terms-example"].map($);
  buttons.forEach((button) => { button.disabled = true; });
  state.quoteResult = null;
  $("#quote-export").disabled = true;
  $("#quote-result").replaceChildren();
  setMessage("#quote-status", "Рассчитываем стоимость корзины…");
  try {
    const chosen = state.quoteFiles;
    if (!sample) {
      if (!chosen.length || chosen.length > 10) throw new Error("Выберите от одного до десяти файлов с предложениями минимум двух поставщиков.");
      if (chosen.reduce((total, file) => total + file.size, 0) > 8 * 1024 * 1024) throw new Error("Суммарный размер превышает 8 МБ. Уменьшите объём файлов и повторите загрузку.");
      if (chosen.some((file) => !/\.(csv|xlsx)$/i.test(file.name))) throw new Error("Формат файла не поддерживается. Сохраните прайс как CSV и загрузите снова.");
      if (state.config?.xlsx === false && chosen.some((file) => /\.xlsx$/i.test(file.name))) {
        throw new Error("Файл XLSX пока не поддерживается напрямую. Сохраните таблицу как CSV в Excel или Google Таблицах и загрузите снова.");
      }
    }
    const basket = sample ? "" : $("#quote-basket").value.trim();
    const result = await request("quotes", { sample, scenario, basket, files: sample ? [] : await Promise.all(chosen.map(loadFile)) });
    renderQuote(result, sample);
  } catch (error) { setMessage("#quote-status", error.message, true); }
  finally {
    state.quoteRunning = false;
    buttons.forEach((button) => { button.disabled = false; });
  }
}

function exportQuote() {
  const { sums, costHeaders, supplierTotals, unitHeaders, unitRows, deliveryTitle, deliveryRows, checks, conflictHeaders, conflictRows, orderTables, sample } = state.quoteResult;
  const rows = [
    ...(sample ? [["Синтетические данные"], []] : []),
    ["Расчёт", "Сумма, ₽", "Поставщик", "Доставка, ₽"], ...sums, [],
    ...[unitHeaders, ...unitRows.map((row) => row.map((value, index) =>
      value ?? (index === row.length - 1 ? unknown : "Нет в прайсе")))], [],
    costHeaders, ...supplierTotals,
  ];
  if (deliveryRows.length) rows.push([], [deliveryTitle], ["Поставщик", "Доставка при равных итогах, ₽", "Условие по доставке"], ...deliveryRows);
  for (const { title, headers, rows: orderRows } of orderTables) rows.push([], [title], headers, ...orderRows);
  if (checks.length) rows.push([], ["Проверка корзины"], ...checks.map((check) => [check]));
  if (conflictRows.length) rows.push([], conflictHeaders, ...conflictRows);
  const csv = rows.map((row) => row.map((value) => {
    if (typeof value === "number") return String(value).replace(".", ",");
    const text = String(value ?? unknown);
    const safeText = /^[\s]*[=+@-]/.test(text) ? "'" + text : text;
    return '"' + safeText.replaceAll('"', '""') + '"';
  }).join(";")).join("\r\n");
  downloadFile(new Blob(["\ufeff", csv], { type: "text/csv;charset=utf-8" }), "quote-calculation.csv");
}
