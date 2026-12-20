/** @odoo-module **/
/**
 * Единое 3-колоночное окно мессенджеров (Telegram / WhatsApp / MAX) внутри ERP (2026-12-12).
 */
import { Component, onMounted, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class PmkChatsHub extends Component {
    static template = "pmk_chats.Hub";

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.msgEndRef = useRef("msgEnd");
        this.msgListRef = useRef("msgList");
        this.fileInputRef = useRef("fileInput");

        this.state = useState({
            loading: true,
            polling: false,
            sending: false,
            creatingLead: false,
            isManager: false,
            filterType: "all",       // all | unread
            channelType: "all",      // all | telegram | whatsapp | max
            search: "",
            channels: [],
            threads: [],
            activeThreadId: null,
            detail: null,
            draft: "",
            pendingFile: null,       // { name, b64 }
            // Контекстное меню (правый клик по сообщению или диалогу)
            ctxMenu: null,           // { kind: 'msg'|'thread', x, y, msg, att, thread }
            // Модальное окно доступа сотрудникам
            shareModal: null,        // { threadId, peerName, users, selectedIds, search, saving }
            // Модальное окно привязки к сделке / счёту
            linkModal: null,         // { model: 'crm.lead'|'sale.order', title, msgId, attId, query, items, loading, saving }
            // Модальное окно пересылки в другой чат
            fwdModal: null,          // { msgId, attId, search, sending }
            // Модальное окно инструкции по подключению
            guideOpen: false,
            guideTab: "start",       // start | whatsapp | max | telegram | erp
            // Предпросмотр файла (PDF / картинка)
            previewFile: null,
            // Модальное окно «Новый чат» (+ по номеру телефона / email)
            newChatModal: null,
            // Карточка автора пересланного сообщения
            fwdSenderModal: null,
            // Кнопка быстрого скролла вниз и сворачивание правой панели ERP
            showScrollDown: false,
            crmCollapsed: window.localStorage.getItem("pmk_chats_crm_collapsed") === "1",
        });

        this._pollTimer = null;
        this._onGlobalClick = () => {
            if (this.state.ctxMenu) this.state.ctxMenu = null;
        };
        this._onGlobalKeydown = (ev) => {
            if (ev.key === "Escape") {
                this.state.ctxMenu = null;
                this.state.shareModal = null;
                this.state.linkModal = null;
                this.state.fwdModal = null;
                this.state.guideOpen = false;
                this.state.previewFile = null;
                this.state.newChatModal = null;
                this.state.fwdSenderModal = null;
            }
        };

        onMounted(async () => {
            window.addEventListener("click", this._onGlobalClick);
            window.addEventListener("keydown", this._onGlobalKeydown);
            await this.loadHub();
            this._pollTimer = setInterval(() => this.silentPoll(), 8000);
        });

        onWillUnmount(() => {
            window.removeEventListener("click", this._onGlobalClick);
            window.removeEventListener("keydown", this._onGlobalKeydown);
            if (this._pollTimer) {
                clearInterval(this._pollTimer);
                this._pollTimer = null;
            }
        });
    }

    async loadHub(keepActive = true) {
        this.state.loading = !this.state.threads.length;
        try {
            const data = await this.orm.call("pmk.chat.thread", "get_hub_data", [], {
                filter_type: this.state.filterType,
                channel_type: this.state.channelType,
                search: this.state.search,
            });
            this.state.isManager = Boolean(data.is_manager);
            this.state.channels = data.channels || [];
            this.state.threads = data.threads || [];
            if (keepActive && this.state.activeThreadId) {
                const still = this.state.threads.find((t) => t.id === this.state.activeThreadId);
                if (still) {
                    await this.openThread(still.id, false);
                }
            } else if (!this.state.activeThreadId && this.state.threads.length) {
                await this.openThread(this.state.threads[0].id, false);
            }
        } finally {
            this.state.loading = false;
        }
    }

    async silentPoll() {
        if (this.state.polling) return;
        this.state.polling = true;
        try {
            const res = await this.orm.call("pmk.chat.thread", "poll_now", []);
            if (res && res.created > 0) {
                await this.loadHub(true);
            }
        } catch {
            // тихо игнорируем сетевые сбои при фоновом опросе
        } finally {
            this.state.polling = false;
        }
    }

    async manualRefresh() {
        await this.silentPoll();
        await this.loadHub(true);
    }

    openPreview(att) {
        if (!att) return;
        this.state.previewFile = att;
    }

    closePreview() {
        this.state.previewFile = null;
    }

    openNewChat(prefillQuery = "") {
        this.state.fwdSenderModal = null;
        this.state.newChatModal = {
            query: prefillQuery || "",
            loading: false,
            starting: false,
            error: "",
            result: null,
        };
        if (prefillQuery) {
            this.lookupNewChat();
        }
    }

    closeNewChat() {
        this.state.newChatModal = null;
    }

    async lookupNewChat() {
        const m = this.state.newChatModal;
        if (!m || !m.query.trim() || m.loading) return;
        m.loading = true;
        m.error = "";
        m.result = null;
        try {
            const res = await this.orm.call("pmk.chat.thread", "lookup_contact_channels", [m.query.trim()]);
            if (res && res.error) {
                m.error = res.error;
            } else {
                m.result = res;
            }
        } catch (err) {
            m.error = err?.data?.message || err?.message || "Ошибка проверки номера";
        } finally {
            m.loading = false;
        }
    }

    async startNewChatChannel(ch) {
        const m = this.state.newChatModal;
        if (!m || !ch || m.starting) return;
        m.starting = true;
        m.error = "";
        try {
            const res = await this.orm.call("pmk.chat.thread", "start_new_chat", [
                ch.type,
                ch.target || "",
                ch.peer_name || "",
                ch.existing_thread_id || false,
            ]);
            if (res && res.thread_id) {
                this.state.newChatModal = null;
                this.state.channelType = "all";
                this.state.filterType = "all";
                await this.loadHub(false);
                await this.openThread(res.thread_id, true);
            }
        } catch (err) {
            m.error = err?.data?.message || err?.message || "Не удалось открыть диалог";
        } finally {
            m.starting = false;
        }
    }

    openFwdSender(fwd) {
        if (!fwd) return;
        this.state.fwdSenderModal = fwd;
    }

    closeFwdSender() {
        this.state.fwdSenderModal = null;
    }

    async toggleUnread() {
        this.state.filterType = this.state.filterType === "unread" ? "all" : "unread";
        await this.loadHub(true);
    }

    toggleCrmPanel() {
        this.state.crmCollapsed = !this.state.crmCollapsed;
        try {
            window.localStorage.setItem("pmk_chats_crm_collapsed", this.state.crmCollapsed ? "1" : "0");
        } catch {
            // ignore
        }
    }

    onMsgScroll() {
        const el = this.msgListRef.el;
        if (!el) return;
        const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
        this.state.showScrollDown = dist > 180;
    }

    scrollToBottom(smooth = false) {
        const el = this.msgListRef.el;
        if (el) {
            el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
            this.state.showScrollDown = false;
        } else if (this.msgEndRef.el) {
            this.msgEndRef.el.scrollIntoView({ behavior: smooth ? "smooth" : "auto" });
            this.state.showScrollDown = false;
        }
    }

    async openThreadFromFwd(threadId) {
        this.state.fwdSenderModal = null;
        if (!threadId) return;
        this.state.channelType = "all";
        this.state.filterType = "all";
        await this.loadHub(false);
        await this.openThread(threadId, true);
    }

    async setFilter(filterType) {
        this.state.filterType = filterType;
        await this.loadHub(true);
    }

    async setChannelType(channelType) {
        this.state.channelType = channelType;
        await this.loadHub(true);
    }

    async onSearchInput(ev) {
        this.state.search = ev.target.value;
        await this.loadHub(true);
    }

    async openThread(threadId, scroll = true) {
        this.state.activeThreadId = threadId;
        const detail = await this.orm.call("pmk.chat.thread", "get_thread_detail", [threadId]);
        this.state.detail = detail && detail.id ? detail : null;
        const row = this.state.threads.find((t) => t.id === threadId);
        if (row) row.unread_count = 0;
        if (scroll) {
            setTimeout(() => {
                this.msgEndRef.el?.scrollIntoView({ behavior: "auto", block: "end" });
            }, 30);
        }
    }

    onDraftInput(ev) {
        this.state.draft = ev.target.value;
    }

    onDraftKeydown(ev) {
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            this.sendMessage();
        }
    }

    pickFile() {
        this.fileInputRef.el?.click();
    }

    onFileChange(ev) {
        const file = ev.target.files?.[0];
        if (!file) return;
        const reader = new FileReader();
        reader.onload = () => {
            const raw = String(reader.result || "");
            const idx = raw.indexOf(",");
            this.state.pendingFile = {
                name: file.name,
                b64: idx >= 0 ? raw.slice(idx + 1) : raw,
            };
        };
        reader.readAsDataURL(file);
        ev.target.value = "";
    }

    clearPendingFile() {
        this.state.pendingFile = null;
    }

    async sendMessage() {
        if (!this.state.activeThreadId || this.state.sending) return;
        const text = (this.state.draft || "").trim();
        const file = this.state.pendingFile;
        if (!text && !file) return;

        this.state.sending = true;
        try {
            await this.orm.call("pmk.chat.thread", "send_message", [this.state.activeThreadId], {
                body: text,
                file_b64: file ? file.b64 : null,
                filename: file ? file.name : null,
            });
            this.state.draft = "";
            this.state.pendingFile = null;
            await this.openThread(this.state.activeThreadId, true);
            await this.loadHub(true);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Ошибка отправки", {
                type: "danger",
            });
        } finally {
            this.state.sending = false;
        }
    }

    async createLead(threadId = null) {
        const tid = threadId || this.state.activeThreadId;
        if (!tid || this.state.creatingLead) return;
        this.state.ctxMenu = null;
        this.state.creatingLead = true;
        try {
            const res = await this.orm.call("pmk.chat.thread", "create_lead_from_thread", [tid]);
            this.notification.add(
                res.files_copied
                    ? `Сделка создана, перенесено файлов: ${res.files_copied}`
                    : "Сделка создана из чата",
                { type: "success" }
            );
            await this.openThread(tid, false);
            if (res.lead_id) {
                this.openRecord("crm.lead", res.lead_id);
            }
        } finally {
            this.state.creatingLead = false;
        }
    }

    async attachToLead(leadId) {
        if (!this.state.activeThreadId) return;
        const res = await this.orm.call("pmk.chat.thread", "attach_files_to_lead", [
            this.state.activeThreadId,
            leadId,
        ]);
        this.notification.add(`В сделку добавлено файлов: ${res.files_copied || 0}`, {
            type: "success",
        });
    }

    // ─── Контекстное меню (правый клик) ──────────────────────────────────────

    _clampMenuPos(ev, estW = 240, estH = 220) {
        const x = Math.min(ev.clientX, Math.max(8, window.innerWidth - estW - 12));
        const y = Math.min(ev.clientY, Math.max(8, window.innerHeight - estH - 12));
        return { x, y };
    }

    openMsgMenu(ev, msg, att = null) {
        const { x, y } = this._clampMenuPos(ev, 240, 230);
        this.state.ctxMenu = { kind: "msg", x, y, msg, att, thread: null };
    }

    openThreadMenu(ev, thread) {
        const { x, y } = this._clampMenuPos(ev, 240, 160);
        this.state.ctxMenu = { kind: "thread", x, y, msg: null, att: null, thread };
    }

    closeCtxMenu() {
        this.state.ctxMenu = null;
    }

    saveMessageFiles(msg, att = null) {
        this.state.ctxMenu = null;
        const files = att ? [att] : (msg?.attachments || []);
        for (const f of files) {
            const a = document.createElement("a");
            a.href = f.download_url;
            a.download = f.name || "file";
            document.body.appendChild(a);
            a.click();
            a.remove();
        }
    }

    async copyMessageText(msg) {
        this.state.ctxMenu = null;
        const txt = (msg?.body || "").trim();
        if (!txt) return;
        try {
            await navigator.clipboard.writeText(txt);
            this.notification.add("Текст скопирован", { type: "info" });
        } catch {
            this.notification.add("Не удалось скопировать текст", { type: "warning" });
        }
    }

    async toggleUnread(thread) {
        this.state.ctxMenu = null;
        if (!thread) return;
        const res = await this.orm.call("pmk.chat.thread", "toggle_thread_unread", [thread.id]);
        thread.unread_count = res?.unread_count || 0;
    }

    // ─── Привязка сообщения/файла к сделке или счёту ─────────────────────────

    async openLinkModal(model, msg = null, att = null) {
        this.state.ctxMenu = null;
        const titles = {
            "crm.lead": "Привязать к сделке",
            "sale.order": "Привязать к счёту",
            "res.partner": "Привязать к организации",
        };
        this.state.linkModal = {
            model,
            title: titles[model] || "Привязать",
            msgId: msg ? msg.id : false,
            attId: att ? att.id : false,
            query: "",
            items: [],
            loading: true,
            saving: false,
        };
        await this._searchLinks();
    }

    async onLinkSearchInput(ev) {
        if (!this.state.linkModal) return;
        this.state.linkModal.query = ev.target.value;
        await this._searchLinks();
    }

    async _searchLinks() {
        const m = this.state.linkModal;
        if (!m) return;
        m.loading = true;
        try {
            m.items = await this.orm.call("pmk.chat.thread", "search_link_targets", [m.model], {
                query: m.query,
                thread_id: this.state.activeThreadId || false,
            });
        } finally {
            if (this.state.linkModal === m) m.loading = false;
        }
    }

    async confirmLinkTarget(item) {
        const m = this.state.linkModal;
        if (!m || m.saving) return;
        m.saving = true;
        try {
            if (m.model === "res.partner") {
                const res = await this.orm.call(
                    "pmk.chat.thread",
                    "link_thread_to_partner",
                    [this.state.activeThreadId, item.id]
                );
                this.notification.add(
                    `Диалог привязан к «${res.partner_name}»` +
                        (res.contact_created ? ` · контакт «${res.contact_name}» добавлен в организацию` : ""),
                    { type: "success" }
                );
                this.state.linkModal = null;
                await this.loadHub();
                if (this.state.activeThreadId) {
                    await this.openThread(this.state.activeThreadId, false);
                }
                return;
            }
            const res = await this.orm.call(
                "pmk.chat.thread",
                "attach_message_to_record",
                [m.msgId, m.model, item.id],
                { attachment_id: m.attId || false, attachment_ids: m.attIds || [] }
            );
            this.notification.add(
                `Привязано к «${res.record_name || item.name}»` +
                    (res.files_copied ? ` (файлов: ${res.files_copied})` : ""),
                { type: "success" }
            );
            this.state.linkModal = null;
            if (this.state.activeThreadId) {
                await this.openThread(this.state.activeThreadId, false);
            }
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Ошибка привязки", {
                type: "danger",
            });
            m.saving = false;
        }
    }

    closeLinkModal() {
        this.state.linkModal = null;
    }

    // ─── Пересылка файла/сообщения в другой чат ──────────────────────────────

    openForwardModal(msg, att = null) {
        this.state.ctxMenu = null;
        this.state.fwdModal = {
            msgId: msg.id,
            attId: att ? att.id : false,
            attIds: att ? [att.id] : (msg.attachments || []).map((a) => a.id),
            search: "",
            sending: false,
        };
    }

    get forwardTargets() {
        const q = (this.state.fwdModal?.search || "").trim().toLowerCase();
        return (this.state.threads || []).filter((t) => {
            if (!q) return true;
            return (
                (t.peer_name || "").toLowerCase().includes(q) ||
                (t.partner_name || "").toLowerCase().includes(q) ||
                (t.peer_phone || "").toLowerCase().includes(q)
            );
        });
    }

    onForwardSearchInput(ev) {
        if (this.state.fwdModal) this.state.fwdModal.search = ev.target.value;
    }

    async confirmForward(targetThread) {
        const m = this.state.fwdModal;
        if (!m || m.sending) return;
        m.sending = true;
        try {
            const res = await this.orm.call(
                "pmk.chat.thread",
                "forward_message_to_thread",
                [m.msgId, targetThread.id],
                { attachment_id: m.attId || false }
            );
            this.notification.add(`Отправлено в чат «${res.target_name || targetThread.peer_name}»`, {
                type: "success",
            });
            this.state.fwdModal = null;
            await this.loadHub(true);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Ошибка пересылки", {
                type: "danger",
            });
            m.sending = false;
        }
    }

    closeForwardModal() {
        this.state.fwdModal = null;
    }

    // ─── Общий доступ к диалогу (менеджер → инженер) ─────────────────────────

    async openShareModal(thread = null) {
        this.state.ctxMenu = null;
        const tid = thread ? thread.id : this.state.activeThreadId;
        if (!tid) return;
        const peerName = thread ? (thread.partner_name || thread.peer_name) : (this.state.detail?.peer_name || "");
        const data = await this.orm.call("pmk.chat.thread", "get_share_candidates", [tid]);
        this.state.shareModal = {
            threadId: tid,
            peerName,
            ownerName: data.owner_name || "",
            users: data.users || [],
            selectedIds: [...(data.selected_ids || [])],
            search: "",
            saving: false,
        };
    }

    get filteredShareUsers() {
        const m = this.state.shareModal;
        if (!m) return [];
        const q = (m.search || "").trim().toLowerCase();
        if (!q) return m.users;
        return m.users.filter(
            (u) => (u.name || "").toLowerCase().includes(q) || (u.login || "").toLowerCase().includes(q)
        );
    }

    onShareSearchInput(ev) {
        if (this.state.shareModal) this.state.shareModal.search = ev.target.value;
    }

    toggleShareUser(uid) {
        const m = this.state.shareModal;
        if (!m) return;
        const idx = m.selectedIds.indexOf(uid);
        if (idx >= 0) {
            m.selectedIds.splice(idx, 1);
        } else {
            m.selectedIds.push(uid);
        }
    }

    async saveShareModal() {
        const m = this.state.shareModal;
        if (!m || m.saving) return;
        m.saving = true;
        try {
            const res = await this.orm.call("pmk.chat.thread", "set_thread_shared_users", [
                m.threadId,
                m.selectedIds,
            ]);
            this.notification.add(
                res.shared_count
                    ? `Доступ открыт сотрудникам: ${res.shared_count}`
                    : "Общий доступ к диалогу закрыт",
                { type: "success" }
            );
            this.state.shareModal = null;
            await this.loadHub(true);
        } catch (err) {
            this.notification.add(err?.data?.message || err?.message || "Ошибка сохранения доступа", {
                type: "danger",
            });
            m.saving = false;
        }
    }

    closeShareModal() {
        this.state.shareModal = null;
    }

    // ─── Инструкция по подключению мессенджеров ──────────────────────────────

    openGuide(tab = "start") {
        this.state.guideTab = tab;
        this.state.guideOpen = true;
    }

    closeGuide() {
        this.state.guideOpen = false;
    }

    setGuideTab(tab) {
        this.state.guideTab = tab;
    }

    // ─── Навигация и форматирование ──────────────────────────────────────────

    openChannels() {
        this.action.doAction("pmk_chats.action_pmk_chat_channels");
    }

    openRecord(model, resId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: resId,
            view_mode: "form",
            views: [[false, "form"]],
        });
    }

    fmtTime(dtStr) {
        if (!dtStr) return "";
        return dtStr.slice(11, 16);
    }

    fmtMoney(val) {
        return Math.round(Number(val || 0))
            .toString()
            .replace(/\B(?=(\d{3})+(?!\d))/g, " ") + " ₽";
    }
}

registry.category("actions").add("pmk_chats.hub", PmkChatsHub);
