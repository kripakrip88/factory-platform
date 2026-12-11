/** @odoo-module **/
/**
 * Панель ассистента (18.10.2026): кнопка ✦ в верхней панели, чат справа.
 *
 * Прототип принят Антоном 18.10 («кайф. пусть сотрудники видят лимиты и расходы»). Сервер —
 * pmk.ai.chat.ask(вопрос, история, открытый документ), только чтение. Разговор живёт, пока
 * открыта вкладка: панель — пункт systray, при переходах между разделами не пересоздаётся.
 * Ссылки в ответе вида [СД-0112](rec:crm.lead:12) открывают документ. Сервисы — env.services
 * (грабля шага 31: useService вешал вид).
 */
import { Component, markup, onMounted, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";

const HEIGHT_STORAGE_KEY = "pmk_ai_drawer_height";
const WIDTH_STORAGE_KEY = "pmk_ai_drawer_width";
const DOCK_STORAGE_KEY = "pmk_ai_dock";
const DOCK_VALUES = ["top", "bottom", "left", "right"];

function loadNum(key, fallback, minVal, maxVal) {
    try {
        const raw = Number(window.localStorage.getItem(key));
        if (raw >= minVal && raw <= maxVal) return raw;
    } catch {
        // ignore storage errors
    }
    return fallback;
}
function loadDock() {
    try {
        const raw = window.localStorage.getItem(DOCK_STORAGE_KEY);
        if (DOCK_VALUES.includes(raw)) return raw;
    } catch {
        // ignore storage errors
    }
    return "top";
}

const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const inline = (s) => s
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/(^|\s)_(.+?)_(?=\s|$)/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\(rec:([a-z0-9_.]+):(\d+)\)/g,
        '<a href="#" class="o_pmk_ai__rec" data-model="$2" data-id="$3">$1</a>');

/** Узкий Markdown (таблицы «| … |» — 18.10, ассистент отвечает ими по ценам): **жирный**, _курсив_, списки «- », ссылки rec:модель:id. Всё прочее — текст. */
export function renderAnswer(text) {
    const lines = esc(text || "").split("\n");
    const html = [];
    let list = false;
    let table = false;
    for (const raw of lines) {
        const cells = raw.trim().match(/^\|(.+)\|$/);
        if (cells) {
            const parts = cells[1].split("|").map((c) => c.trim());
            if (parts.every((c) => /^:?-{2,}:?$/.test(c))) continue;   // строка-разделитель
            const row = parts.map((c) => inline(c));
            if (!table) { html.push('<table class="o_pmk_ai__tbl"><tr>' + row.map((c) => "<th>" + c + "</th>").join("") + "</tr>"); table = true; }
            else html.push("<tr>" + row.map((c) => "<td>" + c + "</td>").join("") + "</tr>");
            continue;
        }
        if (table) { html.push("</table>"); table = false; }
        let line = inline(raw);
        const item = line.match(/^\s*[-•*]\s+(.*)$/);
        if (item) {
            if (!list) { html.push("<ul>"); list = true; }
            html.push("<li>" + item[1] + "</li>");
            continue;
        }
        if (list) { html.push("</ul>"); list = false; }
        html.push(line.trim() ? "<p>" + line + "</p>" : "");
    }
    if (list) html.push("</ul>");
    if (table) html.push("</table>");
    return markup(html.join(""));
}

export class PmkAiPanel extends Component {
    static template = "pmk_ai.Panel";
    static props = {};

    setup() {
        this.orm = this.env.services.orm;
        this.action = this.env.services.action;
        this.state = useState({
            open: false, busy: false, items: [], status: null, text: "", context: null,
            dock: loadDock(),
            height: loadNum(HEIGHT_STORAGE_KEY, 320, 180, 900),
            width: loadNum(WIDTH_STORAGE_KEY, 440, 320, 960),
            topOffset: 113,
            resizing: false,
            threadId: false, threadName: "", threads: [], showList: false,
            files: [], dragging: false, fileError: "",
        });
        this.input = useRef("input");
        this.list = useRef("list");
        this.fileInput = useRef("fileInput");
        this.btnHost = useRef("btnHost");
        this.panHost = useRef("panHost");
        this.loaded = false;
        this._syncQueued = false;
        this._onUiChange = () => this.scheduleSyncHosts();

        onMounted(() => {
            // Сохраняем прямые ссылки на DOM-узлы: при переключении на «Почту»
            // Odoo удаляет .o_menu_sections из DOM вместе с вложенным btnHost,
            // и useRef.el обнулился бы, а прямые ссылки позволяют перенести их
            // в .o_mail_client_topbar и обратно без потери состояния.
            this._btnEl = this.btnHost.el;
            this._panEl = this.panHost.el;
            this.syncHosts();
            this.env.bus.addEventListener("ACTION_MANAGER:UI-UPDATED", this._onUiChange);
            this.env.bus.addEventListener("MENUS:APP-CHANGED", this._onUiChange);
            window.addEventListener("resize", this._onUiChange);
            this._mo = new MutationObserver(() => this.scheduleSyncHosts());
            const root = document.querySelector(".o_web_client") || document.body;
            this._mo.observe(root, { childList: true, subtree: true });
        });

        onWillUnmount(() => {
            this.env.bus.removeEventListener("ACTION_MANAGER:UI-UPDATED", this._onUiChange);
            this.env.bus.removeEventListener("MENUS:APP-CHANGED", this._onUiChange);
            window.removeEventListener("resize", this._onUiChange);
            if (this._mo) this._mo.disconnect();
            if (this._btnEl) this._btnEl.remove();
            if (this._panEl) this._panEl.remove();
            this.clearBodyClasses();
        });
    }

    clearBodyClasses() {
        document.body.classList.remove(
            "pmk-ai-open",
            "pmk-ai-dock-top",
            "pmk-ai-dock-bottom",
            "pmk-ai-dock-left",
            "pmk-ai-dock-right"
        );
        document.documentElement.style.removeProperty("--pmk-ai-offset");
    }

    setDock(pos) {
        if (!DOCK_VALUES.includes(pos) || this.state.dock === pos) return;
        this.state.dock = pos;
        try {
            window.localStorage.setItem(DOCK_STORAGE_KEY, pos);
        } catch {
            // ignore storage errors
        }
        this.syncHosts();
    }

    applyOffsetVar() {
        if (!this.state.open || this.state.dock === "top") {
            document.documentElement.style.removeProperty("--pmk-ai-offset");
            return;
        }
        const px = this.state.dock === "bottom"
            ? this.state.height + 16
            : this.state.width + 24;
        document.documentElement.style.setProperty("--pmk-ai-offset", `${px}px`);
    }

    get slotStyle() {
        if (!this.state.open) return "";
        if (this.state.dock === "left" || this.state.dock === "right") {
            return `top:${this.state.topOffset}px;width:${this.state.width}px;`;
        }
        return "";
    }

    get panStyle() {
        if (this.state.dock === "top" || this.state.dock === "bottom") {
            return `height:${this.state.height}px;`;
        }
        return "height:100%;";
    }

    scheduleSyncHosts() {
        if (this._syncQueued) return;
        this._syncQueued = true;
        requestAnimationFrame(() => {
            this._syncQueued = false;
            this.syncHosts();
        });
    }

    /** Переносим кнопку «✦ Ассистент» в полосу 2-го уровня, а слот — под неё (top) или в body (bottom/left/right). */
    syncHosts() {
        const btnEl = this._btnEl || this.btnHost.el;
        const panEl = this._panEl || this.panHost.el;
        if (!btnEl || !panEl) return;

        const mailTopbar = document.querySelector(".o_mail_client.pmk-next > .o_mail_client_topbar");
        const navSections = document.querySelector("header.o_navbar .o_menu_sections");
        const targetBar = mailTopbar || (navSections && getComputedStyle(navSections).display !== "none" ? navSections : null);

        document.querySelectorAll(".pmk-ai-bar-open").forEach((el) => {
            if (el !== targetBar || !this.state.open || this.state.dock !== "top") {
                el.classList.remove("pmk-ai-bar-open");
            }
        });

        this.clearBodyClasses();
        if (this.state.open && targetBar) {
            document.body.classList.add("pmk-ai-open", `pmk-ai-dock-${this.state.dock}`);
        }
        this.applyOffsetVar();

        if (!targetBar) return;
        if (btnEl.parentElement !== targetBar) {
            targetBar.appendChild(btnEl);
        }

        if (this.state.dock === "top") {
            if (panEl.previousElementSibling !== targetBar) {
                targetBar.after(panEl);
            }
            targetBar.classList.toggle("pmk-ai-bar-open", this.state.open);
        } else {
            const barRect = targetBar.getBoundingClientRect();
            const nextTop = Math.max(46, Math.round(barRect.bottom) + 8);
            if (Math.abs(this.state.topOffset - nextTop) >= 1) {
                this.state.topOffset = nextTop;
            }
            const hostParent = document.querySelector(".o_web_client") || document.body;
            if (panEl.parentElement !== hostParent) {
                hostParent.appendChild(panEl);
            }
        }
    }

    onResizeStart(ev) {
        ev.preventDefault();
        const dock = this.state.dock;
        const startX = ev.clientX;
        const startY = ev.clientY;
        const startH = this.state.height;
        const startW = this.state.width;
        this.state.resizing = true;
        const onMove = (e) => {
            if (dock === "top" || dock === "bottom") {
                const maxH = Math.max(240, Math.round(window.innerHeight * 0.72));
                const delta = dock === "top" ? (e.clientY - startY) : (startY - e.clientY);
                this.state.height = Math.max(180, Math.min(maxH, Math.round(startH + delta)));
            } else {
                const maxW = Math.max(360, Math.round(window.innerWidth * 0.6));
                const delta = dock === "left" ? (e.clientX - startX) : (startX - e.clientX);
                this.state.width = Math.max(320, Math.min(maxW, Math.round(startW + delta)));
            }
            this.applyOffsetVar();
        };
        const onUp = () => {
            this.state.resizing = false;
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
            try {
                window.localStorage.setItem(HEIGHT_STORAGE_KEY, String(this.state.height));
                window.localStorage.setItem(WIDTH_STORAGE_KEY, String(this.state.width));
            } catch {
                // ignore storage errors
            }
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
    }

    currentContext() {
        const ctrl = this.action.currentController;
        const props = (ctrl && ctrl.props) || {};
        const title = (ctrl && (ctrl.displayName || (ctrl.action && ctrl.action.name))) || "";
        let id = props.resId;
        if (!id && props.resModel) {
            const m = window.location.pathname.match(/\/(\d+)(?:\/)?$/);
            id = m ? Number(m[1]) : false;
        }
        // Открыта запись — её название из заголовка вкладки («(53) СМ-00035» → «СМ-00035»).
        const docTitle = (document.title || "").replace(/^\(\d+\)\s*/, "").trim();
        return { model: props.resModel || false, id: id || false,
                 title: id && docTitle && docTitle !== "Odoo" ? docTitle : title };
    }

    async toggle() {
        this.state.open = !this.state.open;
        this.syncHosts();
        if (!this.state.open) return;
        this.state.context = this.currentContext();
        if (!this.loaded) {
            // Первое открытие во вкладке — последний диалог с сервера (после F5 и в новой вкладке).
            this.loaded = true;
            this.state.threads = await this.orm.call("pmk.ai.chat", "threads", []);
            if (this.state.threads.length) {
                await this.openThread(this.state.threads[0].id);
            }
        }
        if (!this.state.status) {
            this.state.status = await this.orm.call("pmk.ai.chat", "get_status", []);
        }
        setTimeout(() => this.input.el && this.input.el.focus(), 50);
    }

    scrollDown() {
        setTimeout(() => { if (this.list.el) this.list.el.scrollTop = this.list.el.scrollHeight; }, 30);
    }

    toItems(raw) {
        return raw.map((i) => (i.role === "assistant" && !i.error && !i.pending
            ? { ...i, html: renderAnswer(i.text) } : i));
    }

    async openThread(threadId) {
        const res = await this.orm.call("pmk.ai.chat", "thread_messages", [threadId]);
        if (res.error) return;
        this.state.threadId = res.id;
        this.state.threadName = res.name;
        this.state.status = res.status;
        this.state.items = this.toItems(res.items);
        this.state.showList = false;
        this.scrollDown();
        const pending = this.state.items.find((i) => i.pending);
        if (pending) {
            this.wait(pending.pending, res.id);
        }
    }

    async toggleList() {
        this.state.showList = !this.state.showList;
        if (this.state.showList) {
            this.state.threads = await this.orm.call("pmk.ai.chat", "threads", []);
        }
    }

    newThread() {
        this.state.threadId = false;
        this.state.threadName = "";
        this.state.items = [];
        this.state.showList = false;
        setTimeout(() => this.input.el && this.input.el.focus(), 50);
    }

    async archiveThread(thread) {
        await this.orm.call("pmk.ai.chat", "archive_thread", [thread.id]);
        this.state.threads = this.state.threads.filter((t) => t.id !== thread.id);
        if (this.state.threadId === thread.id) this.newThread();
    }

    /** Ждать ответ вопроса из очереди; ответ кладётся в свой диалог, даже если открыт другой. */
    async wait(requestId, threadId) {
        this.state.busy = this.state.threadId === threadId;
        let res;
        const until = Date.now() + 4 * 60 * 1000;
        do {
            await new Promise((r) => setTimeout(r, 1500));
            res = await this.orm.call("pmk.ai.chat", "poll", [requestId]);
            // «Связь с ИИ плохая — пробую ещё…» вместо «Думаю…», пока фон повторяет (27.10.2026).
            const pending = this.state.items.find((i) => i.pending === requestId);
            if (pending && (pending.note || "") !== (res.note || "")) pending.note = res.note || "";
        } while ((res.state === "queued" || res.state === "running") && Date.now() < until);
        if (res.state === "queued" || res.state === "running") {
            res = { error: "Ответ задерживается — загляните позже: он сохранится в диалоге." };
        }
        this.state.status = res.status || this.state.status;
        if (this.state.threadId !== threadId) return;   // открыт другой диалог — ответ подгрузится при возврате
        const idx = this.state.items.findIndex((i) => i.pending === requestId);
        const item = res.error
            ? { role: "assistant", text: res.error, error: true }
            : { role: "assistant", text: res.answer, html: renderAnswer(res.answer), seconds: res.seconds,
                usage: res.usage_id, rated: false };
        if (idx >= 0) this.state.items.splice(idx, 1, item); else this.state.items.push(item);
        this.state.busy = false;
        this.scrollDown();
    }

    pickFiles() {
        if (this.state.busy || !this.fileInput.el) return;
        this.fileInput.el.click();
    }

    onFileInput(ev) {
        this.addFiles(ev.target.files);
        ev.target.value = "";
    }

    onDragOver(ev) {
        if (ev.dataTransfer && Array.from(ev.dataTransfer.types || []).includes("Files")) {
            ev.preventDefault();
            this.state.dragging = true;
        }
    }

    onDragLeave(ev) {
        if (!ev.currentTarget.contains(ev.relatedTarget)) {
            this.state.dragging = false;
        }
    }

    onDrop(ev) {
        ev.preventDefault();
        this.state.dragging = false;
        if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) {
            this.addFiles(ev.dataTransfer.files);
        }
    }

    onPaste(ev) {
        const files = ev.clipboardData && ev.clipboardData.files;
        if (files && files.length) {
            ev.preventDefault();
            this.addFiles(files);
        }
    }

    addFiles(fileList) {
        const list = Array.from(fileList || []);
        if (!list.length) return;
        this.state.fileError = "";
        for (const f of list) {
            if (this.state.files.length >= 5) {
                this.state.fileError = "Максимум 5 файлов за раз.";
                break;
            }
            if (f.size > 15 * 1024 * 1024) {
                this.state.fileError = `Файл «${f.name}» больше 15 МБ.`;
                continue;
            }
            const reader = new FileReader();
            reader.onload = () => {
                const res = String(reader.result || "");
                const idx = res.indexOf(",");
                const data = idx >= 0 ? res.slice(idx + 1) : res;
                if (!data) return;
                this.state.files.push({
                    name: f.name || "файл",
                    kb: Math.max(Math.round(f.size / 1024), 1),
                    data,
                });
            };
            reader.readAsDataURL(f);
        }
    }

    removeFile(idx) {
        this.state.files.splice(idx, 1);
        this.state.fileError = "";
    }

    async send(text) {
        const rawText = (text || this.state.text || "").trim();
        const staged = this.state.files.slice();
        if ((!rawText && !staged.length) || this.state.busy) return;
        const question = rawText || `Разбери прикреплённые файлы: ${staged.map((f) => f.name).join(", ")}`;
        this.state.text = "";
        this.state.files = [];
        this.state.fileError = "";
        if (this.input.el) this.input.el.value = "";   // t-model не сбрасывает поле, если вид не менялся
        this.state.context = this.currentContext();
        const uItem = { role: "user", text: question };
        if (staged.length) uItem.files = staged.map((f) => ({ name: f.name, kb: f.kb }));
        this.state.items.push(uItem);
        this.scrollDown();
        try {
            // Вопрос — в очередь диалога, ответ готовит фоновый процесс (правило «не тормозить
            // систему»): страница не держит процесс Odoo, а раз в 1,5 с спрашивает, готово ли.
            const payloadFiles = staged.map((f) => ({ name: f.name, data: f.data }));
            const args = payloadFiles.length
                ? [question, this.state.threadId, this.state.context, payloadFiles]
                : [question, this.state.threadId, this.state.context];
            const queued = await this.orm.call("pmk.ai.chat", "ask", args);
            this.state.status = queued.status || this.state.status;
            if (queued.error) {
                this.state.items.push({ role: "assistant", text: queued.error, error: true });
                this.scrollDown();
                return;
            }
            this.state.threadId = queued.thread_id;
            this.state.threadName = queued.thread_name;
            this.state.items.push({ role: "assistant", pending: queued.request_id });
            await this.wait(queued.request_id, queued.thread_id);
        } catch (e) {
            this.state.items.push({ role: "assistant", text: "Ошибка сервера — повторите.", error: true });
            this.state.busy = false;
        }
    }

    onKey(ev) {
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            this.send();
        }
    }

    onClickAnswer(ev) {
        const a = ev.target.closest(".o_pmk_ai__rec");
        if (!a) return;
        ev.preventDefault();
        this.action.doAction({ type: "ir.actions.act_window", res_model: a.dataset.model,
                               res_id: Number(a.dataset.id), views: [[false, "form"]], target: "current" });
    }

    /** 👍/👎 под ответом; к 👎 — что не так (уходит на разбор, правила — в knowledge/90_remarks.md). */
    async rate(item, rating) {
        if (!item.usage || item.rated) return;
        let note = "";
        if (rating === "bad") {
            note = window.prompt("Что не так в ответе? Это попадёт в разбор и обучение ассистента.", "") || "";
        }
        await this.orm.call("pmk.ai.chat", "rate", [item.usage, rating, note]);
        item.rated = rating;
    }

    get contextLabel() {
        const c = this.state.context;
        return c && c.title ? "видит: " + c.title : "";
    }

    get usageText() {
        const s = this.state.status;
        if (!s) return "";
        return `За ${s.month}: ${s.questions} вопр. (ваших ${s.mine}) · ${s.spent.toFixed(2)} $ из ${Math.round(s.budget)} $`;
    }
}

registry.category("systray").add("pmk_ai.panel", { Component: PmkAiPanel }, { sequence: 30 });
