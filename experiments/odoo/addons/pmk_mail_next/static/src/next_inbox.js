/**
 * «Почта (новая)» — pmk_mail_next.
 *
 * Отдельный экран рядом со старой «Почтой»: наследники компонентов почтового
 * модуля со своими шаблонами. Старые компоненты и шаблоны не меняются, а всё,
 * что pmk_mail_ui добавил старой почте (патчи прототипов, «В работу ▾»,
 * карточка контрагента, «прочитано» переписки), новая получает по
 * наследованию.
 *
 * Сервер отдаёт новые данные (компания, чистое превью, номер сделки,
 * свёрнутая подпись) только запросам с pmk_mail_next в контексте — их
 * ставит nextOrm.
 *
 * Переписка — «гибрид» (согласовано с Антоном 07.12.2026, прототип в чате):
 *   - свёрнутые письма — пузыри, как в мессенджере: наши справа, клиента
 *     слева; имя, дата, две строки своего текста (без цитаты и подписи),
 *     файлы плашками;
 *   - развёрнутое письмо — во всю ширину ленты (таблицы, вложения);
 *   - порядок как в мессенджере: старые сверху, новые снизу, у строки ответа;
 *   - развёрнуто только письмо, по которому щёлкнули (задача №267); текст
 *     остальных — по щелчку, а не при прокрутке (правило 11: у боевого Odoo
 *     два рабочих процесса, а тело письма может идти с mail.ru);
 *   - файл — одна плашка: щелчок — просмотр, стрелка — скачать; файл, который
 *     просмотр не показывает, плашка сразу скачивает.
 */
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { status, useEffect } from "@odoo/owl";

const _mailNextCache = new Map();

import { MailClientInbox } from "@mail_client/mail_client_action";
import { FolderTree } from "@mail_client/panes/folder_tree";
import { MessageList } from "@mail_client/panes/message_list";
import { ReadingPane } from "@mail_client/panes/reading_pane";
import { Conversation, conversationItems, conversationLayout } from "@mail_client/panes/conversation";
import { MessageCard } from "@mail_client/panes/message_card";
import { AttachmentPreviewDialog } from "@mail_client/attachments/attachment_preview_dialog";
import { senderName, splitAddress } from "@mail_client/utils";
import { avatarInitials, avatarTone } from "@mail_client/panes/avatar";
import { deserializeDateTime } from "@web/core/l10n/dates";
import { openFromMail } from "@pmk_mail_ui/js/mail_return";

import { attachmentIcon, bubbleFiles, bubbleText, canPreview } from "./next_rules";

/** ORM, чьи вызовы почты (mail.client.*: список идёт через папку —
 *  mail.client.folder.get_messages) несут флаг новой почты. Прочие модели —
 *  как есть. */
export function nextOrm(orm) {
    const wrapped = Object.create(orm);
    wrapped.call = (model, method, args = [], kwargs = {}) => {
        if (!String(model).startsWith("mail.client.")) {
            return orm.call(model, method, args, kwargs);
        }
        const context = { ...(kwargs.context || {}), pmk_mail_next: true };
        return orm.call(model, method, args, { ...kwargs, context });
    };
    return wrapped;
}

/** Дата письма со временем: «22 окт., 11:12», другой год — «22 окт. 2025, 11:12». */
function letterDateTime(value) {
    const dt = value ? deserializeDateTime(value) : null;
    if (!dt || !dt.isValid) {
        return "";
    }
    const sameYear = dt.year === dt.constructor.now().year;
    return dt.toFormat(sameYear ? "d MMM, HH:mm" : "d MMM yyyy, HH:mm");
}

/** Подпись сделки: «Сделка СД-00006» / «Лид». */
function dealLabel(lead) {
    if (!lead) {
        return "";
    }
    const kind = lead.type === "opportunity" ? _t("Сделка") : _t("Лид");
    return lead.number ? `${kind} ${lead.number}` : kind;
}

// ---------------------------------------------------------------------------
// Письмо: плашки файлов вместо «файл + Посмотреть + Скачать»
// ---------------------------------------------------------------------------
export class NextMessageCard extends MessageCard {
    static template = "pmk_mail_next.MessageCard";

    /** Наше письмо: в ленте — props.ours, одиночное — по серверу (pmk_ours). */
    get nextOurs() {
        return Boolean(this.props.ours ?? this.props.detail.pmk_ours);
    }

    get avatarInitials() {
        return avatarInitials(this.sender.name, this.sender.address);
    }

    get avatarTone() {
        return `o_mc_av_${avatarTone(this.sender.address || this.sender.name)}`;
    }

    /** Под именем: «мы · ПМК Парк» или «Компания · Должность». */
    get whoLine() {
        if (this.nextOurs) {
            return _t("мы · ПМК Парк");
        }
        return [this.props.detail.pmk_company, this.props.detail.pmk_function].filter(Boolean).join(" · ");
    }

    get dateTime() {
        return letterDateTime(this.props.detail.date);
    }

    attachmentIcon(attachment) {
        return attachmentIcon(attachment.name, attachment.content_type);
    }

    canPreview(attachment) {
        return canPreview(attachment.name);
    }

    /** Щелчок по плашке: просмотр, если его умеют, иначе — скачать. */
    onChip(attachment) {
        return this.canPreview(attachment) ? this.onPreview(attachment) : this.onDownload(attachment);
    }

    chipTitle(attachment) {
        return this.canPreview(attachment) ? _t("Посмотреть") : _t("Скачать");
    }
}

// ---------------------------------------------------------------------------
// Переписка: пузыри + развёрнутое письмо, старые сверху
// ---------------------------------------------------------------------------
export class NextConversation extends Conversation {
    static template = "pmk_mail_next.Conversation";
    static components = { ...Conversation.components, MessageCard: NextMessageCard };

    setup() {
        super.setup();
        this.orm = nextOrm(this.orm);
    }

    /** Как у старой ленты, но шире порог (пузыри короче строк-писем) и
     *  порядок мессенджера: старые сверху. «ещё N» остаётся в середине. */
    get layout() {
        return conversationLayout(conversationItems(this.props.detail, this.props.thread), {
            expanded: Object.keys(this.state.expanded).map(Number),
            shown: Object.keys(this.state.shown).map(Number),
            threshold: 8,
            head: 4,
            tail: 1,
        }).reverse();
    }

    whoName(item) {
        return senderName(item.email_from);
    }

    /** Аватар пузыря — те же инициалы и тон, что у раскрытого письма. */
    bubbleAvatar(item) {
        const { name, address } = splitAddress(item.email_from);
        return {
            initials: avatarInitials(name, address),
            tone: item.is_outgoing ? "is-ours" : `o_mc_av_${avatarTone(address || name)}`,
        };
    }

    bubbleText(item) {
        return bubbleText(item);
    }

    bubbleFiles(item) {
        return bubbleFiles(item);
    }

    fileIcon(name) {
        return attachmentIcon(name);
    }

    fileTitle(name) {
        return canPreview(name) ? _t("Посмотреть: %s", name) : _t("Скачать: %s", name);
    }

    dealLabel(lead) {
        return dealLabel(lead);
    }

    onBubbleKey(ev, item) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            this.expand(item);
        }
    }

    /**
     * Плашка файла в свёрнутом пузыре. У строки переписки только имена
     * файлов — номер вложения приходит с письмом. Один запрос за этим
     * письмом (тот же, что при развороте), письмо при этом не разворачиваем
     * и прочитанным не отмечаем.
     */
    async onBubbleFile(item, name) {
        if (!this.state.details[item.id]) {
            await this.load(item.id);
        }
        const detail = this.cardDetail(item);
        const attachment = detail?.attachments?.find((part) => part.name === name);
        if (!attachment) {
            // Письмо не пришло или вложение названо иначе — разворачиваем:
            // там список вложений целиком.
            this.expand(item);
            return;
        }
        const download = async () => {
            const result = await this.props.onDownloadAttachment(attachment.id);
            if (result && result.url) {
                window.open(result.url, "_blank");
            }
        };
        if (!canPreview(name)) {
            return download();
        }
        this.env.services.dialog.add(AttachmentPreviewDialog, {
            attachmentId: attachment.id,
            name: attachment.name,
            onDownload: download,
        });
    }
}

// ---------------------------------------------------------------------------
// Окно письма: своя лента, сделка над письмом, лента открывается на письме
// ---------------------------------------------------------------------------
export class NextReadingPane extends ReadingPane {
    static template = "pmk_mail_next.ReadingPane";
    static components = {
        ...ReadingPane.components,
        Conversation: NextConversation,
        MessageCard: NextMessageCard,
    };

    setup() {
        super.setup();
        // Старые сверху: письмо, по которому щёлкнули, может быть внизу
        // длинной ленты — показываем его, а не начало переписки. Эффект
        // после эффекта родителя (тот ставит прокрутку в 0).
        // Переписка может прийти позже письма — ждём её карточку, но
        // прокручиваем один раз на письмо: дальше человек листает сам.
        let placedFor = null;
        useEffect(
            () => {
                const scroller = this.scrollerRef.el;
                const id = this.props.detail?.id;
                if (!scroller || !id || placedFor === id) {
                    return;
                }
                const card = scroller.querySelector(`.o_mail_client_conv_card[data-message-id="${id}"]`);
                if (card) {
                    placedFor = id;
                    const top = card.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
                    scroller.scrollTop = Math.max(0, scroller.scrollTop + top - 8);
                } else if (!this.props.thread?.length) {
                    placedFor = id;
                }
            },
            () => [this.props.detail?.id, this.props.thread?.length]
        );
    }

    get pmkNextDeal() {
        return this.props.detail?.pmk_lead || null;
    }

    pmkNextDealLabel(lead) {
        return dealLabel(lead);
    }

    pmkNextOpenDeal() {
        const lead = this.pmkNextDeal;
        if (lead) {
            openFromMail(this.env, "crm.lead", lead.id, this.props.detail.id);
        }
    }
}

// ---------------------------------------------------------------------------
// Список: компания крупно, человек рядом, номер сделки вместо значка
// ---------------------------------------------------------------------------
export class NextMessageList extends MessageList {
    static template = "pmk_mail_next.MessageList";
    static props = {
        ...MessageList.props,
        onRowDelete: { type: Function, optional: true },
        onMarkAllRead: { type: Function, optional: true },
    };

    setup() {
        super.setup();
        // Строка-карточка — только «удобный» вид; в полноэкранном режиме (o_mc_full)
        // автоматически включается однострочный вид как в Mail.ru (CSS).
        this.state.view = "comfortable";
    }

    get hasUnreadInList() {
        return (this.props.messages || []).some((m) => !m.flag_seen);
    }

    onRowDelete(message) {
        if (this.props.onRowDelete) {
            this.props.onRowDelete(message.id);
        }
    }

    nextDealLabel(lead) {
        return lead?.number ? `Сделка ${lead.number}` : dealLabel(lead);
    }

    /** «2 письма», «5 писем», «21 письмо». */
    nextLetters(count) {
        const mod10 = count % 10;
        const mod100 = count % 100;
        const word = mod10 === 1 && mod100 !== 11 ? "письмо"
            : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? "письма" : "писем";
        return `${count} ${word}`;
    }

    rowAvatarInitials(message) {
        if (message.is_outgoing) {
            return avatarInitials(this.recipient(message), message.email_to || "");
        }
        return avatarInitials(message.pmk_company || this.sender(message), message.email_from || "");
    }

    rowAvatarTone(message) {
        const key = message.is_outgoing
            ? (message.email_to || this.recipient(message) || "")
            : (message.pmk_company || message.email_from || this.sender(message) || "");
        return `o_mc_av_${avatarTone(key)}`;
    }
}

// ---------------------------------------------------------------------------
// Левая панель: один ящик, сворачиваемая ветка «Входящих», рабочие подпапки
// на виду и кнопка сворачивания внизу.
// ---------------------------------------------------------------------------
const INBOX_FOLD_KEY = "pmk_mail_next.inbox_collapsed";

export class NextFolderTree extends FolderTree {
    static template = "pmk_mail_next.FolderTree";
    static props = {
        ...FolderTree.props,
        onToggleFolders: { type: Function, optional: true },
    };

    setup() {
        super.setup();
        let folded = false;
        try {
            folded = window.localStorage.getItem(INBOX_FOLD_KEY) === "1";
        } catch {
            folded = false;
        }
        this.state.inboxCollapsed = folded;
    }

    toggleInboxChildren() {
        this.state.inboxCollapsed = !this.state.inboxCollapsed;
        try {
            window.localStorage.setItem(INBOX_FOLD_KEY, this.state.inboxCollapsed ? "1" : "0");
        } catch {
            // ignore storage errors
        }
    }

    hasInboxChildren(account) {
        const folders = account?.folders || [];
        const inbox = folders.find((f) => f.role === "inbox");
        if (!inbox) {
            return false;
        }
        return folders.some((f) => f.parent_id === inbox.id);
    }

    layoutFor(account) {
        const base = super.layoutFor(account);
        const folders = account?.folders || [];
        const inbox = folders.find((f) => f.role === "inbox");
        if (!inbox) {
            return base;
        }
        // Пункт 6: рабочие (не тихие) подпапки «Входящих» не прячем в «Ещё папки».
        const promoted = [];
        const restMore = [];
        for (const entry of base.more || []) {
            const f = entry.folder;
            if (f.parent_id === inbox.id && !f.quiet) {
                promoted.push({ folder: f, depth: 1 });
            } else {
                restMore.push(entry);
            }
        }
        let main = (base.main || []).slice();
        if (promoted.length) {
            const inboxIdx = main.findIndex((e) => e.folder.id === inbox.id);
            if (inboxIdx >= 0) {
                let insertAt = inboxIdx + 1;
                while (insertAt < main.length && main[insertAt].depth > 0) {
                    insertAt += 1;
                }
                main.splice(insertAt, 0, ...promoted);
            }
        }
        // Пункт 2: сворачиваемая ветка подпапок «Входящих» (активную подпапку оставляем видимой).
        if (this.state.inboxCollapsed) {
            const inboxIdx = main.findIndex((e) => e.folder.id === inbox.id);
            if (inboxIdx >= 0) {
                const filtered = [];
                let insideInbox = false;
                for (let i = 0; i < main.length; i++) {
                    const entry = main[i];
                    if (i === inboxIdx) {
                        insideInbox = true;
                        filtered.push(entry);
                    } else if (insideInbox && entry.depth > 0) {
                        if (this.isActive(entry.folder.id)) {
                            filtered.push(entry);
                        }
                    } else {
                        insideInbox = false;
                        filtered.push(entry);
                    }
                }
                main = filtered;
            }
        }
        return { main, more: restMore };
    }

    isCollapsed(accountId) {
        if (this.props.accounts.length === 1) {
            return false;
        }
        return super.isCollapsed(accountId);
    }
}

// ---------------------------------------------------------------------------
// Корень
// ---------------------------------------------------------------------------
export class NextMailInbox extends MailClientInbox {
    static template = "pmk_mail_next.Inbox";
    static components = {
        ...MailClientInbox.components,
        FolderTree: NextFolderTree,
        MessageList: NextMessageList,
        ReadingPane: NextReadingPane,
    };

    setup() {
        super.setup();
        this.orm = nextOrm(this.orm);
        this.state.selectedMailbox = "";
        const params = this.props.action?.params || {};
        const key = (params.pmk_mailbox || "").trim().toLowerCase() || "__default__";
        this._cacheKey = key;
        const cached = !params.pmk_message_id && !params.pmk_compose_id ? _mailNextCache.get(key) : null;
        if (cached && cached.accounts?.length && cached.activeFolderId) {
            this.state.accounts = cached.accounts;
            this.state.activeFolderId = cached.activeFolderId;
            this.state.messages = cached.messages || [];
            this.state.digests = cached.digests || [];
            this.state.drafts = cached.drafts || [];
            this.state.hasMore = Boolean(cached.hasMore);
            this._hydratedFromCache = true;
            this._bgStarted = false;
        }
    }

    _saveCache() {
        if (!this._cacheKey || !this.state.accounts?.length || !this.state.activeFolderId) {
            return;
        }
        if (this.state.search) {
            return;
        }
        _mailNextCache.set(this._cacheKey, {
            accounts: this.state.accounts,
            activeFolderId: this.state.activeFolderId,
            messages: this.state.messages,
            digests: this.state.digests,
            drafts: this.state.drafts,
            hasMore: this.state.hasMore,
        });
    }

    async loadAccounts() {
        if (this._hydratedFromCache) {
            return;
        }
        await super.loadAccounts();
        this._saveCache();
    }

    async selectFolder(folderId) {
        if (this._hydratedFromCache) {
            this._hydratedFromCache = false;
            if (!this._bgStarted) {
                this._bgStarted = true;
                this._backgroundRefresh();
            }
            return;
        }
        this.state.activeFolderId = folderId;
        this.state.unified = false;
        this.clearSelection();
        this.resetSearchState();
        this.leaveReader();
        // Параллельно вместо последовательного водопада — минус один полный RTT.
        await Promise.all([
            this.loadMessages({ reset: true }),
            this.loadDrafts(),
        ]);
        this._saveCache();
    }

    async _backgroundRefresh() {
        try {
            await Promise.all([
                super.loadAccounts(),
                this.loadMessages({ reset: true }),
                this.loadDrafts(),
            ]);
            if (status(this) !== "destroyed") {
                this._saveCache();
            }
        } catch {
            // Фоновое обновление не должно ронять уже показанный экран.
        }
    }

    async rowDelete(messageId) {
        if (!messageId || this.state.bulkBusy) {
            return;
        }
        const prev = this.state.selectedIds.slice();
        this.state.selectedIds = [messageId];
        try {
            await this.bulkDelete();
        } finally {
            this.state.selectedIds = prev.filter((id) => id !== messageId);
        }
    }

    async markAllRead() {
        if (this.state.bulkBusy) {
            return;
        }
        const unreadIds = (this.state.messages || [])
            .filter((m) => !m.flag_seen)
            .map((m) => m.id);
        if (!unreadIds.length) {
            return;
        }
        const prev = this.state.selectedIds.slice();
        this.state.selectedIds = unreadIds;
        try {
            await this.bulkSeen(true);
        } finally {
            this.state.selectedIds = prev;
        }
    }

    get nextMailboxEmail() {
        return (
            this.state.selectedMailbox
            || this.props.action?.params?.pmk_mailbox
            || this.activeAccount?.email
            || ""
        ).trim().toLowerCase();
    }

    get nextCurrentAccount() {
        const target = this.nextMailboxEmail;
        const accounts = this.state.accounts || [];
        return (
            accounts.find((a) => (a.email || "").trim().toLowerCase() === target)
            || this.activeAccount
            || accounts[0]
            || null
        );
    }

    nextAccountLabel(account) {
        if (!account) {
            return "Почта";
        }
        const email = (account.email || "").trim().toLowerCase();
        if (email === "pmkpark@mail.ru") {
            return "Заявки · pmkpark@mail.ru";
        }
        if (email === "zakaz@pmkpark.ru") {
            return "Закупки · zakaz@pmkpark.ru";
        }
        return account.name || account.email || "Почта";
    }

    async onSelectMailbox(account) {
        if (!account) {
            return;
        }
        this.state.selectedMailbox = (account.email || "").trim().toLowerCase();
        const folders = account.folders || [];
        const inbox = folders.find((f) => f.role === "inbox") || folders[0];
        if (inbox) {
            await this.onSelectFolder(inbox.id);
        }
    }

    get nextVisibleAccounts() {
        const target = this.nextMailboxEmail;
        const accounts = this.state.accounts || [];
        if (!target) {
            return accounts;
        }
        const matched = accounts.filter(
            (a) => (a.email || "").trim().toLowerCase() === target
        );
        return matched.length ? matched : accounts;
    }

    get nextSingleMailbox() {
        return Boolean(this.nextMailboxEmail && this.nextVisibleAccounts.length === 1);
    }

    get layoutClass() {
        const base = super.layoutClass;
        if (!this.nextSingleMailbox) {
            return base;
        }
        return typeof base === "string"
            ? `${base} pmk-next--single-box`
            : { ...base, "pmk-next--single-box": true };
    }
}

registry.category("actions").add("pmk_mail_next.inbox", NextMailInbox);
