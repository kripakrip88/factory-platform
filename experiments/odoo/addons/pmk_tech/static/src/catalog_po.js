/** @odoo-module **/
/**
 * Заявка на металл — панель на первой вкладке «Товары»:
 * 1) Кнопки «Каталог материалов», «Разбить по разделам», «Сформировать запросы (N)».
 * 2) Интерактивные пилюли поставщиков по каждой категории заявки (удалить × / добавить из реестра).
 * 3) Единое окно рассылки: объединяет все категории по каждому поставщику в ОДИН запрос,
 *    отправляет по выбранному каналу и сразу добавляет поставщиков в «Сравнение счетов».
 */
import { Component, onMounted, onPatched, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";
import { openCatalog } from "@pmk_bridge/catalog/catalog_dialog";

function shortSupName(name) {
    return (name || "")
        .replace(/^(?:ООО|АО|ПАО|ГК|ИП|ТД)\s+/i, "")
        .split(",")[0]
        .split("(")[0]
        .replace(/^[«»"'\s]+|[«»"'\s]+$/g, "");
}

function fmtQty(val) {
    const n = Number(val) || 0;
    return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, "").replace(".", ",");
}

const GOST_RE = /(?:^|\s+)(?:ГОСТ(?:\s+Р)?|ТУ)\s*[\d.\-]+/gi;
function stripGost(text) {
    return (text || "").replace(GOST_RE, " ").replace(/\s{2,}/g, " ").replace(/\s+\(/g, " (").trim();
}

export class PmkCatalogPo extends Component {
    static template = "pmk_tech.CatalogPo";
    static props = { ...standardWidgetProps };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.rootRef = useRef("root");
        this._observer = null;
        this._rafId = null;
        this.state = useState({
            loading: true,
            busy: false,
            hasSections: false,
            data: { lines: [], suppliers: [], needed_cats: [], cat_suppliers: {} },
            dispatchModal: null, // { view, cards, groups, previewCard }
        });

        onWillStart(async () => {
            await this.loadData();
        });

        onMounted(() => {
            this._scheduleSyncPills();
            this._attachObserver();
            this._initTabPersistence();
        });

        onPatched(() => {
            this._scheduleSyncPills();
        });

        onWillUnmount(() => {
            if (this._observer) this._observer.disconnect();
            if (this._rafId) cancelAnimationFrame(this._rafId);
        });
    }

    _initTabPersistence() {
        if (!this.poId) return;
        const form = this.rootRef.el?.closest(".o_form_view");
        const nav = form?.querySelector(".o_notebook_headers");
        if (!nav) return;
        const key = `pmk_po_tab_${this.poId}`;
        if (!nav.dataset.pmkTabBound) {
            nav.dataset.pmkTabBound = "1";
            nav.addEventListener("click", (ev) => {
                const a = ev.target?.closest("a.nav-link");
                if (!a) return;
                const name = a.getAttribute("name") || a.textContent.trim();
                if (name) {
                    try {
                        sessionStorage.setItem(key, name);
                    } catch {
                        // ignore storage quota errors
                    }
                }
            });
        }
        try {
            const saved = sessionStorage.getItem(key);
            if (!saved) return;
            const target = [...nav.querySelectorAll("a.nav-link")].find(
                (a) => (a.getAttribute("name") || a.textContent.trim()) === saved
            );
            if (target && !target.classList.contains("active")) {
                requestAnimationFrame(() => target.click());
            }
        } catch {
            // ignore
        }
    }

    _attachObserver() {
        const form = this.rootRef.el?.closest(".o_form_view");
        const o2m = form?.querySelector('.o_field_one2many[name="order_line"]');
        if (!o2m) return;
        this._observer = new MutationObserver((mutations) => {
            const relevant = mutations.some(
                (m) => !(m.target?.closest && m.target.closest(".pmk-sec-pills"))
            );
            if (relevant) this._scheduleSyncPills();
        });
        this._observer.observe(o2m, { childList: true, subtree: true });
    }

    _scheduleSyncPills() {
        if (this._rafId) cancelAnimationFrame(this._rafId);
        this._rafId = requestAnimationFrame(() => {
            this._rafId = null;
            this._syncSectionPills();
        });
    }

    _syncSectionPills() {
        const form = this.rootRef.el?.closest(".o_form_view");
        const o2m = form?.querySelector('.o_field_one2many[name="order_line"]');
        if (!o2m) return;
        const secRows = [...o2m.querySelectorAll("tr.o_is_line_section")];
        const hasSec = secRows.length > 0;
        if (this.state.hasSections !== hasSec) {
            this.state.hasSections = hasSec;
        }
        if (!hasSec) return;

        const rowByCat = Object.fromEntries(
            this.catRows.map((r) => [r.cat.trim().toLowerCase(), r])
        );

        for (const tr of secRows) {
            const td = tr.querySelector("td.o_product_label_section_and_note_field_cell");
            if (!td) continue;
            const inp = td.querySelector("input.o_input, textarea.o_input");
            const titleText = (inp ? inp.value : td.textContent || "").trim();
            const catRow = rowByCat[titleText.toLowerCase()];

            let wrap = td.querySelector(".pmk-sec-pills");
            if (!catRow) {
                if (wrap) wrap.remove();
                continue;
            }
            if (!wrap) {
                wrap = document.createElement("div");
                wrap.className = "pmk-sec-pills";
                const stop = (ev) => ev.stopPropagation();
                wrap.addEventListener("click", stop);
                wrap.addEventListener("mousedown", stop);
                wrap.addEventListener("dblclick", stop);
                td.appendChild(wrap);
            }

            wrap.innerHTML = "";

            // Левая часть: чёткое название категории + бейдж «N поз.» (как в .pmk-catbar__row)
            const catHead = document.createElement("div");
            catHead.className = "pmk-sec-pills__cat";
            const catName = document.createElement("span");
            catName.className = "pmk-catbar__cat-name";
            catName.textContent = catRow.cat;
            const catCnt = document.createElement("span");
            catCnt.className = "pmk-catbar__cat-cnt";
            catCnt.textContent = `${catRow.count} поз.`;
            catHead.appendChild(catName);
            catHead.appendChild(catCnt);
            wrap.appendChild(catHead);

            // Правая часть: «+ Добавить…» СЛЕВА от пилюль поставщиков, весь блок прижат к правому краю
            const pillsBox = document.createElement("div");
            pillsBox.className = "pmk-sec-pills__right";

            const sel = document.createElement("select");
            sel.className = "pmk-catbar__add-sel";
            const opt0 = document.createElement("option");
            opt0.value = "";
            opt0.textContent = "+ Добавить…";
            sel.appendChild(opt0);
            for (const s of catRow.availableToAdd) {
                const opt = document.createElement("option");
                opt.value = String(s.id);
                opt.textContent = s.name;
                sel.appendChild(opt);
            }
            sel.addEventListener("change", (ev) => {
                ev.stopPropagation();
                this.onAddCatSupplier(catRow.cat, ev);
            });
            pillsBox.appendChild(sel);

            for (const p of catRow.pills) {
                const pill = document.createElement("span");
                pill.className = "pmk-catbar__pill";
                pill.title = p.name;
                const txt = document.createElement("span");
                txt.textContent = p.short;
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "pmk-catbar__pill-x";
                btn.title = "Убрать поставщика из этой категории";
                btn.textContent = "×";
                btn.addEventListener("click", (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    this.removeCatSupplier(catRow.cat, p.id);
                });
                pill.appendChild(txt);
                pill.appendChild(btn);
                pillsBox.appendChild(pill);
            }
            wrap.appendChild(pillsBox);
        }

        // Убираем дублирующий ГОСТ из колонки «Материал» (он вынесен в отдельную колонку «ГОСТ»)
        for (const tr of o2m.querySelectorAll("tr.o_data_row:not(.o_is_line_section):not(.o_is_line_note)")) {
            const td = tr.querySelector('td[name="product_id"]');
            if (!td) continue;
            const walker = document.createTreeWalker(td, NodeFilter.SHOW_TEXT);
            let node;
            while ((node = walker.nextNode())) {
                if (node.parentElement && /^(INPUT|TEXTAREA)$/i.test(node.parentElement.tagName)) continue;
                GOST_RE.lastIndex = 0;
                if (node.nodeValue && GOST_RE.test(node.nodeValue)) {
                    GOST_RE.lastIndex = 0;
                    node.nodeValue = stripGost(node.nodeValue);
                }
            }
        }
    }

    get poId() {
        return this.props.record?.resId || false;
    }

    fmtQty(v) {
        return fmtQty(v);
    }

    async loadData() {
        if (!this.poId) {
            this.state.loading = false;
            return;
        }
        try {
            this.state.data = await this.orm.call("purchase.order", "pmk_compare_get_data", [[this.poId]]);
        } finally {
            this.state.loading = false;
        }
    }

    get supById() {
        return Object.fromEntries((this.state.data.suppliers || []).map((s) => [s.id, s]));
    }

    get catRows() {
        const cats = this.state.data.needed_cats || [];
        const lines = this.state.data.lines || [];
        const cmap = this.state.data.cat_suppliers || {};
        const sMap = this.supById;
        return cats.map((cat) => {
            const count = lines.filter((l) => l.category === cat && l.buy_qty > 0).length;
            const sids = cmap[cat] || [];
            const pills = sids
                .map((id) => sMap[id])
                .filter(Boolean)
                .map((s) => ({ id: s.id, name: s.name, short: shortSupName(s.name), rating: s.rating_label }));
            const availableToAdd = (this.state.data.suppliers || []).filter((s) => !sids.includes(s.id));
            return { cat, count, pills, availableToAdd };
        });
    }

    get uniqueSupplierCount() {
        const all = new Set();
        for (const sids of Object.values(this.state.data.cat_suppliers || {})) {
            for (const sid of sids || []) all.add(sid);
        }
        return all.size;
    }

    async removeCatSupplier(cat, supId) {
        const cmap = { ...(this.state.data.cat_suppliers || {}) };
        cmap[cat] = (cmap[cat] || []).filter((id) => id !== supId);
        this.state.data.cat_suppliers = cmap;
        this.state.data = await this.orm.call("purchase.order", "pmk_compare_save_cat_suppliers", [[this.poId], cmap]);
    }

    async onAddCatSupplier(cat, ev) {
        const sid = Number(ev.target.value || 0);
        ev.target.value = "";
        if (!sid) return;
        const cmap = { ...(this.state.data.cat_suppliers || {}) };
        const arr = [...(cmap[cat] || [])];
        if (!arr.includes(sid)) arr.push(sid);
        cmap[cat] = arr;
        this.state.data.cat_suppliers = cmap;
        this.state.data = await this.orm.call("purchase.order", "pmk_compare_save_cat_suppliers", [[this.poId], cmap]);
    }

    open() {
        const record = this.props.record;
        openCatalog(this.env, {
            showOrderParams: true,
            onPick: async (key, opts) => {
                if (!(await record.save())) return;
                await this.orm.call("purchase.order", "pmk_catalog_add", [[record.resId], key, opts || {}]);
                await record.load();
                await this.loadData();
                this._scheduleSyncPills();
            },
        });
    }

    async groupByCategory() {
        const record = this.props.record;
        if (!(await record.save())) return;
        await this.orm.call("purchase.order", "action_pmk_group_by_category", [[record.resId]]);
        await record.load();
        await this.loadData();
        this.notification.add("Материалы отсортированы и разбиты по разделам", { type: "success" });
    }

    async openDispatchModal() {
        const record = this.props.record;
        if (!(await record.save())) return;
        await this.loadData();

        const cmap = this.state.data.cat_suppliers || {};
        const lines = (this.state.data.lines || []).filter((l) => l.buy_qty > 0);
        const sMap = this.supById;

        // Объединяем категории по каждому уникальному поставщику (1 поставщик = 1 объединённый запрос!)
        const bySup = new Map();
        for (const [cat, sids] of Object.entries(cmap)) {
            for (const sid of sids || []) {
                if (!sMap[sid]) continue;
                if (!bySup.has(sid)) {
                    bySup.set(sid, { sup: sMap[sid], cats: [], lineIds: [] });
                }
                const entry = bySup.get(sid);
                if (!entry.cats.includes(cat)) entry.cats.push(cat);
                for (const l of lines) {
                    if (l.category === cat && !entry.lineIds.includes(l.id)) {
                        entry.lineIds.push(l.id);
                    }
                }
            }
        }

        const cards = [...bySup.values()].map((e) => ({
            sup: e.sup,
            short: shortSupName(e.sup.name),
            cats: e.cats,
            lineIds: [...e.lineIds],
            initialLineIds: [...e.lineIds],
            channel: e.sup.channel || "mail",
            sent: false,
        }));

        if (!cards.length) {
            this.notification.add("Добавьте хотя бы одного поставщика в категории выше", { type: "warning" });
            return;
        }

        // Группируем позиции по 4 категориям — в каждом блоке ТОЛЬКО поставщики этой категории!
        const cardBySupId = Object.fromEntries(cards.map((c) => [c.sup.id, c]));
        const catOrder = this.state.data.needed_cats || [];
        const groups = [];
        const seenCats = new Set();
        for (const cat of catOrder) {
            const catLines = lines.filter((l) => l.category === cat);
            if (catLines.length) {
                const catCards = (cmap[cat] || []).map((sid) => cardBySupId[sid]).filter(Boolean);
                groups.push({ cat, lines: catLines, cards: catCards });
                seenCats.add(cat);
            }
        }
        const restLines = lines.filter((l) => !seenCats.has(l.category));
        if (restLines.length) {
            groups.push({ cat: "Прочее", lines: restLines, cards });
        }

        this.state.dispatchModal = { view: "matrix", cards, groups, previewCard: null };
    }

    openPreview(card) {
        if (!this.state.dispatchModal) return;
        const includeGost = true;
        this.state.dispatchModal.previewCard = {
            card,
            includeGost,
            editingTemplate: false,
            templateDraft: this.state.data.templates?.rfq || "Добрый день!\nПросим выставить счёт и уточнить наличие/сроки (заявка {po_name}):\n\n{items}\n\nС уважением, ПМК Парк",
            subject: `Запрос счёта ${this.state.data.po_name || ""} — ПМК Парк`,
            text: this._buildText(card, includeGost),
        };
    }

    togglePreviewTemplate() {
        const pv = this.state.dispatchModal?.previewCard;
        if (pv) pv.editingTemplate = !pv.editingTemplate;
    }

    async savePreviewTemplate() {
        const pv = this.state.dispatchModal?.previewCard;
        if (!pv || !pv.templateDraft.trim()) return;
        await this.orm.call("purchase.order", "pmk_rfq_save_template", ["rfq", pv.templateDraft]);
        if (!this.state.data.templates) this.state.data.templates = {};
        this.state.data.templates.rfq = pv.templateDraft.trim();
        pv.editingTemplate = false;
        pv.text = this._buildText(pv.card, pv.includeGost);
        this.notification.add("Шаблон запроса сохранён для всех менеджеров", { type: "success" });
    }

    togglePreviewGost() {
        const pv = this.state.dispatchModal?.previewCard;
        if (!pv) return;
        pv.includeGost = !pv.includeGost;
        pv.text = this._buildText(pv.card, pv.includeGost);
    }

    closePreview() {
        if (this.state.dispatchModal) {
            this.state.dispatchModal.previewCard = null;
        }
    }

    async sendFromPreview() {
        const pv = this.state.dispatchModal?.previewCard;
        if (!pv) return;
        await this.sendCard(pv.card, pv.subject, pv.text);
        this.closePreview();
    }

    setDispatchView(view) {
        if (this.state.dispatchModal) {
            this.state.dispatchModal.view = view;
        }
    }

    isLineChecked(card, lineId) {
        return card.lineIds.includes(lineId);
    }

    toggleCardAll(card) {
        const allIds = (this.state.data.lines || []).filter((l) => l.buy_qty > 0).map((l) => l.id);
        if (card.lineIds.length >= allIds.length) {
            card.lineIds.splice(0, card.lineIds.length);
        } else {
            card.lineIds.splice(0, card.lineIds.length, ...allIds);
        }
    }

    toggleCardCategory(card, group) {
        const gIds = group.lines.map((l) => l.id);
        const allIn = gIds.every((id) => card.lineIds.includes(id));
        if (allIn) {
            for (const id of gIds) {
                const idx = card.lineIds.indexOf(id);
                if (idx >= 0) card.lineIds.splice(idx, 1);
            }
        } else {
            for (const id of gIds) {
                if (!card.lineIds.includes(id)) card.lineIds.push(id);
            }
        }
    }

    isCatAllChecked(card, group) {
        return group.lines.length > 0 && group.lines.every((l) => card.lineIds.includes(l.id));
    }

    closeDispatchModal() {
        this.state.dispatchModal = null;
    }

    getLinesByIds(lineIds) {
        return (this.state.data.lines || []).filter((l) => lineIds.includes(l.id));
    }

    toggleCardLine(card, lineId) {
        const idx = card.lineIds.indexOf(lineId);
        if (idx >= 0) card.lineIds.splice(idx, 1);
        else card.lineIds.push(lineId);
    }

    _buildText(card, includeGost = true) {
        const picked = this.getLinesByIds(card.lineIds);
        const rows = picked.map((l, i) => {
            const nm = includeGost ? l.name : stripGost(l.name);
            const fmt = l.format ? ` (${l.format})` : "";
            return `${i + 1}. ${nm}${fmt} — ${fmtQty(l.buy_qty)} ${l.uom}`;
        });
        const tpl =
            this.state.data.templates?.rfq ||
            "Добрый день!\nПросим выставить счёт и уточнить наличие/сроки (заявка {po_name}):\n\n{items}\n\nС уважением, ПМК Парк";
        return tpl
            .replace(/\{po_name\}/g, this.state.data.po_name || "")
            .replace(/\{supplier\}/g, card.short || "")
            .replace(/\{items\}/g, rows.join("\n"));
    }

    async sendCard(card, customSubject = "", customText = "") {
        if (!card.lineIds.length) {
            this.notification.add(`Нет отмеченных позиций для ${card.short}`, { type: "warning" });
            return;
        }
        const text = (customText || this._buildText(card)).trim();
        const subject = (customSubject || `Запрос счёта ${this.state.data.po_name || ""} — ПМК Парк`).trim();
        card.sending = true;
        try {
            const res = await this.orm.call("purchase.order", "pmk_send_rfq_request", [
                [this.poId],
                card.sup.id,
                card.channel,
                card.lineIds,
                subject,
                text,
            ]);
            if (res?.ok) {
                card.sent = true;
                this.notification.add(res.message || `Отправлено: ${card.short}`, { type: "success" });
            } else {
                if (res?.fallback_copy) {
                    try {
                        await navigator.clipboard.writeText(text);
                    } catch {
                        // ignore clipboard errors
                    }
                    card.sent = true;
                }
                this.notification.add(res?.message || `Не удалось отправить для ${card.short}`, {
                    type: res?.fallback_copy ? "info" : "warning",
                });
            }
        } finally {
            card.sending = false;
        }
    }

    goToCompareTab() {
        this.closeDispatchModal();
        const tab = [...document.querySelectorAll('a[role="tab"], .nav-link')].find(
            (el) => el.textContent && el.textContent.includes("Сравнение счетов")
        );
        if (tab) tab.click();
    }
}

registry.category("view_widgets").add("pmk_catalog_po", { component: PmkCatalogPo });
