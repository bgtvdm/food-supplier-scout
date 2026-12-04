const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const money = new Intl.NumberFormat("ru-RU", {
  style: "currency", currency: "RUB", minimumFractionDigits: 0, maximumFractionDigits: 2,
});
const state = {
  config: null, results: [], candidates: new Map(), candidateFilters: new Map(), selected: new Map(), active: null,
  firstContact: null, requestNumber: 0, filters: {}, edits: readLocal("scout.edits", {}),
  added: readLocal("scout.added", []), osm: [], rfq: null, rfqRun: 0,
  rfqBriefs: readLocal("scout.rfqBriefs", {}),
  quoteFiles: [], quoteResult: null, quoteRunning: false, compareStart: 0,
};

const presets = {
  pizza: ["моцарелла", "Мясо, сыры и молочная группа", "Екатеринбург"],
  sushi: ["суши", "Ингредиенты для суши, роллов и WOK", "Москва и МО"],
  pack: ["суши", "Упаковка для доставки еды", "Екатеринбург"],
  pizzaBox: ["коробки для пиццы 300 мм", "Упаковка для доставки еды", "Екатеринбург"],
  komusSku: ["С-19К", "Упаковка для доставки еды", "Екатеринбург", true],
  poultry: ["филе куриного бедра", "Мясо, сыры и молочная группа", "Екатеринбург"],
  coffee: ["кофе", "Кофе, чай и напитки", "Екатеринбург"],
};
const presetFilters = new Set();

function readLocal(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
  catch { return fallback; }
}

function writeLocal(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); return true; }
  catch { return false; }
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function sourceLink(url, label) {
  try {
    const target = new URL(url);
    if (["https:", "http:"].includes(target.protocol)) {
      return `<a href="${escapeHtml(target.href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`;
    }
  } catch { /* Missing or unusable source address. */ }
  return "";
}

async function request(path, data, download = false) {
  const options = data === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  };
  const response = await fetch(`/api/${path}`, options).catch(() => {
    throw new Error("Связь с сервисом прервалась. Попробуйте ещё раз.");
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || "Сервис временно недоступен. Попробуйте ещё раз.");
  }
  return download ? response.blob() : response.json();
}

function setMessage(selector, text = "", error = false) {
  const target = $(selector);
  target.textContent = text;
  target.classList.toggle("error", error);
  target.hidden = !text;
}

function options(select, values) {
  select.replaceChildren(...values.map((value) => new Option(value, value)));
}

function switchView(name) {
  const view = ["search", "compare", "quotes"].includes(name) ? name : "search";
  for (const section of $$(".view")) section.hidden = section.id !== `${view}-view`;
  for (const button of $$("[data-view]")) {
    if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (view === "compare") renderComparison();
  if (view !== "search" && $("#detail-dialog").open) $("#detail-dialog").close();
  if (location.hash !== `#${view}`) history.replaceState(null, "", `#${view}`);
  window.scrollTo(0, 0);
}

function readSearchForm() {
  const form = $("#search-form").elements;
  return {
    query: form.query.value.trim(), category: form.category.value, region: form.region.value, by_article: form.by_article.checked,
    max_moq: Number(form.max_moq.value), require_certs: form.require_certs.checked,
    require_cold_chain: form.require_cold_chain.checked, only_with_certs: form.only_with_certs.checked,
  };
}

async function search(preferred = null) {
  if (!state.config) return;
  const filters = readSearchForm();
  const facets = readFacets();
  const run = ++state.requestNumber;
  $("#search-submit").disabled = true;
  $("#result-count").textContent = "Ищем поставщиков…";
  setMessage("#search-error");
  try {
    const data = await request("search", { ...filters, added: state.added, edits: state.edits });
    if (run !== state.requestNumber) return;
    if (["query", "category", "region", "by_article"].some((key) => filters[key] !== state.filters[key])) {
      $("#include-category").checked = false;
    }
    state.filters = filters;
    state.facets = facets;
    state.results = data.candidates;
    updateRoleOptions(data.candidates);
    state.firstContact = data.first_contact;
    for (const item of state.results) {
      state.candidates.set(item.supplier.id, item);
      state.candidateFilters.set(item.supplier.id, filters);
    }
    const candidateId = preferred || state.active;
    state.active = visibleResults().some(({ supplier }) => supplier.id === candidateId)
      ? candidateId : visibleResults()[0]?.supplier.id || null;
    renderResults(true);
    if (!$("#compare-view").hidden) renderComparison();
  } catch (error) {
    if (run !== state.requestNumber) return;
    setMessage("#search-error", error.message, true);
    $("#result-count").textContent = state.results.length ? `Показана предыдущая выдача (${state.results.length})` : "Выдача недоступна";
  } finally {
    if (run === state.requestNumber) $("#search-submit").disabled = false;
  }
}

function setPreset(name, runSearch = true) {
  const [query, category, region, byArticle = false] = presets[name] || ["", state.config.categories[0], state.config.regions[0]];
  $("#query").value = query;
  $("#category").value = category;
  $("#region").value = region;
  $("#by-article").checked = byArticle;
  presetFilters.clear();
  if (name) presetFilters.add("category");
  if (byArticle) presetFilters.add("by_article");
  for (const button of $$("[data-preset]")) button.setAttribute("aria-pressed", String(button.dataset.preset === name));
  if (runSearch) {
    state.active = null;
    search();
  }
}

function updateRecipient() {
  const { supplier } = state.rfq;
  const channel = $("#rfq-form").elements.channel.value;
  const recipient = channel === "Email" ? supplier.contacts.email : supplier.contacts.messenger || supplier.contacts.phone;
  $("#rfq-recipient").textContent = `Контакт для запроса: ${recipient || unknown}`;
}

function updateRfqPackHint() {
  const hint = $("#rfq-pack-hint");
  const products = state.rfq?.matched_items ?? [];
  const item = products.length === 1 ? products[0] : null;
  const volume = $("#rfq-form").elements.volume.value;
  const count = /^\s*(\d[\d\s]*)\s*(?:шт\.?)?\s*$/iu.exec(volume);
  const quantity = count ? Number(count[1].replace(/\s/g, "")) : 0;
  hint.hidden = true;
  if (!item?.pack_qty || !Number.isSafeInteger(quantity) || quantity <= 0) return;

  const packs = Math.ceil(Math.max(quantity, item.minimum_qty ?? 0) / item.pack_qty);
  const rounded = packs * item.pack_qty;
  if (!Number.isSafeInteger(rounded)) return;
  const format = new Intl.NumberFormat("ru-RU");
  const extra = rounded - quantity;
  hint.textContent = `Фасовка из карточки: ${format.format(packs)} уп. × ${format.format(item.pack_qty)} шт. = ${format.format(rounded)} шт.`
    + (extra ? ` На ${format.format(extra)} шт. больше запрошенного.` : "");
  hint.hidden = false;
}

const rfqBriefFields = ["volume", "required_specs", "preferred_specs", "delivery_by"];

function rfqBriefKey(context) {
  return JSON.stringify([context.query?.trim().toLowerCase() ?? "", context.region, context.category, Boolean(context.by_article)]);
}

async function openRfq(id) {
  const saved = $("#compare-view").hidden ? null : state.selected.get(id);
  state.rfq = saved?.item ?? state.candidates.get(id);
  state.rfqContext = saved?.context ?? state.candidateFilters.get(id) ?? state.filters;
  if (!state.rfq) return;
  const savedBrief = state.rfqBriefs[rfqBriefKey(state.rfqContext)];
  const form = $("#rfq-form");
  for (const field of rfqBriefFields) form.elements[field].value = savedBrief?.fields[field] ?? "";
  $("#rfq-brief").open = Boolean(savedBrief?.fields.required_specs || savedBrief?.fields.preferred_specs || savedBrief?.fields.delivery_by);
  $("#rfq-supplier").textContent = state.rfq.supplier.name;
  $("#rfq-message").value = "";
  $("#rfq-mark").disabled = state.rfq.supplier.status === "Отправлен запрос КП";
  updateRecipient();
  updateRfqPackHint();
  setMessage("#rfq-status");
  $("#rfq-dialog").showModal();
  await draftRfq();
}

async function draftRfq() {
  const form = Object.fromEntries(new FormData($("#rfq-form")));
  const candidate = state.rfq;
  const context = state.rfqContext;
  const key = rfqBriefKey(context);
  const fields = Object.fromEntries(rfqBriefFields.map((field) => [field, form[field].trim()]));
  const savedBrief = state.rfqBriefs[key];
  const changed = rfqBriefFields.some((field) => fields[field] !== (savedBrief?.fields[field] ?? ""));
  const brief = changed ? {
    id: savedBrief?.id ?? crypto.randomUUID().slice(0, 8),
    version: (savedBrief?.version ?? 0) + 1,
    fields,
  } : savedBrief;
  const run = ++state.rfqRun;
  $("#rfq-submit").disabled = true;
  $("#rfq-copy").disabled = true;
  setMessage("#rfq-status", "Готовим черновик…");
  try {
    const data = await request("rfq", {
      candidate, query: context.query, region: context.region, ...form, ...fields,
      delivery_by: fields.delivery_by || null, brief_reference: brief ? `#${brief.id}, версия ${brief.version}` : "",
    });
    if (run !== state.rfqRun) return;
    $("#rfq-message").value = data.message;
    if (changed) state.rfqBriefs[key] = brief;
    const saved = !changed || writeLocal("scout.rfqBriefs", state.rfqBriefs);
    setMessage("#rfq-status", saved ? "" : "Браузер не сохранил спецификацию. Она доступна до перезагрузки.", !saved);
  } catch (error) {
    if (run === state.rfqRun) setMessage("#rfq-status", error.message, true);
  } finally {
    if (run === state.rfqRun) {
      $("#rfq-submit").disabled = false;
      $("#rfq-copy").disabled = !$("#rfq-message").value;
    }
  }
}

function setSourceMode(mode) {
  $("#source-form").hidden = mode !== "site";
  $("#osm-form").hidden = mode !== "osm";
  $("#osm-results").hidden = mode !== "osm";
  $("#web-search-form").hidden = mode !== "web";
  $("#web-search-results").hidden = mode !== "web";
  for (const button of $$("[data-mode]")) button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
  setMessage("#source-status");
}

async function submitWebSearch(form) {
  const results = $("#web-search-results");
  const button = $("#web-search-submit");
  button.disabled = true;
  results.replaceChildren();
  setMessage("#source-status", "Ищем сайты поставщиков…");
  try {
    const data = await request("discover", Object.fromEntries(new FormData(form)));
    results.innerHTML = data.leads.map(({ url, title }) => `<article>${sourceLink(url, title)}</article>`).join("");
    if (!form.hidden && $("#source-dialog").open) {
      setMessage("#source-status", data.leads.length ? `Ссылок для проверки: ${data.leads.length}.` : "Ссылок по этому запросу нет. Попробуйте уточнить товар или регион.");
    }
  } catch (error) {
    if (!form.hidden && $("#source-dialog").open) setMessage("#source-status", error.message, true);
  } finally { button.disabled = false; }
}

function addSupplier(supplier) {
  const duplicate = state.added.find((item) => item.contacts.source_url && item.contacts.source_url === supplier.contacts.source_url
    && item.inn === supplier.inn && item.name.toLowerCase() === supplier.name.toLowerCase());
  if (duplicate) {
    const region = supplier.regions_served[0];
    const label = `Доставка: ${region}`;
    if (!supplier.source_evidence?.[label]) {
      setMessage("#source-status", "Этот поставщик с той же ссылкой уже добавлен.");
      return;
    }
    supplier = {
      ...duplicate,
      regions_served: [...new Set([...duplicate.regions_served, region])],
      sources: { ...duplicate.sources, [label]: supplier.sources[label] },
      source_evidence: { ...duplicate.source_evidence, [label]: supplier.source_evidence[label] },
      risks: duplicate.risks.filter((risk) => risk !== `Подтвердить доставку в выбранный регион: ${region}`),
    };
  }
  if (state.added.length >= 50 && !state.added.some(({ id }) => id === supplier.id)) {
    setMessage("#source-status", "В браузере уже сохранено 50 добавленных поставщиков.", true);
    return;
  }
  state.added = [supplier, ...state.added.filter(({ id }) => id !== supplier.id)];
  const saved = writeLocal("scout.added", state.added);
  $("#source-dialog").close();
  switchView("search");
  search(supplier.id).then(() => {
    if (!saved) setMessage("#search-error", "Поставщик доступен в текущем сеансе. Браузер не разрешил сохранить карточку.", true);
  });
}

async function submitSource(form, fromMap) {
  const button = $(fromMap ? "#osm-submit" : "#source-submit");
  button.disabled = true;
  setMessage("#source-status", fromMap ? "Запрашиваем OpenStreetMap…" : "Разбираем текст…");
  if (fromMap) $("#osm-results").replaceChildren();
  try {
    const { category, region } = readSearchForm();
    const values = { ...Object.fromEntries(new FormData(form)), category, region };
    if (!values.regional_delivery_url) delete values.regional_delivery_url;
    const data = await request(fromMap ? "osm" : "source", values);
    if (!fromMap) {
      addSupplier(data.supplier);
      if (!$("#source-dialog").open) form.reset();
      return;
    }
    state.osm = data.suppliers;
    setMessage("#source-status", data.status);
    $("#osm-results").innerHTML = state.osm.map((supplier, index) => `<article><div><h3>${escapeHtml(supplier.name)}</h3><p class="muted">${escapeHtml(supplier.summary)}</p>${sourceLink(supplier.contacts.source_url, "Открыть на карте")}</div><button type="button" data-osm-add="${index}" class="button small">Добавить</button></article>`).join("");
  } catch (error) { setMessage("#source-status", error.message, true); }
  finally { button.disabled = false; }
}

const mobile = matchMedia("(max-width: 767px)");

function moveDossier() {
  const panel = $("#supplier-detail");
  if (tablet.matches) $("#detail-dialog").append(panel);
  else {
    if ($("#detail-dialog").open) $("#detail-dialog").close();
    $("#detail-pane").append(panel);
  }
}

function updateMobileActions() {
  const menu = $("#workspace-menu");
  if (!mobile.matches && menu.matches(":popover-open")) menu.hidePopover();
  menu.toggleAttribute("popover", mobile.matches);
  menu.classList.toggle("popover", mobile.matches);
  if (!$("#compare-view").hidden) renderComparison();
}

function showScore(button) {
  const item = state.candidates.get(button.dataset.score);
  $("#score-popover").innerHTML = `<h2>Приоритет контакта · ${item.total_score}/100</h2><dl class="detail-facts">
    ${Object.entries(item.breakdown).map(([label, points]) => facts(escapeHtml(label), points === null ? "Нет оценки" :
      `${points}/100 · вес ${formatData(item.contact_weights?.[label])}%`, "", true)).join("")}
    </dl><p class="muted">Итог — среднее баллов с указанными весами. Когда критерий нельзя оценить, его вес распределяется между остальными.</p>`;
}

function positionPopover(popover, button) {
  const rect = button.getBoundingClientRect();
  const { width, height } = popover.getBoundingClientRect();
  const left = Math.max(12, Math.min(rect.left, innerWidth - width - 12));
  const top = rect.bottom + height + 12 > innerHeight && rect.top > height + 12
    ? rect.top - height - 4 : rect.bottom + 4;
  popover.style.left = `${left}px`;
  popover.style.top = `${Math.min(top, Math.max(12, innerHeight - height - 12))}px`;
}

function saveShortlist() {
  writeLocal("scout.shortlist", [...state.selected.values()]);
}

function restoreShortlist() {
  const entries = readLocal("scout.shortlist", []);
  if (!Array.isArray(entries)) return;
  for (const entry of entries.slice(0, 4)) {
    const item = entry?.item;
    const id = item?.supplier?.id;
    if (typeof id !== "string" || !item.supplier.contacts || !Array.isArray(item.quote_questions)) continue;
    const edit = state.edits[id];
    if (edit) Object.assign(item.supplier, { status: edit.status, user_notes: edit.note });
    const context = entry.context ?? {};
    state.candidates.set(id, item);
    state.candidateFilters.set(id, context);
    state.selected.set(id, { item, context });
  }
}

function changeSelection(id, enable = !state.selected.has(id), render = true) {
  const item = state.candidates.get(id);
  if (enable && item && state.selected.size < 4 && !state.selected.has(id)) {
    state.selected.set(id, { item, context: state.candidateFilters.get(id) ?? {} });
  }
  if (!enable) state.selected.delete(id);
  if (!render) return;
  saveShortlist();
  if (!$("#compare-view").hidden) renderComparison();
  else renderSelection();
}

function saveSupplier(id, values) {
  const { supplier } = state.candidates.get(id);
  Object.assign(supplier, values);
  const saved = state.selected.get(id);
  if (saved) Object.assign(saved.item.supplier, values);
  state.edits[id] = { note: supplier.user_notes, status: supplier.status };
  return writeLocal("scout.edits", state.edits);
}

function noteFeedback(saved) {
  const message = $("#note-status");
  if (!message) return;
  message.textContent = saved ? "Сохранено локально" : "Браузер не сохранил изменения. Скопируйте заметку перед закрытием страницы.";
  message.classList.toggle("note-error", !saved);
}

function refreshSupplierStatus(id) {
  const item = state.candidates.get(id);
  const status = item.supplier.status;
  const row = $$("[data-row]").find((row) => row.dataset.row === id);
  const meta = row?.querySelector(".supplier-meta");
  if (meta) {
    const tone = statusTone(status);
    meta.innerHTML = `${tone ? `<i class="status-dot ${tone}" title="${escapeHtml(statusLabel(status))}"></i>` : ""}${escapeHtml(item.supplier.supplier_type)}`;
  }
  if (state.active === id && $("#detail-status")) $("#detail-status").value = status;
  if (!$("#compare-view").hidden) renderComparison();
}

function openSource(mode = "site") {
  if (!state.config) return;
  if (state.config.cities.includes(state.filters.region)) $("#osm-city").value = state.filters.region;
  const filters = readSearchForm();
  const delivery = $("#regional-delivery");
  const hasRegion = Boolean(filters.region && filters.region !== "Вся РФ");
  if (delivery.dataset.region !== filters.region) {
    delivery.open = false;
    for (const field of delivery.querySelectorAll("input, textarea")) field.value = "";
  }
  delivery.dataset.region = filters.region;
  delivery.querySelector("summary").textContent = `Добавить источник по доставке · ${filters.region}`;
  delivery.hidden = !hasRegion;
  for (const field of delivery.querySelectorAll("input, textarea")) field.disabled = !hasRegion;
  const webForm = $("#web-search-form");
  webForm.elements.query.value = filters.query;
  webForm.elements.region.value = filters.region;
  const search = new URL("https://yandex.ru/search/");
  search.searchParams.set("text", [filters.query, filters.region === "Вся РФ" ? "" : filters.region, "поставщик оптом"].filter(Boolean).join(" "));
  $("#manual-search").hidden = !filters.query.trim();
  $("#manual-search-link").href = search.href;
  $("#web-search-results").replaceChildren();
  setSourceMode(mode);
  $("#source-dialog").showModal();
}

moveDossier();
updateMobileActions();
tablet.addEventListener("change", moveDossier);
mobile.addEventListener("change", updateMobileActions);
for (const popover of $$("[popover], #workspace-menu")) {
  popover.addEventListener("toggle", ({ newState, source }) => {
    if (newState !== "open") return;
    const trigger = source || popover.popupTrigger;
    if (trigger) positionPopover(popover, trigger);
    if (popover.id === "picker") $("#picker-search").focus();
  });
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  const row = event.target.closest("[data-row]");
  if (!button) {
    if (row && !event.target.closest(".select-cell")) {
      row.querySelector("[data-candidate]").focus({ preventScroll: true });
      selectCandidate(row.dataset.row);
    }
    return;
  }
  const { view, preset, candidate, rfq, mode, osmAdd, export: format, score, copy, toggleSelect, open } = button.dataset;
  if (button.hasAttribute("popovertarget")) {
    const popover = document.getElementById(button.getAttribute("popovertarget"));
    popover.popupTrigger = button;
    if (score) showScore(button);
  }
  if (view) switchView(view);
  if (preset && state.config) setPreset(preset);
  if (candidate) selectCandidate(candidate);
  if (rfq) await openRfq(rfq);
  if (mode) setSourceMode(mode);
  if (osmAdd !== undefined && state.osm[osmAdd]) addSupplier(state.osm[osmAdd]);
  if (open) document.getElementById(open).showModal();
  if (button.hasAttribute("data-close-detail")) $("#detail-dialog").close();
  if (button.hasAttribute("data-open-picker")) {
    $("#picker").popupTrigger = button;
    $("#picker").showPopover({ source: button });
  }
  if (toggleSelect) {
    const inPicker = Boolean(button.closest("#picker-results"));
    changeSelection(toggleSelect);
    if (inPicker) {
      const replacement = $$("#picker-results [data-toggle-select]").find((option) => option.dataset.toggleSelect === toggleSelect);
      (replacement || $("#picker-search")).focus();
    } else if (button.closest("#comparison-shortlist") || !button.isConnected) $("#picker-toggle").focus();
  }
  if (button.id === "compare-top") {
    for (const { supplier } of visibleResults().slice(0, 3)) {
      changeSelection(supplier.id, true, false);
    }
    saveShortlist();
    renderComparison();
    $("#picker-toggle").focus();
  }
  if (copy) {
    const original = button.textContent;
    try {
      await navigator.clipboard.writeText(copy);
      button.textContent = "Скопировано";
    } catch {
      const selection = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(button.previousElementSibling);
      selection.removeAllRanges();
      selection.addRange(range);
      button.textContent = "Выделено";
    }
    setTimeout(() => { button.textContent = original; }, 1400);
  }
  if (format) {
    setMessage("#compare-error");
    try {
      const candidates = compareItems();
      const contexts = format === "handoff" ? Object.fromEntries(candidates.map(({ supplier }) =>
        [supplier.id, state.selected.get(supplier.id)?.context ?? {}])) : {};
      const file = await request("export", { candidates, format, contexts }, true);
      downloadFile(file, format === "handoff" ? "supplier-handoff.xlsx" : `suppliers.${format}`);
    } catch (error) { setMessage("#compare-error", error.message, true); }
  }
});

$("#supplier-rows").addEventListener("keydown", (event) => {
  const button = event.target.closest("[data-candidate]");
  if (!button) return;
  if (event.code === "Space") {
    event.preventDefault();
    if (!event.repeat) changeSelection(button.dataset.candidate);
    return;
  }
  const direction = { ArrowUp: -1, ArrowDown: 1 }[event.key];
  if (!direction) return;
  event.preventDefault();
  const candidates = $$("[data-candidate]");
  const next = candidates[candidates.indexOf(button) + direction];
  if (next) {
    next.focus();
    selectCandidate(next.dataset.candidate, false);
  }
});

document.addEventListener("change", (event) => {
  const { select, status } = event.target.dataset;
  if (select) changeSelection(select, event.target.checked);
  if (status) {
    noteFeedback(saveSupplier(status, { status: event.target.value }));
    refreshSupplierStatus(status);
  }
  if (event.target.id === "compare-window") {
    state.compareStart = Number(event.target.value);
    renderComparison();
    $("#compare-window")?.focus();
  }
  if (event.target.id === "by-article") search();
});

document.addEventListener("input", (event) => {
  const id = event.target.dataset.note;
  if (id) noteFeedback(saveSupplier(id, { user_notes: event.target.value }));
});

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (form.method === "dialog") return;
  event.preventDefault();
  if (form.id === "search-form") {
    if ($("#criteria").matches(":popover-open")) $("#criteria").hidePopover();
    state.active = null;
    await search();
  } else if (form.id === "quote-form") await calculateQuote(false);
  else if (form.id === "rfq-form") await draftRfq();
  else if (form.id === "kit-form") renderKit(form);
  else if (form.id === "web-search-form") await submitWebSearch(form);
  else if (form.id === "source-form" || form.id === "osm-form") await submitSource(form, form.id === "osm-form");
});

$("#search-form").addEventListener("input", (event) => {
  const { name } = event.target;
  if (name === "query") {
    if (presetFilters.has("category")) $("#category").value = state.config.categories[0];
    if (presetFilters.has("by_article")) $("#by-article").checked = false;
    presetFilters.clear();
  } else if (name === "category") {
    presetFilters.delete("category");
  }
  if (["query", "category", "region"].includes(name)) {
    for (const button of $$("[data-preset]")) button.setAttribute("aria-pressed", "false");
  } else updateFilterCount();
});
$("#by-article").addEventListener("input", () => {
  presetFilters.delete("by_article");
  for (const button of $$("[data-preset]")) button.setAttribute("aria-pressed", "false");
});
$("#sort").addEventListener("change", () => renderResults(true));
$("#include-category").addEventListener("change", () => renderResults(true));
$("#reset-search").addEventListener("click", () => {
  $("#search-form").reset();
  updateFilterCount();
  setPreset(null);
  $("#query").focus();
});
$("#compare-shortcut").addEventListener("click", () => {
  switchView("compare");
  $(".navigation [data-view=compare]").focus();
});
$("#clear-selection").addEventListener("click", () => {
  state.selected.clear();
  saveShortlist();
  renderSelection();
  $("#sort").focus();
});
$("#picker-search").addEventListener("input", renderPicker);
$("#differences").addEventListener("change", renderComparison);

$("#quote-example").addEventListener("click", () => calculateQuote(true));
$("#quote-packaging-example").addEventListener("click", () => calculateQuote(true, "packaging"));
$("#quote-order-terms-example").addEventListener("click", () => calculateQuote(true, "order_terms"));
$("#quote-export").addEventListener("click", exportQuote);
$("#file-picker").addEventListener("click", () => $("#quote-files").click());
$("#quote-files").addEventListener("change", (event) => {
  setQuoteFiles(event.target.files);
  event.target.value = "";
});
const dropzone = $("#dropzone");
dropzone.addEventListener("dragover", (event) => {
  if (!event.dataTransfer.types.includes("Files")) return;
  event.preventDefault();
  dropzone.classList.add("is-dragging");
});
dropzone.addEventListener("dragleave", (event) => {
  if (!dropzone.contains(event.relatedTarget)) dropzone.classList.remove("is-dragging");
});
dropzone.addEventListener("drop", (event) => {
  event.preventDefault();
  dropzone.classList.remove("is-dragging");
  if (event.dataTransfer.files.length) setQuoteFiles(event.dataTransfer.files);
});

$("#source-open").addEventListener("click", () => openSource());
for (const id of ["#catalog-source-open", "#empty-source-open"]) {
  $(id).addEventListener("click", () => openSource(state.config?.web_search ? "web" : "site"));
}
for (const dialog of [$("#source-dialog"), $("#pipeline-dialog")]) {
  dialog.addEventListener("close", () => {
    const active = document.activeElement;
    if (mobile.matches && (active === document.body || !active?.getClientRects().length)) {
      $("#workspace-menu-toggle").focus();
    }
  });
}
$("#rfq-form").addEventListener("change", (event) => {
  if (event.target.name === "channel") {
    updateRecipient();
    draftRfq();
  }
});
$("#rfq-form").elements.volume.addEventListener("input", updateRfqPackHint);
$("#rfq-form").addEventListener("input", (event) => {
  if (event.target.name === "channel") return;
  state.rfqRun += 1;
  $("#rfq-submit").disabled = false;
  $("#rfq-copy").disabled = true;
  setMessage("#rfq-status", "Обновите черновик, чтобы применить правки.");
});
$("#rfq-mark").addEventListener("click", () => {
  const id = state.rfq.supplier.id;
  const saved = saveSupplier(id, { status: "Отправлен запрос КП" });
  refreshSupplierStatus(id);
  $("#rfq-mark").disabled = true;
  setMessage("#rfq-status", saved ? "Статус обновлён." : "Статус обновлён на время сеанса. Браузер запретил сохранить изменения.", !saved);
});
$("#rfq-copy").addEventListener("click", async () => {
  const draft = $("#rfq-message");
  try {
    await navigator.clipboard.writeText(draft.value);
    setMessage("#rfq-status", "Текст скопирован.");
  } catch {
    draft.focus();
    draft.select();
    setMessage("#rfq-status", "Текст выделен. Скопируйте его с клавиатуры.");
  }
});
window.addEventListener("hashchange", () => switchView(location.hash.slice(1)));

async function start() {
  try {
    state.config = await request("config");
    options($("#category"), state.config.categories);
    options($("#region"), state.config.regions);
    options($("#osm-city"), state.config.cities);
    options($("#web-search-region"), state.config.regions);
    $("#status-filter").append(...state.config.statuses.map((status) => new Option(statusLabel(status), status)));
    $("#document-filter").append(...documents.map(([name]) => new Option(name)));
    $("[data-export=xlsx]").hidden = !state.config.xlsx;
    $("[data-export=handoff]").hidden = !state.config.xlsx;
    $("[data-mode=web]").hidden = !state.config.web_search;
    if (state.config.web_search) $("#catalog-source-open").textContent = "Искать сайты поставщиков";
    if (!state.config.xlsx) {
      $("#quote-files").accept = ".csv";
    } else {
      $("#quote-format").textContent += " и XLSX";
    }
    restoreShortlist();
    setPreset("komusSku", false);
    switchView(location.hash.slice(1));
    await search();
  } catch (error) {
    $("#result-count").textContent = "Выдача недоступна";
    setMessage("#search-error", error.message, true);
  }
}

start();
