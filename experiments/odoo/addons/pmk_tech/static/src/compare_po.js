/** @odoo-module **/

import { Component, onWillStart, onWillUnmount, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

function fmtRub(val) {
    const n = Math.round(Number(val) || 0);
    return n.toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ") + " ₽";
}

function fmtQty(val) {
    const n = Number(val) || 0;
    return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, "").replace(".", ",");
}

function shortSupName(name) {
    return (name || "")
        .replace(/^(?:ООО|АО|ПАО|ГК|ИП|ТД)\s+/i, "")
        .split(",")[0]
        .split("(")[0]
        .replace(/^[«»"'\s]+|[«»"'\s]+$/g, "");
}

export class PmkPoCompareWidget extends Component {
    static template = "pmk_tech.PmkPoCompareWidget";
    static props = { ...standardWidgetProps };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.action = useService("action");

        this.state = useState({
            loading: true,
            busy: false,
            viewMode: "blocks", // "blocks" (по категориям) | "flat" (общая таблица)
            data: { lines: [], quotes: [], suppliers: [], recent_invoices: [], has_parsing: false },
            addPartnerId: "",
            addChannel: "mail",
            attachInvoiceId: "",
            editingCell: null, // { quoteId, lineId, price, note, offeredFormat, offeredQty }
            editingSvc: null, // { quoteId, partnerName, amount, note }
            ratingModal: null, // { partnerId, partnerName, crit }
            unmatchedModal: null, // { partnerName, invoiceId, invoiceName, fileName, lines }
            negotiateModal: null, // { quote, channel, attachQuoteId, competitorFiles, subject, text, editingTemplate, templateDraft, sending }
            pdfPreview: null, // { title, url, downloadUrl }
            rfqModal: null, // { supplierId, selectedLineIds, text }
            createdPos: null,
        });

        this._pollTimer = null;
        this._onOpenRfqEvent = (ev) => {
            if (ev?.detail?.poId === this.poId && !this.state.loading) {
                window.__pmkOpenRfqPoId = null;
                this.openRfqModal();
            }
        };
        window.addEventListener("pmk_open_rfq_modal", this._onOpenRfqEvent);

        onWillStart(async () => {
            await this.loadData();
            if (window.__pmkOpenRfqPoId === this.poId) {
                window.__pmkOpenRfqPoId = null;
                this.openRfqModal();
            }
        });

        onWillUnmount(() => {
            this._stopPoll();
            window.removeEventListener("pmk_open_rfq_modal", this._onOpenRfqEvent);
        });
    }

    get poId() {
        return this.props.record?.resId || false;
    }

    fmtRub(val) {
        return fmtRub(val);
    }

    fmtQty(val) {
        return fmtQty(val);
    }

    shortSup(name) {
        return shortSupName(name);
    }

    getCell(quote, lineId) {
        return quote?.cells?.[String(lineId)] || null;
    }

    get groupedLines() {
        const lines = this.state.data.lines || [];
        const cats = this.state.data.needed_cats || [];
        const groups = [];
        const seen = new Set();
        for (const cat of cats) {
            const items = lines.filter((l) => l.category === cat);
            if (items.length) {
                groups.push({ cat, lines: items });
                seen.add(cat);
            }
        }
        const rest = lines.filter((l) => !seen.has(l.category));
        if (rest.length) {
            groups.push({ cat: "Прочее", lines: rest });
        }
        return groups;
    }

    setViewMode(mode) {
        this.state.viewMode = mode;
    }

    /** Компактные блоки по категориям: в каждом блоке свои поставщики + вновь добавленные никогда не теряются */
    get groupedBlocks() {
        const quotes = this.state.data.quotes || [];
        const cmap = this.state.data.cat_suppliers || {};
        const supMap = Object.fromEntries((this.state.data.suppliers || []).map((s) => [s.id, s]));

        const matchSupToGroup = (supCats, group) => {
            const joined = (supCats || []).join(" ").toLowerCase();
            if (!joined) return false;
            if (group === "Тонкий лист (оцинковка и окрашенный)") return /тонк|оцинк|окраш|полимер|кров/.test(joined);
            if (group === "Лист г/к, х/к") return /лист/.test(joined);
            if (group === "Метизы") return /метиз|креп/.test(joined);
            if (group === "Металлопрокат") return /сорт|фасон|труб|прокат|арматур|угол|швел|двутавр/.test(joined);
            return false;
        };

        // Сначала определим, какие поставщики вообще попали хотя бы в одну категорию
        const assignedQuoteIds = new Set();
        const perBlock = this.groupedLines.map((grp) => {
            const catSupIds = new Set(cmap[grp.cat] || []);
            const lineIds = new Set(grp.lines.map((l) => l.id));
            const matching = quotes.filter((q) => {
                if (catSupIds.has(q.partner_id)) return true;
                for (const lid of lineIds) {
                    const c = q.cells?.[String(lid)];
                    if (c && c.price_total > 0) return true;
                }
                const sup = supMap[q.partner_id];
                if (sup && matchSupToGroup(sup.supply_cats, grp.cat)) return true;
                return false;
            });
            for (const q of matching) assignedQuoteIds.add(q.id);
            return { cat: grp.cat, lines: grp.lines, matching };
        });

        // Поставщики, не попавшие ни в одну категорию (например, только что добавленный новый поставщик без категорий),
        // показываются во всех блоках, чтобы не теряться из вида!
        const orphanQuotes = quotes.filter((q) => !assignedQuoteIds.has(q.id));

        return perBlock.map((b) => {
            const merged = [...b.matching];
            for (const oq of orphanQuotes) {
                if (!merged.some((x) => x.id === oq.id)) merged.push(oq);
            }
            return {
                cat: b.cat,
                lines: b.lines,
                quotes: merged.length ? merged : quotes,
            };
        });
    }

    get quoteFiles() {
        return (this.state.data.quotes || [])
            .filter((q) => q.file_url || q.attachment_id || q.file_name)
            .map((q) => ({
                id: q.id,
                partner: shortSupName(q.partner_name),
                label: q.invoice_number ? `Счёт №${q.invoice_number}` : (q.file_name || "Счёт.pdf"),
                fileName: q.file_name || "",
                fileUrl: q.file_url || "",
                attachmentId: q.attachment_id,
                invoiceId: q.invoice_id,
            }));
    }

    fmtWeight(kg) {
        const w = Number(kg) || 0;
        if (w <= 0) return "0 кг";
        if (w >= 1000) {
            return (w / 1000).toFixed(2).replace(".", ",") + " т";
        }
        return (Math.round(w * 10) / 10).toString().replace(".", ",") + " кг";
    }

    get totalWeightKg() {
        const w = (this.state.data.lines || []).reduce((acc, l) => acc + (Number(l.weight_kg) || 0), 0);
        return Math.round(w * 10) / 10;
    }

    cleanMatName(name) {
        return (name || "")
            .replace(/(?:^|\s+)(?:ГОСТ(?:\s+Р)?|ТУ)\s*[\d.\-]+/gi, " ")
            .replace(/\s{2,}/g, " ")
            .replace(/\s+\(/g, " (")
            .trim();
    }

    openQuoteFile(q) {
        const baseUrl = q.file_url || (q.attachment_id ? `/web/content/${q.attachment_id}` : "");
        if (!baseUrl) return;
        const label = q.invoice_number ? `Счёт №${q.invoice_number}` : (q.file_name || "Счёт.pdf");
        this.state.pdfPreview = {
            title: `${shortSupName(q.partner_name)} — ${label}`,
            url: `${baseUrl}?download=false`,
            downloadUrl: `${baseUrl}?download=true`,
        };
    }

    openPdfPreview(file) {
        const baseUrl = file.fileUrl || (file.attachmentId ? `/web/content/${file.attachmentId}` : "");
        if (!baseUrl) return;
        this.state.pdfPreview = {
            title: `${file.partner} — ${file.label}`,
            url: `${baseUrl}?download=false`,
            downloadUrl: `${baseUrl}?download=true`,
        };
    }

    closePdfPreview() {
        this.state.pdfPreview = null;
    }

    _startPoll() {
        if (this._pollTimer) return;
        this._pollTimer = setInterval(async () => {
            if (!this.poId) return;
            try {
                const data = await this.orm.call("purchase.order", "pmk_compare_get_data", [[this.poId]]);
                this.state.data = data;
                if (!data.has_parsing) {
                    this._stopPoll();
                    this.notification.add("AI завершил распознавание счёта поставщика", { type: "success" });
                }
            } catch {
                this._stopPoll();
            }
        }, 3500);
    }

    _stopPoll() {
        if (this._pollTimer) {
            clearInterval(this._pollTimer);
            this._pollTimer = null;
        }
    }

    async loadData() {
        if (!this.poId) {
            this.state.loading = false;
            return;
        }
        try {
            const data = await this.orm.call("purchase.order", "pmk_compare_get_data", [[this.poId]]);
            this.state.data = data;
            if (!this.state.addPartnerId && data.suppliers.length) {
                this.state.addPartnerId = String(data.suppliers[0].id);
            }
            if (data.has_parsing) {
                this._startPoll();
            } else {
                this._stopPoll();
            }
        } catch (err) {
            this.notification.add("Не удалось загрузить матрицу сравнения: " + (err.message || err), { type: "danger" });
        } finally {
            this.state.loading = false;
        }
    }

    async onQuickAddSupplier(ev) {
        const sid = Number(ev.target.value || 0);
        ev.target.value = "";
        if (!this.poId || !sid) return;
        const sup = (this.state.data.suppliers || []).find((s) => s.id === sid);
        const chan = sup?.channel || "mail";
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call(
                "purchase.order",
                "pmk_compare_add_supplier",
                [[this.poId], sid, chan]
            );
        } finally {
            this.state.busy = false;
        }
    }

    async onAddSupplier() {
        if (!this.poId || !this.state.addPartnerId) {
            this.notification.add("Выберите поставщика из списка", { type: "warning" });
            return;
        }
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call(
                "purchase.order",
                "pmk_compare_add_supplier",
                [[this.poId], Number(this.state.addPartnerId), this.state.addChannel]
            );
        } finally {
            this.state.busy = false;
        }
    }

    async onAttachInvoice() {
        if (!this.poId || !this.state.attachInvoiceId) return;
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call(
                "purchase.order",
                "pmk_compare_attach_invoice",
                [[this.poId], Number(this.state.attachInvoiceId)]
            );
            this.state.attachInvoiceId = "";
            this.notification.add("Распознанный счёт добавлен в таблицу сравнения", { type: "success" });
        } finally {
            this.state.busy = false;
        }
    }

    onTriggerFileUpload() {
        const inp = document.getElementById("pmk-compare-file-input-" + this.poId);
        if (inp) inp.click();
    }

    async onFileSelected(ev) {
        const file = ev.target.files?.[0];
        ev.target.value = "";
        if (!file || !this.poId) return;

        this.state.busy = true;
        try {
            const b64 = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => {
                    const res = String(reader.result || "");
                    resolve(res.includes(",") ? res.split(",")[1] : res);
                };
                reader.onerror = reject;
                reader.readAsDataURL(file);
            });
            this.state.data = await this.orm.call(
                "purchase.order",
                "pmk_compare_upload_invoice",
                [[this.poId], this.state.addPartnerId ? Number(this.state.addPartnerId) : false, b64, file.name, this.state.addChannel]
            );
            this.notification.add(`Файл «${file.name}» отправлен на AI-распознавание (поставщик определится автоматически по счёту)…`, { type: "info" });
            if (this.state.data.has_parsing) {
                this._startPoll();
            }
        } catch (err) {
            this.notification.add("Ошибка загрузки файла: " + (err.message || err), { type: "danger" });
        } finally {
            this.state.busy = false;
        }
    }

    async onSelectCell(quoteId, lineId) {
        const q = this.state.data.quotes.find((x) => x.id === quoteId);
        const cell = q?.cells?.[String(lineId)];
        if (!cell || !(cell.price_total > 0)) {
            this.openEditCell(quoteId, lineId);
            return;
        }
        this.state.data = await this.orm.call(
            "purchase.order",
            "pmk_compare_select_cell",
            [[this.poId], quoteId, lineId]
        );
    }

    getFormatsForCategory(category) {
        if (category === "Лист г/к, х/к" || category === "Тонкий лист (оцинковка и окрашенный)") {
            return this.state.data.sheet_formats || ["1250×2500", "1500×3000", "1500×6000", "2000×6000", "Бухта 1250"];
        }
        if (category === "Металлопрокат") {
            return this.state.data.linear_formats || ["Хлыст 6 м", "Хлыст 11,7 м", "Хлыст 12 м"];
        }
        return [];
    }

    openEditCell(quoteId, lineId, ev) {
        if (ev) ev.stopPropagation();
        const q = this.state.data.quotes.find((x) => x.id === quoteId);
        const line = (this.state.data.lines || []).find((l) => l.id === lineId);
        const cell = q?.cells?.[String(lineId)];
        const existingFmt = cell?.offered_format || "";
        const presets = this.getFormatsForCategory(line?.category || "");
        const formatChoice = !existingFmt ? "" : presets.includes(existingFmt) ? existingFmt : "__custom__";
        this.state.editingCell = {
            quoteId,
            lineId,
            lineName: line?.name || "",
            presets,
            formatChoice,
            price: cell?.price_total ? String(cell.price_total) : "",
            note: cell?.note || "",
            offeredFormat: existingFmt,
            offeredQty: cell?.offered_qty ? String(cell.offered_qty) : "",
            saveToBase: true,
        };
    }

    onFormatChoiceChange(ev) {
        const ed = this.state.editingCell;
        if (!ed) return;
        const val = ev.target.value;
        ed.formatChoice = val;
        if (val === "") {
            ed.offeredFormat = "";
        } else if (val !== "__custom__") {
            ed.offeredFormat = val;
        }
    }

    openEditSvc(quote) {
        this.state.editingSvc = {
            quoteId: quote.id,
            partnerName: quote.partner_name,
            amount: quote.extra_services_total ? String(quote.extra_services_total) : "",
            note: quote.extra_services_note || "",
        };
    }

    closeEditSvc() {
        this.state.editingSvc = null;
    }

    async saveEditSvc() {
        const ed = this.state.editingSvc;
        if (!ed || !this.poId) return;
        const val = parseFloat(String(ed.amount || "0").replace(/\s+/g, "").replace(",", ".")) || 0;
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call(
                "purchase.order",
                "pmk_compare_set_extra_services",
                [[this.poId], ed.quoteId, val, ed.note || ""]
            );
            this.state.editingSvc = null;
        } finally {
            this.state.busy = false;
        }
    }

    closeEditCell() {
        this.state.editingCell = null;
    }

    async saveEditCell() {
        const ed = this.state.editingCell;
        if (!ed || !this.poId) return;
        const val = parseFloat(String(ed.price || "0").replace(/\s+/g, "").replace(",", ".")) || 0;
        const offQty = parseFloat(String(ed.offeredQty || "0").replace(/\s+/g, "").replace(",", ".")) || 0;
        const fmt = ed.formatChoice === "__custom__" ? (ed.offeredFormat || "") : (ed.formatChoice || "");
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call(
                "purchase.order",
                "pmk_compare_set_cell",
                [[this.poId], ed.quoteId, ed.lineId, val, ed.note || "", fmt, offQty, !!ed.saveToBase]
            );
            if (val > 0 && ed.saveToBase) {
                this.notification.add("Цена сохранена в заявке и в базе «Цены поставщиков»", { type: "success" });
            }
            this.state.editingCell = null;
        } finally {
            this.state.busy = false;
        }
    }

    openUnmatchedModal(quote, ev) {
        if (ev) ev.stopPropagation();
        this.state.unmatchedModal = {
            partnerName: quote.partner_name,
            invoiceId: quote.invoice_id,
            invoiceName: quote.invoice_name || quote.file_name,
            fileName: quote.file_name,
            lines: quote.unmatched_lines || [],
        };
    }

    closeUnmatchedModal() {
        this.state.unmatchedModal = null;
    }

    openNegotiateModal(quote, ev) {
        if (ev) ev.stopPropagation();
        const lines = this.state.data.lines || [];
        const quotes = this.state.data.quotes || [];
        const itemsText = [];
        for (const l of lines) {
            const myCell = quote.cells?.[String(l.id)];
            const myP = myCell?.price_total || 0;
            const otherPrices = quotes
                .filter((oq) => oq.id !== quote.id)
                .map((oq) => oq.cells?.[String(l.id)]?.price_total || 0)
                .filter((p) => p > 0);
            const bestOther = otherPrices.length ? Math.min(...otherPrices) : 0;
            if (myP > 0 && bestOther > 0 && myP > bestOther) {
                itemsText.push(
                    `• ${l.name} — у конкурентов ${fmtRub(bestOther)} (у вас ${fmtRub(myP)})`
                );
            }
        }
        if (!itemsText.length) {
            for (const l of lines) {
                const myP = quote.cells?.[String(l.id)]?.price_total || 0;
                if (myP > 0) {
                    itemsText.push(`• ${l.name} — ваша цена ${fmtRub(myP)}, просим рассмотреть скидку`);
                }
            }
        }
        const tpl =
            this.state.data.templates?.negotiate ||
            "Добрый день!\nПо заявке {po_name} сравнили предложения — по позициям ниже у конкурентов есть цена дешевле:\n\n{items}\n\nСможете перебить цену? Готовы оперативно оплатить счёт.\n\nС уважением, ПМК Парк";
        const body = tpl
            .replace(/\{po_name\}/g, this.state.data.po_name || "")
            .replace(/\{supplier\}/g, shortSupName(quote.partner_name))
            .replace(/\{items\}/g, itemsText.join("\n") || "• Просим рассмотреть скидку по счёту");

        const competitorFiles = quotes
            .filter((oq) => oq.id !== quote.id && oq.has_file)
            .map((oq) => ({
                quoteId: oq.id,
                label: `${shortSupName(oq.partner_name)} — ${oq.file_name || oq.invoice_name || "счёт.pdf"}`,
            }));

        this.state.negotiateModal = {
            quote,
            channel: quote.channel || "mail",
            attachQuoteId: competitorFiles.length ? String(competitorFiles[0].quoteId) : "",
            competitorFiles,
            subject: `Уточнение цены по заявке ${this.state.data.po_name || ""} — ПМК Парк`,
            text: body,
            editingTemplate: false,
            templateDraft: tpl,
            sending: false,
        };
    }

    closeNegotiateModal() {
        this.state.negotiateModal = null;
    }

    toggleNegotiateTemplate() {
        const m = this.state.negotiateModal;
        if (!m) return;
        m.editingTemplate = !m.editingTemplate;
    }

    async saveNegotiateTemplate() {
        const m = this.state.negotiateModal;
        if (!m || !m.templateDraft.trim()) return;
        await this.orm.call("purchase.order", "pmk_rfq_save_template", ["negotiate", m.templateDraft]);
        if (!this.state.data.templates) this.state.data.templates = {};
        this.state.data.templates.negotiate = m.templateDraft.trim();
        m.editingTemplate = false;
        this.notification.add("Шаблон отторговки сохранён для всех менеджеров", { type: "success" });
        // Пересоберём текст по новому шаблону
        this.openNegotiateModal(m.quote);
    }

    async sendNegotiate() {
        const m = this.state.negotiateModal;
        if (!m || !this.poId) return;
        m.sending = true;
        try {
            const res = await this.orm.call("purchase.order", "pmk_send_rfq_request", [
                [this.poId],
                m.quote.partner_id,
                m.channel,
                [],
                m.subject,
                m.text,
                m.attachQuoteId ? Number(m.attachQuoteId) : false,
            ]);
            if (res?.ok) {
                this.notification.add(res.message || "Запрос на отторговку отправлен", { type: "success" });
                this.state.negotiateModal = null;
            } else {
                if (res?.fallback_copy) {
                    try {
                        await navigator.clipboard.writeText(m.text);
                    } catch {
                        // ignore
                    }
                }
                this.notification.add(res?.message || "Текст скопирован в буфер", {
                    type: res?.fallback_copy ? "info" : "warning",
                });
                this.state.negotiateModal = null;
            }
        } finally {
            m.sending = false;
        }
    }

    openSupplierInvoice(invId) {
        if (!invId) return;
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "pmk.supplier.invoice",
            res_id: invId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    async onToggleStock(stockId, lineId) {
        if (!this.poId) return;
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call(
                "purchase.order",
                "pmk_compare_toggle_stock",
                [[this.poId], stockId, lineId]
            );
        } finally {
            this.state.busy = false;
        }
    }

    _buildRfqTextForSupplier(supId, lineIds) {
        const picked = this.state.data.lines.filter((l) => lineIds.includes(l.id) && l.buy_qty > 0);
        const rows = picked.map((l, i) => {
            const fmt = l.format ? ` (${l.format})` : "";
            return `${i + 1}. ${l.name}${fmt} — ${fmtQty(l.buy_qty)} ${l.uom}`;
        });
        return `Добрый день!\nПросим выставить счёт и уточнить наличие/сроки (заявка ${this.state.data.po_name || ""}):\n\n${rows.join("\n")}\n\nС уважением, ПМК Парк`;
    }

    openRfqModal() {
        const sugIds = this.state.data.suggested_supplier_ids || [];
        const cols = [];
        const matrix = {}; // { [supId]: [lineId, ...] }
        const supMap = Object.fromEntries(this.state.data.suppliers.map((s) => [s.id, s]));

        for (const sid of sugIds) {
            const s = supMap[sid];
            if (!s) continue;
            cols.push({
                id: s.id,
                name: s.name,
                phone: s.phone || "",
                email: s.email || "",
                channel: s.channel || "mail",
                supply_cats: s.supply_cats || [],
                rating_label: s.rating_label || "—",
                sent: false,
            });
            // Предвыставляем галочки строго по категориям поставщика
            matrix[s.id] = this.state.data.lines
                .filter((l) => l.buy_qty > 0 && (s.supply_cats.includes(l.category) || !s.supply_cats.length))
                .map((l) => l.id);
        }

        this.state.rfqModal = {
            cols,
            matrix,
            addSupId: "",
            previewSupId: cols.length ? cols[0].id : null,
        };
    }

    closeRfqModal() {
        this.state.rfqModal = null;
    }

    rfqAddSupplierCol() {
        const m = this.state.rfqModal;
        if (!m || !m.addSupId) return;
        const sid = Number(m.addSupId);
        if (m.cols.some((c) => c.id === sid)) {
            m.addSupId = "";
            return;
        }
        const s = this.state.data.suppliers.find((x) => x.id === sid);
        if (!s) return;
        m.cols.push({
            id: s.id,
            name: s.name,
            phone: s.phone || "",
            email: s.email || "",
            channel: s.channel || "mail",
            supply_cats: s.supply_cats || [],
            rating_label: s.rating_label || "—",
            sent: false,
        });
        m.matrix[s.id] = this.state.data.lines
            .filter((l) => l.buy_qty > 0 && (s.supply_cats.includes(l.category) || !s.supply_cats.length))
            .map((l) => l.id);
        m.addSupId = "";
        if (!m.previewSupId) m.previewSupId = s.id;
    }

    rfqRemoveCol(supId) {
        const m = this.state.rfqModal;
        if (!m) return;
        m.cols = m.cols.filter((c) => c.id !== supId);
        delete m.matrix[supId];
        if (m.previewSupId === supId) {
            m.previewSupId = m.cols.length ? m.cols[0].id : null;
        }
    }

    rfqIsChecked(supId, lineId) {
        const arr = this.state.rfqModal?.matrix?.[supId] || [];
        return arr.includes(lineId);
    }

    rfqToggleCell(supId, lineId) {
        const m = this.state.rfqModal;
        if (!m) return;
        if (!m.matrix[supId]) m.matrix[supId] = [];
        const idx = m.matrix[supId].indexOf(lineId);
        if (idx >= 0) m.matrix[supId].splice(idx, 1);
        else m.matrix[supId].push(lineId);
        m.previewSupId = supId;
    }

    rfqColCount(supId) {
        return (this.state.rfqModal?.matrix?.[supId] || []).length;
    }

    async rfqSendCol(col) {
        const m = this.state.rfqModal;
        if (!m) return;
        const lineIds = m.matrix[col.id] || [];
        if (!lineIds.length) {
            this.notification.add(`Отметьте хотя бы одну позицию для ${col.name}`, { type: "warning" });
            return;
        }
        const text = this._buildRfqTextForSupplier(col.id, lineIds);

        // Регистрируем поставщика в таблице «Сравнение счетов» (чтобы ждал счёт)
        this.state.data = await this.orm.call(
            "purchase.order",
            "pmk_compare_add_supplier",
            [[this.poId], col.id, col.channel]
        );
        col.sent = true;

        if (col.channel === "whatsapp") {
            let digits = (col.phone || "").replace(/\D/g, "");
            if (digits.length === 11 && digits.startsWith("8")) digits = "7" + digits.slice(1);
            const url = digits
                ? `https://wa.me/${digits}?text=${encodeURIComponent(text)}`
                : `https://wa.me/?text=${encodeURIComponent(text)}`;
            window.open(url, "_blank");
            this.notification.add(`Открыт WhatsApp для ${col.name} (${lineIds.length} поз.)`, { type: "success" });
        } else if (col.channel === "mail") {
            const subj = `Запрос счёта ${this.state.data.po_name || ""} — ПМК Парк`;
            window.location.href = `mailto:${encodeURIComponent(col.email || "")}?subject=${encodeURIComponent(subj)}&body=${encodeURIComponent(text)}`;
            this.notification.add(`Открыто письмо для ${col.name} (${lineIds.length} поз.)`, { type: "success" });
        } else {
            try {
                await navigator.clipboard.writeText(text);
                this.notification.add(`Запрос для ${col.name} (${lineIds.length} поз.) скопирован — вставьте в ${col.channel === "max" ? "Max" : "Telegram"}`, { type: "success" });
            } catch {
                this.notification.add(`Поставщик ${col.name} добавлен в сравнение`, { type: "info" });
            }
        }
    }

    async onAutoBest() {
        if (!this.poId) return;
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call("purchase.order", "pmk_compare_auto_best", [[this.poId]]);
            this.notification.add("Выбраны минимальные цены по каждой позиции", { type: "success" });
        } finally {
            this.state.busy = false;
        }
    }

    async onRemoveQuote(quoteId, ev) {
        if (ev) ev.stopPropagation();
        this.state.busy = true;
        try {
            this.state.data = await this.orm.call("purchase.order", "pmk_compare_remove_quote", [[this.poId], quoteId]);
        } finally {
            this.state.busy = false;
        }
    }

    openRatingModal(quote, ev) {
        if (ev) ev.stopPropagation();
        this.state.ratingModal = {
            partnerId: quote.partner_id,
            partnerName: quote.partner_name,
            crit: { ...quote.crit },
        };
    }

    closeRatingModal() {
        this.state.ratingModal = null;
    }

    async setRatingField(field, value) {
        if (!this.state.ratingModal) return;
        this.state.ratingModal.crit[field] = value;
        const payload = {};
        payload[field] = value;
        this.state.data = await this.orm.call(
            "purchase.order",
            "pmk_compare_update_rating",
            [[this.poId], this.state.ratingModal.partnerId, payload]
        );
        const updated = this.state.data.quotes.find((q) => q.partner_id === this.state.ratingModal.partnerId);
        if (updated) {
            this.state.ratingModal.crit = { ...updated.crit };
        }
    }

    async onCreatePos() {
        if (!this.poId) return;
        this.state.busy = true;
        try {
            const res = await this.orm.call("purchase.order", "pmk_compare_create_pos", [[this.poId]]);
            this.state.createdPos = res.created || [];
            this.notification.add(`Создано заказов поставщикам: ${this.state.createdPos.length}`, { type: "success" });
        } catch (err) {
            this.notification.add(err.data?.message || err.message || "Ошибка создания заказов", { type: "warning" });
        } finally {
            this.state.busy = false;
        }
    }

    openPo(poId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "purchase.order",
            res_id: poId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    getMinPriceForLine(lineId) {
        const prices = this.state.data.quotes
            .map((q) => q.cells?.[String(lineId)]?.price_total || 0)
            .filter((p) => p > 0);
        return prices.length > 1 ? Math.min(...prices) : 0;
    }

    getQuoteSum(quote) {
        let sum = 0;
        let cnt = 0;
        let weightKg = 0;
        for (const l of this.state.data.lines) {
            const p = quote.cells?.[String(l.id)]?.price_total || 0;
            if (p > 0) {
                sum += p;
                cnt++;
                weightKg += Number(l.weight_kg) || 0;
            }
        }
        const svc = Number(quote.extra_services_total || 0);
        return { sum: sum + svc, metalSum: sum, svc, cnt, weightKg: Math.round(weightKg * 10) / 10 };
    }

    get summary() {
        const bySup = {};
        const usedQuotes = new Set();
        let totalSel = 0;
        let totalSvc = 0;
        let worstSel = 0;
        let negotiatedSaved = 0;
        let covered = 0;
        for (const l of this.state.data.lines) {
            const prices = [];
            for (const q of this.state.data.quotes) {
                const c = q.cells?.[String(l.id)];
                if (c && c.price_total > 0) {
                    prices.push(c.price_total);
                    if (c.is_selected) {
                        totalSel += c.price_total;
                        covered++;
                        if (c.initial_price_total > c.price_total) {
                            negotiatedSaved += c.initial_price_total - c.price_total;
                        }
                        if (!bySup[q.partner_name]) {
                            bySup[q.partner_name] = { name: shortSupName(q.partner_name), sum: 0, weightKg: 0, cnt: 0 };
                        }
                        bySup[q.partner_name].sum += c.price_total;
                        bySup[q.partner_name].weightKg += Number(l.weight_kg) || 0;
                        bySup[q.partner_name].cnt += 1;
                        usedQuotes.add(q);
                    }
                }
            }
            if (prices.length) worstSel += Math.max(...prices);
        }
        for (const q of usedQuotes) {
            const svc = Number(q.extra_services_total || 0);
            if (svc > 0) {
                totalSel += svc;
                totalSvc += svc;
                if (bySup[q.partner_name]) bySup[q.partner_name].sum += svc;
            }
        }
        return {
            totalSel,
            totalSvc,
            saved: Math.max(0, worstSel - (totalSel - totalSvc)),
            negotiatedSaved: Math.round(negotiatedSaved),
            covered,
            totalLines: this.state.data.lines.length,
            bySup: Object.values(bySup).map((b) => ({ ...b, weightKg: Math.round(b.weightKg * 10) / 10 })),
        };
    }
}

registry.category("view_widgets").add("pmk_po_compare", {
    component: PmkPoCompareWidget,
});
