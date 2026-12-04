const tablet = matchMedia("(max-width: 1199px)");
const unknown = "Нет данных";
const kitMoney = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });
const labels = {
  "Новый": "Кандидат",
  "Отправлен запрос КП": "Запросили КП",
  "Ждём прайс": "Ждём прайс",
  "В шорт-листе": "Шорт-лист",
};
const documents = [
  ["ФГИС Меркурий", /меркурий|фгис/i],
  ["Честный ЗНАК", /честный знак/i],
  ["ЭДО (УПД)", /(?:^|[^а-яё])(?:эдо|упд)(?:$|[^а-яё])/i],
  ["Декларации ЕАЭС", /декларац|тр тс|еаэс/i],
];

function readFacets() {
  const form = $("#search-form").elements;
  return {
    role: form.role.value, status: form.status.value,
    document: form.document.value, tax: form.tax.value, knownMoq: form.known_moq.checked,
  };
}

function updateRoleOptions(candidates) {
  const select = $("#supplier-role");
  const roles = new Set([...select.options].map((option) => option.value));
  for (const { supplier } of candidates) roles.add(supplier.supplier_type);
  const current = select.value;
  select.replaceChildren(new Option("Любая", ""), ...[...roles].filter(Boolean).sort().map((role) => new Option(role)));
  select.value = current;
}

function updateFilterCount() {
  const form = $("#search-form");
  const count = [...form.querySelectorAll("#criteria input, #criteria select")].filter((input) =>
    input.type === "checkbox" ? input.checked !== input.defaultChecked :
      input.tagName === "SELECT" ? Boolean(input.value) : input.value !== input.defaultValue
  ).length;
  $("#filter-count").textContent = count;
  $("#filter-count").hidden = !count;
}

function visibleResults(includeCategory = $("#include-category").checked) {
  const { role, status, document, tax, knownMoq } = state.facets || {};
  const requiredDoc = documents.find(([name]) => name === document)?.[1];
  const items = state.results.filter(({ supplier, tax_terms }) =>
    (!role || supplier.supplier_type === role) && (!status || supplier.status === status) &&
    (!requiredDoc || mentioned(supplier, requiredDoc)) &&
    (!tax || (tax_terms || unknown) === tax) && (!knownMoq || supplier.moq_text)
  );
  const sort = $("#sort").value;
  if (sort === "coverage") items.sort((a, b) => b.data_coverage_pct - a.data_coverage_pct);
  if (sort === "minimum") items.sort((a, b) => (a.supplier.moq_rub_estimate ?? Infinity) - (b.supplier.moq_rub_estimate ?? Infinity));
  const productMatches = items.filter((item) => item.product_match !== "category");
  return !includeCategory && productMatches.length ? productMatches : items;
}

function coverage(item) {
  return `${item.data_coverage_total - item.missing_fields.length}/${item.data_coverage_total}`;
}

function statusLabel(status) {
  return labels[status] || status;
}

function statusTone(status) {
  if (status === "В шорт-листе") return "ok";
  if (status === "Не подходит") return "danger";
  return status === "Новый" ? "" : "info";
}

function mentioned(supplier, pattern) {
  const statements = [...supplier.certificates];
  if (pattern === documents[2][1] && supplier.payment_terms) statements.push(supplier.payment_terms);
  if (pattern === documents[3][1] && supplier.catalog_items?.some((part) => part.declaration_numbers?.length)) {
    statements.push("На странице товара опубликованы номера деклараций ЕАЭС. Применимость нужно проверить.");
  }
  return statements.find((entry) => pattern.test(entry) && !/уточнить|не указан|не подтверж|не найден|не поддерж|без эдо/i.test(entry));
}

function shortMinimum(supplier) {
  const value = supplier.moq_text || "";
  if (/зависит|уточняется/i.test(value)) return "";
  const amount = /(?:от\s+)?\d[\d\s]*(?:[.,]\d+)?\s*(?:₽|руб\.?|кг|шт\.?|транспортн[а-яё]* короб[а-яё]*)/iu.exec(value);
  if (supplier.moq_rub_estimate === 0) return "Без минимума";
  return amount?.[0] || value.split(/[;\n]/, 1)[0];
}

function comparableMinimum(supplier) {
  if (!Number.isFinite(supplier.moq_rub_estimate) || !supplier.moq_text) return null;
  const published = Object.keys(supplier.sources).some((label) => /минимальн|порог/i.test(label));
  const conditional = /зависит|в день|для дистрибуции/i.test(supplier.moq_text);
  return published && !conditional ? supplier.moq_rub_estimate : null;
}

function renderResults(resetScroll = false) {
  const items = visibleResults();
  const region = state.filters.region;
  const allItems = visibleResults(true);
  const hasCategoryLeads = Boolean(state.filters.query) && allItems.some((item) => item.product_match === "category");
  const hasProductMatches = allItems.some((item) => item.product_match !== "category");
  $("#category-controls").hidden = !hasCategoryLeads;
  $("#category-toggle").hidden = !hasProductMatches;
  $("#category-only").hidden = hasProductMatches;
  if (!state.config.web_search) {
    $("#catalog-source-open").textContent = hasCategoryLeads && !hasProductMatches
      ? "Найти точную позицию вне каталога" : "Добавить источник";
  }
  const summary = `${state.filters.by_article ? "Точный артикул или модель" : "В каталоге"}: ${items.length}${region ? ` · ${region}` : ""}`;
  if (!items.some(({ supplier }) => supplier.id === state.active)) state.active = items[0]?.supplier.id ?? null;
  $("#result-count").textContent = summary;
  $("#results-table-shell").hidden = !items.length;
  $("#empty-results").hidden = Boolean(items.length);
  const constraints = [state.filters.query, state.filters.category, region,
    state.facets?.role, state.facets?.status && statusLabel(state.facets.status),
    state.facets?.document, state.facets?.tax && `НДС: ${state.facets.tax}`,
    state.facets?.knownMoq && "известен минимальный заказ",
    state.filters.require_cold_chain && "холодовая цепь",
    state.filters.only_with_certs && "сведения о декларациях или сертификатах",
  ].filter(Boolean);
  $("#empty-context").textContent = `В каталоге нет совпадений по запросу «${constraints.join(" · ")}».`;
  $("#supplier-rows").innerHTML = items.map((item) => {
    const s = item.supplier;
    const id = escapeHtml(s.id);
    const active = s.id === state.active;
    const place = s.city === "Уточнить" ? "" : s.city;
    const delivery = item.delivery_conflicts?.length ? "Порог расходится" : s.sources["Условия доставки"] && s.delivery_terms
      ? "Есть условия" : "Уточнить";
    const sku = (item.matched_items?.length ? item.matched_items : s.catalog_items)?.map((product) => product.model).join(", ");
    const minimum = shortMinimum(s);
    const tone = statusTone(s.status);
    return `<tr data-row="${id}"${active ? ' class="is-active"' : ""}>
      <td class="select-cell"><label class="row-select"><span class="sr-only">В сравнение: ${escapeHtml(s.name)}</span><input type="checkbox" data-select="${id}"></label></td>
      <td><button class="supplier-name" type="button" data-candidate="${id}" aria-pressed="${active}">${escapeHtml(s.name)}</button><span class="supplier-meta">${tone ? `<i class="status-dot ${tone}" title="${escapeHtml(statusLabel(s.status))}"></i>` : ""}${escapeHtml(s.supplier_type)}${sku ? ` · ${escapeHtml(sku)}` : ""}</span></td>
      <td class="place-cell"><span title="${escapeHtml(s.delivery_terms || "")}">${delivery}</span>${place ? `<span class="supplier-meta">${escapeHtml(place)}</span>` : ""}</td>
      <td class="minimum-cell" title="${escapeHtml(s.moq_text || unknown)}"><span class="${/\d/.test(minimum) ? "mono" : minimum ? "" : "unknown"}">${escapeHtml(minimum || unknown)}</span>
      ${minimum && s.moq_text?.includes("в день визита") ? '<small class="supplier-meta">в день визита</small>' : ""}</td>
      <td class="coverage-cell" title="${item.data_coverage_pct}% данных">${coverage(item)}</td>
      <td class="score">${item.total_score}<button type="button" class="score-trigger" data-score="${id}" popovertarget="score-popover" aria-label="Разбор оценки: ${escapeHtml(s.name)}">ⓘ</button></td>
    </tr>`;
  }).join("");
  if (resetScroll) $("#results-table-shell").scrollTop = 0;
  renderSelection();
  renderDetail();
}

function renderSelection() {
  const count = state.selected.size;
  $("#nav-count").textContent = count;
  $("#nav-count").classList.toggle("has-items", Boolean(count));
  $("#selection-bar").hidden = !count;
  $("#selection-count").textContent = `Выбрано: ${count}`;
  $("#compare-shortcut").textContent = `Сравнить (${count})`;
  $("#compare-shortcut").disabled = count < 2;
  for (const checkbox of $$("[data-select]")) {
    checkbox.checked = state.selected.has(checkbox.dataset.select);
    checkbox.disabled = count >= 4 && !checkbox.checked;
  }
  const action = $("#supplier-detail [data-toggle-select]");
  if (action) {
    const selected = state.selected.has(action.dataset.toggleSelect);
    action.textContent = selected ? "В сравнении ✓" : "В сравнение";
    action.setAttribute("aria-pressed", String(selected));
    action.disabled = count >= 4 && !selected;
  }
}

function selectCandidate(id, open = true) {
  state.active = id;
  for (const row of $$("[data-row]")) {
    const active = row.dataset.row === id;
    row.classList.toggle("is-active", active);
    row.querySelector("[data-candidate]").setAttribute("aria-pressed", String(active));
  }
  renderDetail();
  if (open && tablet.matches) {
    $("#detail-dialog").showModal();
    $("#detail-title").focus();
  }
}

function sourceFootprint(supplier, url, title) {
  if (!url) return "";
  try {
    const domain = new URL(url).hostname.replace(/^www\./, "");
    const date = /^(\d{4})-(\d{2})/.exec(supplier.verified_date || "");
    const checked = supplier.verified_date?.slice(0, 10).split("-").reverse().join(".");
    const label = checked && (supplier.data_origin === "public_catalog" || supplier.source_evidence?.[title]) ? `${title || domain} · ${checked}`
      : date ? `${domain} · ${date[2]}.${date[1]}` : domain;
    const link = sourceLink(url, label);
    return link ? `<span class="source-pill" title="${escapeHtml(title || domain)}">${link}</span>` : "";
  } catch { return ""; }
}

function facts(label, content, source = "", numeric = false) {
  return `<div><dt>${label}</dt><dd><span class="${content ? (numeric ? "mono" : "") : "unknown"}">${escapeHtml(content || unknown)}</span>${content && source ? `<br>${source}` : ""}</dd></div>`;
}

function regionalDelivery(supplier) {
  return Object.entries(supplier.source_evidence || {}).filter(([label, excerpt]) =>
    label.startsWith("Доставка: ") && excerpt && supplier.sources[label]);
}

function coldChainLabel(supplier) {
  if (supplier.has_cold_chain === true) return "Есть холодовая цепь";
  if (supplier.has_cold_chain !== false) return "";
  return /упаковк/i.test(supplier.category) ? "Для упаковки не требуется" : "Холодовая цепь отсутствует по данным источника";
}

function sources(supplier) {
  const entries = [[supplier.contacts.source_url || supplier.contacts.website, supplier.contacts.source_name],
    ...Object.entries(supplier.sources).map(([label, url]) => [url, label])];
  return [...new Map(entries.filter(([url, label]) => url
    && (supplier.data_origin !== "public_catalog" || label !== "Минимальный заказ"))).entries()];
}

function contactRows(supplier) {
  const contact = supplier.contacts;
  const lines = [["Телефон", contact.phone], ["Email", contact.email], ["Мессенджер / ЛК", contact.messenger]];
  return lines.filter(([, value]) => value).map(([name, value]) => `<div class="contact-line">
    <span class="muted">${name}</span><span class="mono">${escapeHtml(value)}</span>
    <button type="button" class="text-button copy-contact" data-copy="${escapeHtml(value)}" aria-label="Скопировать ${name.toLowerCase()}">Копировать</button>
  </div>`).join("");
}

function sourcedProducts(item, includeExamples = true) {
  const { supplier } = item;
  const products = item.matched_items?.length ? item.matched_items : includeExamples ? supplier.catalog_items || [] : [];
  return products.map((product) => {
    const price = product.kopecks_per_piece ? `${money.format(product.kopecks_per_piece / 100)}/шт` :
      product.private_price ? "Цена в кабинете производителя" : "Цена не подтверждена";
    const numbers = [price, product.pack_qty && `${product.pack_qty} шт. в упаковке`, product.minimum_qty && `мин. партия ${product.minimum_qty} шт.`].filter(Boolean).join(" · ");
    const details = [product.manufacturer, product.manufacturer_code && `арт. ${product.manufacturer_code}`,
      product.seller_code && `код продавца ${product.seller_code}`].filter(Boolean).join(" · ");
    return `<li><strong>${sourceLink(product.url, product.name) || escapeHtml(product.name)}</strong><small>${escapeHtml(details)}</small>
      <span>${escapeHtml(numbers)}</span></li>`;
  }).join("");
}

function kitParts(supplier) {
  const products = (supplier.catalog_items || []).filter((item) => item.pack_qty && item.minimum_qty && item.kopecks_per_piece);
  const lid = products.find((item) => item.compatible_model && item.compatibility_url);
  const base = lid && products.find((item) => item.model === lid.compatible_model && item.manufacturer === lid.manufacturer);
  return base ? [base, lid] : [];
}

function renderKit(form) {
  const supplier = state.candidates.get(state.active)?.supplier;
  if (!supplier) return;
  const qty = form.elements.quantity.valueAsNumber;
  if (!Number.isInteger(qty) || qty < 1 || qty > 100000) return;
  const parts = kitParts(supplier).map((part) => ({
    ...part, order: Math.ceil(Math.max(qty, part.minimum_qty) / part.pack_qty) * part.pack_qty,
  }));
  const amount = parts.reduce((sum, part) => sum + part.order * part.kopecks_per_piece, 0);
  form.querySelector("output").innerHTML = `<ul class="signal-list">${parts.map((part) =>
    `<li>${escapeHtml(part.model)} · ${formatData(part.order)} шт. · остаток ${formatData(part.order - qty)} шт.</li>`).join("")}</ul>
    <strong>${kitMoney.format(amount / 100)}</strong> до доставки по ценам витрины.`;
}

function renderDetail() {
  const target = $("#supplier-detail");
  const item = state.candidates.get(state.active);
  if (!item) {
    target.innerHTML = "";
    return;
  }
  const supplier = item.supplier;
  const contact = supplier.contacts;
  const id = escapeHtml(supplier.id);
  const linked = sources(supplier);
  const contactSource = sourceFootprint(supplier, contact.source_url, contact.source_name);
  const productEvidence = item.matched_items?.length ? "" : supplier.source_evidence?.["Товар в каталоге"];
  const productSource = supplier.sources["Товар в каталоге"];
  const productPrice = supplier.source_evidence?.["Цена позиции"];
  const minimumEvidence = supplier.sources["Минимальный заказ"];
  const evidence = (pattern) => linked.map(([url, label]) =>
    pattern.test(`${label} ${url}`) ? sourceFootprint(supplier, url, label) : "").find(Boolean) || "";
  const statusOptions = state.config.statuses.map((status) =>
    `<option value="${escapeHtml(status)}" ${status === supplier.status ? "selected" : ""}>${escapeHtml(statusLabel(status))}</option>`).join("");
  const catalog = productEvidence && item.product_match === "catalog" ? "" : sourcedProducts(item);
  const parts = kitParts(supplier);
  const conflicts = item.delivery_conflicts ?? [];
  const declarations = (supplier.catalog_items || []).filter((product) => product.declaration_numbers?.length);
  const pastedMatch = supplier.data_origin === "url_parser" && item.product_match === "catalog";
  const manufacturerCode = item.matched_items?.some((part) => part.manufacturer_code);
  const sellerCode = item.matched_items?.some((part) => part.seller_code);
  const articleFit = manufacturerCode ? "Артикул производителя указан в источнике"
    : sellerCode ? "Совпадение по модели, указан код продавца" : "Совпадение по модели";
  const fit = item.product_match === "article" ? articleFit : item.product_match === "catalog"
    ? (pastedMatch ? "Товар упомянут в добавленном тексте" : "Есть позиции в источнике") : "Совпадение по категории";
  const caution = (supplier.source_stale && "Сведения с предыдущей проверки. Уточните условия у поставщика.")
    || supplier.risks[0] || (item.missing_fields.length
    ? `Уточнить: ${item.missing_fields.slice(0, 2).join(", ")}` : "Проверьте актуальность условий для нужных позиций.");
  const packaging = /упаковк/i.test(supplier.category);
  target.innerHTML = `
    <header class="detail-top">
      <div class="detail-heading"><div><h2 id="detail-title" tabindex="-1">${escapeHtml(supplier.name)}</h2>
      <p class="detail-subtitle">${escapeHtml(supplier.supplier_type)} · ${escapeHtml(supplier.category)}</p></div>
      <button type="button" data-close-detail class="button small detail-close">Закрыть</button></div>
      <div class="detail-actions">
        <button type="button" class="button small primary" data-rfq="${id}">Запрос КП</button>
        <button type="button" class="button small" data-toggle-select="${id}">В сравнение</button>
        <label class="sr-only" for="detail-status">Статус поставщика</label><select id="detail-status" data-status="${id}">${statusOptions}</select>
      </div>
    </header>
    <section class="detail-block"><h2>Контакты</h2>
      <div class="contact-lines">${contactRows(supplier) || `<p class="unknown">${unknown}</p>`}</div>
      <div class="source-list detail-summary">${contactSource}${sourceLink(contact.website, "Сайт поставщика")}</div>
    </section>
    ${catalog ? `<section class="detail-block"><h2>${item.matched_items?.length ? "Позиции по запросу" : "Примеры ассортимента"}</h2><ul class="catalog-products">${catalog}</ul>
      <p class="detail-summary muted">Снимок витрины от ${escapeHtml(supplier.verified_date?.slice(0, 10).split("-").reverse().join(".") || "неизвестной даты")}. Цена и наличие требуют подтверждения.</p>
      ${parts.length ? `<details class="kit-details"><summary>Рассчитать дно и крышку</summary>
        <form id="kit-form"><label class="field">Комплектов нужно<input name="quantity" type="number" min="1" max="100000" step="1" value="1000" required></label>
          <button type="submit" class="button small">Рассчитать</button><output aria-live="polite"></output></form>
        <p class="muted">Расчёт целыми упаковками. ${sourceLink(parts[1].compatibility_url, "Совместимость по данным производителя")}</p>
      </details>` : ""}</section>` : ""}
    <div class="detail-block detail-verdict">
      <h2>${supplier.id === state.firstContact ? "Первый контакт по текущим критериям" : "Сводка для решения"}</h2><dl class="detail-facts">
        ${facts("Товар", fit)}
        ${facts("Коммерческие условия", conflicts.length ? "Уточнить условия доставки" : "Подтвердить КП на нужную партию")}
        ${facts("Полнота карточки", coverage(item), "", true)}
      </dl>
      <p class="detail-summary muted">${escapeHtml(caution)}</p>
    </div>
    ${productEvidence ? `<section class="detail-block"><h2>${pastedMatch ? "Фрагмент страницы поставщика" : item.product_match === "catalog" ? "Товар в каталоге" : "Пример из ассортимента"}</h2><dl class="detail-facts">
      ${facts("Позиция", productEvidence, sourceFootprint(supplier, productSource, pastedMatch ? "Открыть исходную страницу" : "Товар в каталоге"))}
      ${productPrice ? facts("Ориентир из витрины", productPrice, sourceFootprint(supplier, productSource, "Цена позиции")) : ""}
    </dl></section>` : ""}
    <section class="detail-block"><h2>Коммерческие условия и логистика</h2><dl class="detail-facts">
      ${facts("Юрлицо", [supplier.legal_name, supplier.inn && `ИНН ${supplier.inn}`].filter(Boolean).join(" · "), sourceFootprint(supplier, supplier.sources["Юрлицо"], "Реквизиты"))}
      ${facts("Склад", supplier.warehouse, sourceFootprint(supplier, supplier.sources["Склад"], "Адрес склада"))}
      ${facts("Минимальный заказ", supplier.moq_text, sourceFootprint(supplier, minimumEvidence, "Минимальный заказ"), true)}
      ${facts("Доставка", supplier.delivery_terms, sourceFootprint(supplier, supplier.sources["Условия доставки"], "Условия доставки"))}
      ${regionalDelivery(supplier).map(([label, excerpt]) =>
        facts(escapeHtml(label), excerpt, sourceFootprint(supplier, supplier.sources[label], label))).join("")}
      ${facts("Порог бесплатной доставки", conflicts.length ? "Источники расходятся" : supplier.free_delivery_from_rub != null ? money.format(supplier.free_delivery_from_rub) : "",
        sourceFootprint(supplier, supplier.sources["Порог бесплатной доставки"], "Порог бесплатной доставки"))}
      ${facts("Температурный режим", coldChainLabel(supplier))}
      ${facts("Оплата / отсрочка", supplier.payment_terms, evidence(/оплата|payment/i))}
      ${facts("НДС / УСН", item.tax_terms, evidence(/оплата|payment/i))}
      ${facts("Прайс", supplier.price_range, sourceFootprint(supplier, supplier.sources["Прайс"], "Прайс") || evidence(/прайс|прайс-лист|price/i))}
    </dl>${conflicts.length ? `<ul class="signal-list delivery-conflicts">${conflicts.map((claim) =>
      `<li>${sourceLink(claim.url, claim.label)} · ${money.format(claim.rubles)} · ${escapeHtml(claim.region)}</li>`).join("")}</ul>
      <p class="detail-summary"><span>Подскажите действующий порог бесплатной доставки в ${escapeHtml(conflicts[0].region)}.</span>
      <button type="button" class="text-button" data-copy="Подскажите действующий порог бесплатной доставки в ${escapeHtml(conflicts[0].region)}.">Скопировать вопрос</button></p>` : ""}
    ${supplier.summary ? `<p class="detail-summary muted">${escapeHtml(supplier.summary)}</p>` : ""}</section>
    <section class="detail-block"><h2>Документы и документооборот</h2><ul class="signal-list regulatory-list">
      ${documents.filter(([name]) => !packaging || name !== "ФГИС Меркурий").map(([name, pattern]) => {
        const mention = mentioned(supplier, pattern);
        const link = sourceFootprint(supplier, supplier.sources[name], name);
        return `<li>${name} <span class="tag" title="${escapeHtml(mention || "")}">${mention ? (link ? "Есть упоминание" : "Сведения из карточки") : "Требует уточнения"}</span> ${mention ? link : ""}</li>`;
      }).join("")}
    </ul>${declarations.length ? `<ul class="signal-list detail-summary">${declarations.map((product) =>
      `<li>${sourceLink(product.url, product.model)} · Номера опубликованы на странице товара. Применимость и срок действия требуют проверки.<br>
        <span class="mono">${escapeHtml(product.declaration_numbers.join(" · "))}</span></li>`).join("")}</ul>` : ""}</section>
    <section class="detail-block"><h2>Что уточнить до заказа</h2>
      <ul class="question-list">${item.quote_questions.map((field) => `<li>${escapeHtml(field)}</li>`).join("")}</ul>
    </section>
    ${linked.length ? `<section class="detail-block"><h2>Источники</h2><div class="source-list">${linked.map(([url, label]) => sourceFootprint(supplier, url, label)).join("")}</div></section>` : ""}
    <section class="detail-block"><h2>Заметка закупщика</h2>
      <label class="sr-only" for="supplier-note">Заметка закупщика</label><textarea id="supplier-note" data-note="${id}" rows="3" maxlength="1500" placeholder="Например, договорились уточнить график доставки">${escapeHtml(supplier.user_notes)}</textarea>
      <div class="note-foot"><small id="note-status" role="status">${supplier.user_notes ? "Сохранено локально" : "Хранится в этом браузере"}</small></div>
    </section>`;
  renderSelection();
  if (parts.length) renderKit($("#kit-form"));
  (tablet.matches ? $("#detail-dialog") : $("#detail-pane")).scrollTop = 0;
}

function compareItems() {
  return [...state.selected.values()].map(({ item }) => item);
}

function renderPicker() {
  const query = $("#picker-search").value.trim().toLocaleLowerCase("ru");
  const available = [...state.candidates.values()].filter(({ supplier }) =>
    supplier.name.toLocaleLowerCase("ru").includes(query));
  $("#picker-results").innerHTML = available.map(({ supplier }) => {
    const selected = state.selected.has(supplier.id);
    return `<button type="button" class="picker-choice" data-toggle-select="${escapeHtml(supplier.id)}" aria-pressed="${selected}" ${state.selected.size >= 4 && !selected ? "disabled" : ""}>${selected ? "✓ " : ""}${escapeHtml(supplier.name)}</button>`;
  }).join("") || '<p class="muted">По этому названию совпадений нет. Измените запрос или вернитесь к подбору.</p>';
}

function renderComparison() {
  const selected = compareItems();
  for (const button of $$("[data-export]")) button.disabled = selected.length < (button.dataset.export === "handoff" ? 1 : 2);
  $("#differences").disabled = selected.length < 2;
  $("#comparison-shortlist").innerHTML = selected.map(({ supplier }) =>
    `<span class="shortlist-chip">${escapeHtml(supplier.name)}<button type="button" data-toggle-select="${escapeHtml(supplier.id)}" aria-label="Убрать из сравнения: ${escapeHtml(supplier.name)}">×</button></span>`).join("");
  renderPicker();

  const target = $("#comparison");
  const top = visibleResults().slice(0, 3);
  const empty = selected.length < 2 ? `<div class="empty-inline"><p>Для сравнения выберите минимум двух поставщиков.</p>
    ${top.length >= 2 ? '<button type="button" class="button small primary" id="compare-top">Сравнить топ-3 из выдачи</button>' : '<button type="button" class="button small" data-view="search">Открыть подбор</button>'}</div>` : "";
  state.compareStart = Math.min(state.compareStart, Math.max(0, selected.length - 2));
  const columns = mobile.matches ? selected.slice(state.compareStart, state.compareStart + 2) : [...selected];
  while (columns.length < 2) columns.push(null);
  const mobileSwitcher = selected.length > 2 ? `<div class="compare-mobile"><label for="compare-window">Поставщики</label><select id="compare-window">
    ${selected.slice(0, -1).map(({ supplier }, index) => `<option value="${index}" ${state.compareStart === index ? "selected" : ""}>${escapeHtml(supplier.name)} / ${escapeHtml(selected[index + 1].supplier.name)}</option>`).join("")}
    </select></div>` : "";
  const head = columns.map((item) => {
    if (!item) return '<th scope="col"><button type="button" class="button small" data-open-picker>＋ Выбрать поставщика</button></th>';
    const { supplier } = item;
    return `<th scope="col"><strong>${escapeHtml(supplier.name)}</strong>
      <div class="column-meta"><span class="mono">${item.total_score}/100 · ${coverage(item)}</span><span class="tag ${statusTone(supplier.status)}">${escapeHtml(statusLabel(supplier.status))}</span></div>
      <button type="button" class="button small" data-rfq="${escapeHtml(supplier.id)}">Запрос КП</button></th>`;
  }).join("");
  const rows = [
    ["Приоритет и полнота", [
      ["Оценка по критериям", (item) => item.total_score, (item) => item.total_score, "max"],
      ["Покрытие", coverage, (item) => item.data_coverage_pct, "max"],
      ["Роль", ({ supplier }) => supplier.supplier_type],
    ]],
    ["Коммерция и логистика", [
      ["Позиция в источнике", (item) => item.matched_items?.length ? "" : item.supplier.source_evidence?.["Товар в каталоге"]],
      ["География", ({ supplier }) => supplier.regions_served.join(", ") || (supplier.city === "Уточнить" ? "" : supplier.city)],
      ["Минимальный заказ", ({ supplier }) => supplier.moq_text, ({ supplier }) => comparableMinimum(supplier), "min"],
      ["Доставка и плечо", ({ supplier }) => supplier.delivery_terms],
      ...(selected.some(({ supplier }) => regionalDelivery(supplier).length) ? [["Условия в регионе", ({ supplier }) =>
        regionalDelivery(supplier).map(([label, excerpt]) => `<p>${escapeHtml(label)} · ${escapeHtml(excerpt)}<br>${sourceFootprint(supplier, supplier.sources[label], label)}</p>`).join(""),
        null, null, unknown, true]] : []),
      ["Температурный режим", ({ supplier }) => coldChainLabel(supplier)],
      ["Оплата / отсрочка", ({ supplier }) => supplier.payment_terms],
      ["НДС / УСН", (item) => item.tax_terms],
      ["Прайс", ({ supplier }) => supplier.price_range || supplier.source_evidence?.["Цена позиции"]],
      ["Артикулы и цены", (item) => {
        const products = sourcedProducts(item, !state.selected.get(item.supplier.id)?.context?.query);
        return products ? `<ul class="catalog-products">${products}</ul>` : "";
      }, null, null, unknown, true],
    ]],
    ["Регуляторика", documents.map(([name, pattern]) => [name, ({ supplier }) => mentioned(supplier, pattern)])],
    ["Контакты и пробелы", [
      ["Контакт", ({ supplier }) => [supplier.contacts.phone, supplier.contacts.email].filter(Boolean).join(" · ")],
      ["Что уточнить", (item) => item.quote_questions.join(" · ")],
      ["Источники", ({ supplier }) => sources(supplier).map(([url, label]) => sourceFootprint(supplier, url, label)).join(" "), null, null, unknown, true],
      ["Заметка", ({ supplier }) => supplier.user_notes],
    ]],
  ];
  const matrix = rows.map(([group, entries]) => {
    const cells = entries.map(([label, value, metric, direction, fallback = unknown, markup]) => {
      const values = columns.map((item) => item ? value(item) : "");
      if (selected.length >= 2 && $("#differences").checked && new Set(selected.map((item) => value(item) ?? "")).size === 1) return "";
      const numbers = metric ? selected.map(metric).filter(Number.isFinite) : [];
      const best = new Set(numbers).size > 1 ? Math[direction](...numbers) : null;
      return `<tr><th scope="row">${label}</th>${columns.map((item, index) => {
        const value = values[index];
        const winner = item && best !== null && metric(item) === best;
        const css = [winner ? "winner" : "", value || value === 0 ? "" : "unknown", metric ? "mono" : ""].filter(Boolean).join(" ");
        const content = value === 0 ? 0 : value || fallback;
        return `<td class="${css}">${markup && value ? value : escapeHtml(item ? content : "")}</td>`;
      }).join("")}</tr>`;
    }).join("");
    return cells ? `<tbody><tr class="group-title"><th colspan="${columns.length + 1}" scope="rowgroup">${group}</th></tr>${cells}</tbody>` : "";
  }).join("");
  target.innerHTML = `${empty}${mobileSwitcher}<div class="table-shell" role="region" aria-label="Матрица сравнения" tabindex="0"><table class="compare-table"><thead><tr><th scope="col">Условия</th>${head}</tr></thead>${matrix}</table></div>`;
  renderSelection();
}
