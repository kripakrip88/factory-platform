# -*- coding: utf-8 -*-
"""Мост Почта ПМК (mail.client.message) ↔ Matrix / Element X.

Архитектура (Вариант А + двусторонние ответы):
- Отдельное пространство (Matrix Space) «Почта ПМК» в Element X.
- 1 отправитель (email) = 1 комната внутри Space («Имя / Компания · Почта»).
- Рассылки, банки, noreply и спам отсекаются фильтром в тихую комнату «Рассылки, банки и спам».
- Тело письма очищается от цитат прошлых ответов; вложения пересылаются файлами/картинками.
- Ответ сотрудника в комнате клиента в Element X отправляет письмо через mail.client.compose
  (в тестовом/нейтрализованном режиме сохраняет черновик без реальной отправки наружу).
"""
import base64
import json
import logging
import mimetypes
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.utils import parseaddr

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext

_logger = logging.getLogger(__name__)

DEFAULT_NOISE_PATTERNS = "\n".join([
    "noreply", "no-reply", "no_reply", "donotreply", "do-not-reply",
    "mailer-daemon", "postmaster", "bounce", "notifications@", "notify@",
    "newsletter", "digest", "subscribe", "unsubscribe", "promo@", "marketing@",
    "info@mailer", "news@", "robot@", "auto@", "system@", "support@mail.ru",
    "sberbank.ru", "sber.ru", "tbank.ru", "tinkoff.ru", "alfabank.ru", "vtb.ru",
    "tochka.com", "modulbank.ru", "raiffeisen.ru", "gazprombank.ru",
    "ozon.ru", "wildberries.ru", "wb.ru", "avito.ru", "hh.ru", "superjob.ru",
    "gosuslugi.ru", "nalog.ru", "yandex.ru", "e.mail.ru", "corp.mail.ru",
    "kontur.ru", "sbis.ru", "moysklad.ru", "bitrix24", "amocrm",
    "beget.com", "reg.ru", "firstvds.ru", "timeweb", "selectel",
    "b2b-center.ru", "marketplace@", "tender@", "zakupki",
    "github.com", "google.com", "apple.com", "vk.com", "telegram.org",
])

_QUOTE_SPLIT_RE = re.compile(
    r"(?im)^[\s>]*("
    r"-{2,}\s*(?:Original Message|Исходное сообщение|Пересылаемое сообщение|Forwarded message)\s*-{2,}|"
    r"On\s+.{5,140}\s+wrote:\s*$|"
    r"(?:Пн|Вт|Ср|Чт|Пт|Сб|Вс|Понедельник|Вторник|Среда|Четверг|Пятница|Суббота|Воскресенье)[,\s].{5,160}(?:писал|написал|от\s).{0,80}:\s*$|"
    r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}[,\s]+.{0,140}(?:писал|написал|wrote).{0,40}:\s*$|"
    r"\*?\s*(?:From|От|От кого)\s*:?\s*\*?\s+.{2,160}$|"
    r"\*?\s*(?:Sent|Отправлено)\s*:?\s*\*?\s+.{4,120}$|"
    r"\*?\s*Внимание\s*:?\s*\*?\s*Это внешнее электронное письмо"
    r")"
)
_HTML_QUOTE_RE = re.compile(
    r"(?is)(<blockquote\b[^>]*>.*|<(?:div|table)\b[^>]*(?:gmail_quote|yahoo_quoted|divRplyFwdMsg|appendonsend|OutlookMessageHeader)[^>]*>.*)"
)
_FOOTNOTE_REF_RE = re.compile(r"\s*\[\d+\]")
_FOOTNOTE_DEF_RE = re.compile(r"(?m)^\[\d+\]\s+(?:mailto:|https?://).+$")


def _extract_email(raw):
    name, addr = parseaddr(raw or "")
    addr = (addr or "").strip().lower()
    if not addr and raw and "@" in raw:
        m = re.search(r"[\w.+-]+@[\w.-]+\.\w+", raw)
        if m:
            addr = m.group(0).lower()
    return (name or "").strip(), addr


def _clean_email_body(html_body, preview_text="", max_len=1200):
    """Очистить тело письма от HTML, хвостов цитат Outlook/Gmail, сносок и подписей."""
    src_html = html_body or ""
    if src_html:
        # До конвертации в текст отрезаем стандартные блоки цитат HTML
        m_hq = _HTML_QUOTE_RE.search(src_html)
        if m_hq and m_hq.start() > 20:
            src_html = src_html[:m_hq.start()]
        text = html2plaintext(src_html)
    else:
        text = preview_text or ""

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Убираем сноски [1] mailto:..., маркеры inline-картинок "Image cid:..." и лишние табы
    text = _FOOTNOTE_DEF_RE.sub("", text)
    text = _FOOTNOTE_REF_RE.sub("", text)
    text = re.sub(r"Image\s+cid:\S+", "", text)
    text = re.sub(r"\t+", " ", text)

    # Отрезаем хвост цитирования по разделителям Outlook / Gmail / Mail.ru
    m = _QUOTE_SPLIT_RE.search(text)
    if m and m.start() > 10:
        text = text[:m.start()]

    # Убираем строки-цитаты, артефакты звёздочек и лишние пустые строки
    out_lines = []
    blank_streak = 0
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith(">"):
            continue
        if re.match(r"^(?:_{3,}|-{2,}|={3,})$", s):
            if len("\n".join(out_lines).strip()) > 20:
                break
            continue
        if not s:
            blank_streak += 1
            if blank_streak <= 1 and out_lines:
                out_lines.append("")
        else:
            blank_streak = 0
            # Чистим одиночные артефакты "* слово *" от html2plaintext
            clean_line = re.sub(r"\*\s*([^*\n]+?)\s*\*", r"\1", line.rstrip())
            out_lines.append(clean_line)

    cleaned = "\n".join(out_lines).strip()
    if not cleaned:
        cleaned = (preview_text or "").strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip() + "\n… (сокращено — откройте целиком в ERP)"
    return cleaned


class PmkMailMatrixBridge(models.Model):
    _name = "pmk.mail.matrix.bridge"
    _description = "Мост Почта ПМК ↔ Matrix (Element X)"

    name = fields.Char("Название", required=True, default="Почта ПМК → Element X")
    active = fields.Boolean("Активен", default=True)
    account_id = fields.Many2one("mail.client.account", "Почтовый ящик ERP", required=True, ondelete="cascade")

    homeserver_url = fields.Char("Сервер Matrix", required=True, default="https://chat.erppark.ru")
    bot_user_id = fields.Char("Matrix ID бота", required=True, default="@mailbot:chat.erppark.ru")
    bot_access_token = fields.Char("Токен бота (access_token)")

    space_room_id = fields.Char("ID пространства «Почта ПМК»", readonly=True)
    quiet_room_id = fields.Char("ID тихой комнаты «Рассылки, банки и спам»", readonly=True)
    member_mxids = fields.Text(
        "Участники (Matrix ID, по одному в строке)",
        default="@anton:chat.erppark.ru",
        help="Кого автоматически приглашать в пространство «Почта ПМК» и комнаты писем.",
    )

    allow_reply_from_matrix = fields.Boolean("Разрешить ответы на письма из Element X", default=True)
    dry_run = fields.Boolean(
        "Тестовый режим (не отправлять реальные письма наружу)",
        default=True,
        help="В тестовом режиме ответы из Element X сохраняются в черновики ERP без отправки через SMTP.",
    )
    noise_patterns = fields.Text(
        "Фильтр рассылок, банков и спама (подстроки email/темы)",
        default=DEFAULT_NOISE_PATTERNS,
    )

    last_mail_id = fields.Integer("Последний обработанный ID письма", default=0)
    matrix_since = fields.Char("Matrix sync cursor", copy=False)
    last_sync_at = fields.Datetime("Последняя синхронизация", readonly=True)
    status_note = fields.Char("Статус", readonly=True)

    room_ids = fields.One2many("pmk.mail.matrix.room", "bridge_id", string="Почтовые комнаты")

    # ─── Низкоуровневый Matrix Client API ────────────────────────────────────

    def _mx_call(self, method, path, payload=None, raw_bytes=None, content_type=None, timeout=20):
        self.ensure_one()
        if not self.bot_access_token:
            raise UserError(_("Не указан access_token для бота %s.") % (self.bot_user_id or "@mailbot"))
        base = (self.homeserver_url or "https://chat.erppark.ru").rstrip("/")
        url = base + path
        headers = {"Authorization": f"Bearer {self.bot_access_token}"}
        data = None
        if raw_bytes is not None:
            data = raw_bytes
            headers["Content-Type"] = content_type or "application/octet-stream"
        elif payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        for attempt in range(4):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                    if not raw:
                        return {}
                    ctype = resp.headers.get("Content-Type", "")
                    if "application/json" in ctype or raw[:1] in (b"{", b"["):
                        return json.loads(raw.decode("utf-8"))
                    return {"raw": raw, "content_type": ctype}
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 429 and attempt < 3:
                    wait_s = 1.5
                    try:
                        wait_s = max(0.5, min(5.0, float(json.loads(body).get("retry_after_ms", 1500)) / 1000.0 + 0.1))
                    except Exception:
                        pass
                    time.sleep(wait_s)
                    continue
                raise UserError(_("Matrix API %s %s → %s: %s") % (method, path, exc.code, body[:300])) from exc
            except Exception as exc:
                raise UserError(_("Ошибка соединения с Matrix (%s): %s") % (base, exc)) from exc

    def _mx_download(self, mxc_url):
        self.ensure_one()
        if not mxc_url or not mxc_url.startswith("mxc://"):
            return b"", "application/octet-stream"
        rest = mxc_url[len("mxc://"):]
        if "/" not in rest:
            return b"", "application/octet-stream"
        srv, mid = rest.split("/", 1)
        base = (self.homeserver_url or "https://chat.erppark.ru").rstrip("/")
        url = f"{base}/_matrix/client/v1/media/download/{urllib.parse.quote(srv)}/{urllib.parse.quote(mid)}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.bot_access_token}"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            return resp.read(), resp.headers.get("Content-Type", "application/octet-stream")

    def _member_list(self):
        self.ensure_one()
        out = []
        for line in (self.member_mxids or "").splitlines():
            m = line.strip()
            if m and m.startswith("@") and ":" in m and m != self.bot_user_id:
                out.append(m)
        return out

    def _is_neutralized(self):
        val = self.env["ir.config_parameter"].sudo().get_param("database.is_neutralized")
        return str(val or "").lower() in ("1", "true", "yes")

    def _is_noise_message(self, msg, sender_email):
        self.ensure_one()
        if getattr(msg, "is_spam", False):
            return True
        if (getattr(msg, "spam_score", 0) or 0) >= 5:
            return True
        folder_name = (msg.folder_id.name or "").lower() if msg.folder_id else ""
        if any(w in folder_name for w in ("spam", "спам", "junk", "trash", "корзин", "рассыл")):
            return True
        email_l = (sender_email or "").lower()
        subj_l = (msg.subject or "").lower()
        patterns = [p.strip().lower() for p in (self.noise_patterns or "").splitlines() if p.strip()]
        for pat in patterns:
            if pat in email_l:
                return True
        # Признаки рассылки в теме
        if any(w in subj_l for w in ("отписаться", "unsubscribe", "дайджест", "акция", "скидк", "вебинар", "выписка по счету", "код подтверждения")):
            return True
        return False

    # ─── Настройка Space «Почта ПМК» и тихой комнаты ─────────────────────────

    def _auto_join_members(self, room_id, members):
        """Автоматически добавить участников в комнату через Synapse Admin API (без кнопки «Разрешить»)."""
        self.ensure_one()
        rid_enc = urllib.parse.quote(room_id, safe="")
        for mxid in members:
            try:
                self._mx_call("POST", f"/_synapse/admin/v1/join/{rid_enc}", {"user_id": mxid})
            except Exception as exc:
                _logger.warning("Auto-join %s to %s failed (invite remains): %s", mxid, room_id, exc)

    def action_setup_space(self):
        """Создать пространство (Space) «Почта ПМК» и тихую комнату рассылок в Matrix."""
        self.ensure_one()
        members = self._member_list()
        domain = (self.bot_user_id.split(":", 1)[1] if ":" in (self.bot_user_id or "") else "chat.erppark.ru")

        if not self.space_room_id:
            res = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
                "name": "Почта ПМК",
                "topic": "Входящая и исходящая почта ПМК Парк (1 клиент = 1 чат)",
                "preset": "private_chat",
                "creation_content": {"type": "m.space"},
                "invite": members,
                "power_level_content_override": {"events_default": 50, "invite": 50},
            })
            self.space_room_id = res.get("room_id")
            self._auto_join_members(self.space_room_id, members)

        if not self.quiet_room_id:
            qres = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
                "name": "Рассылки, банки и спам",
                "topic": "Автоматически отфильтрованные рассылки, уведомления банков и сервисные письма (можно отключить звук).",
                "preset": "private_chat",
                "invite": members,
            })
            qrid = qres.get("room_id")
            self.quiet_room_id = qrid
            self._attach_room_to_space(qrid, domain)
            self._auto_join_members(qrid, members)
            # Сохраняем запись тихой комнаты
            Room = self.env["pmk.mail.matrix.room"].sudo()
            if not Room.search([("bridge_id", "=", self.id), ("is_quiet", "=", True)], limit=1):
                Room.create({
                    "bridge_id": self.id,
                    "sender_email": "__quiet__",
                    "display_name": "Рассылки, банки и спам",
                    "matrix_room_id": qrid,
                    "is_quiet": True,
                })

        # Фиксируем watermark на текущем максимальном ID письма, чтобы не выгружать старую историю
        if not self.last_mail_id:
            latest = self.env["mail.client.message"].sudo().search(
                [("account_id", "=", self.account_id.id)], order="id desc", limit=1
            )
            if latest:
                self.last_mail_id = latest.id

        self.write({
            "status_note": f"Space готов ({self.space_room_id}), тихая комната готова",
            "last_sync_at": fields.Datetime.now(),
        })
        return True

    def _attach_room_to_space(self, child_room_id, domain="chat.erppark.ru"):
        self.ensure_one()
        if not self.space_room_id or not child_room_id:
            return
        sp_enc = urllib.parse.quote(self.space_room_id, safe="")
        ch_enc = urllib.parse.quote(child_room_id, safe="")
        try:
            self._mx_call("PUT", f"/_matrix/client/v3/rooms/{sp_enc}/state/m.space.child/{ch_enc}", {
                "via": [domain],
                "suggested": True,
            })
            self._mx_call("PUT", f"/_matrix/client/v3/rooms/{ch_enc}/state/m.space.parent/{sp_enc}", {
                "via": [domain],
                "canonical": True,
            })
        except Exception as exc:
            _logger.warning("Space link failed for %s: %s", child_room_id, exc)

    def _get_or_create_sender_room(self, sender_email, sender_name, partner=None):
        """Найти или создать Matrix-комнату для конкретного email-отправителя внутри Space."""
        self.ensure_one()
        Room = self.env["pmk.mail.matrix.room"].sudo()
        room = Room.search([("bridge_id", "=", self.id), ("sender_email", "=", sender_email)], limit=1)
        if room:
            return room

        if not self.space_room_id:
            self.action_setup_space()

        title = ""
        if partner:
            commercial = partner.commercial_partner_id
            if commercial.is_company and commercial.name != partner.name:
                title = f"{partner.name} ({commercial.name})"
            else:
                title = partner.name
        if not title:
            title = sender_name or sender_email
        room_title = f"{title} · Почта"

        domain = (self.bot_user_id.split(":", 1)[1] if ":" in (self.bot_user_id or "") else "chat.erppark.ru")
        members = self._member_list()
        res = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
            "name": room_title,
            "topic": f"Email: {sender_email} — ответьте здесь, чтобы отправить письмо клиенту.",
            "preset": "private_chat",
            "invite": members,
        })
        rid = res.get("room_id")
        self._attach_room_to_space(rid, domain)
        self._auto_join_members(rid, members)
        return Room.create({
            "bridge_id": self.id,
            "sender_email": sender_email,
            "display_name": title,
            "partner_id": partner.id if partner else False,
            "matrix_room_id": rid,
            "is_quiet": False,
        })

    # ─── Отправка письма в Matrix ────────────────────────────────────────────

    def _push_email_to_matrix(self, msg):
        """Отправить одно письмо mail.client.message в комнату отправителя (или тихую комнату)."""
        self.ensure_one()
        acc_email = (self.account_id.email or "").strip().lower()
        from_name, from_addr = _extract_email(msg.email_from)
        is_outgoing = bool(acc_email and from_addr == acc_email)

        if is_outgoing:
            to_name, to_addr = _extract_email(msg.email_to)
            peer_email = to_addr or from_addr
            peer_name = to_name or peer_email
        else:
            peer_email = from_addr
            peer_name = from_name or peer_email

        if not peer_email:
            return False

        is_noise = (not is_outgoing) and self._is_noise_message(msg, peer_email)
        if is_noise:
            if not self.quiet_room_id:
                self.action_setup_space()
            room = self.env["pmk.mail.matrix.room"].sudo().search(
                [("bridge_id", "=", self.id), ("is_quiet", "=", True)], limit=1
            )
            target_room_id = self.quiet_room_id
        else:
            room = self._get_or_create_sender_room(peer_email, peer_name, partner=msg.partner_id)
            target_room_id = room.matrix_room_id

        clean_text = _clean_email_body(msg.body_html, msg.preview or "")
        subj = (msg.subject or "(без темы)").strip()
        base_erp = self.env["ir.config_parameter"].sudo().get_param("web.base.url") or "https://erppark.ru"

        if is_noise:
            prefix_plain = f"📩 {peer_name} <{peer_email}>\nТема: {subj}\n────────────────────\n"
            prefix_html = (
                f"<strong>📩 {escape(peer_name)}</strong> <code>{escape(peer_email)}</code><br/>"
                f"<strong>Тема:</strong> {escape(subj)}<hr/>"
            )
        elif is_outgoing:
            prefix_plain = f"📤 Исходящее (из ERP)\nТема: {subj}\n────────────────────\n"
            prefix_html = f"<strong>📤 Исходящее (из ERP)</strong><br/><em>{escape(subj)}</em><hr/>"
        else:
            prefix_plain = f"Тема: {subj}\n────────────────────\n"
            prefix_html = f"<strong>Тема:</strong> {escape(subj)}<hr/>"

        room_enc = urllib.parse.quote(target_room_id, safe="")

        # Сначала подготавливаем вложения (на боевом дотягиваем с IMAP до 15 МБ; на stage берём доступные в filestore)
        uploaded_atts = []
        skipped_names = []
        if not is_noise:
            neutral = self._is_neutralized()
            for part in msg.client_attachment_ids[:8]:
                fname = part.name or "file.bin"
                raw = None
                att = part.attachment_id
                if not att and not neutral and (part.file_size or 0) <= 15 * 1024 * 1024:
                    try:
                        att = part._fetch()
                    except Exception as exc:
                        _logger.warning("Mail attachment fetch skipped for %s: %s", fname, exc)
                if att:
                    try:
                        if att.datas:
                            raw = base64.b64decode(att.datas)
                    except Exception as exc:
                        _logger.warning("Mail attachment read skipped for %s: %s", fname, exc)
                if raw:
                    try:
                        mime = part.content_type or mimetypes.guess_type(fname)[0] or "application/octet-stream"
                        up = self._mx_call(
                            "POST",
                            "/_matrix/media/v3/upload?" + urllib.parse.urlencode({"filename": fname}),
                            raw_bytes=raw,
                            content_type=mime,
                        )
                        mxc = up.get("content_uri")
                        if mxc:
                            uploaded_atts.append((fname, mime, len(raw), mxc))
                            continue
                    except Exception as exc:
                        _logger.warning("Mail attachment upload to Matrix failed (%s): %s", fname, exc)
                skipped_names.append(fname)
        else:
            skipped_names = [a.name for a in msg.client_attachment_ids if a.name]

        att_footer_plain = f"\n\n📎 Вложения в ERP ({len(skipped_names)}): {', '.join(skipped_names[:5])}" if skipped_names else ""
        att_footer_html = (
            f"<br/><br/><em>📎 Вложения в ERP ({len(skipped_names)}): {escape(', '.join(skipped_names[:5]))}</em>"
            if skipped_names else ""
        )

        body_plain = f"{prefix_plain}{clean_text}{att_footer_plain}"
        clean_html = str(escape(clean_text)).replace("\n", "<br/>")
        body_html = f"{prefix_html}{clean_html}{att_footer_html}"

        txn = uuid.uuid4().hex
        self._mx_call("PUT", f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{txn}", {
            "msgtype": "m.text",
            "body": body_plain,
            "format": "org.matrix.custom.html",
            "formatted_body": body_html,
        })

        for fname, mime, size_b, mxc in uploaded_atts:
            msgtype = "m.image" if mime.startswith("image/") else "m.file"
            self._mx_call(
                "PUT",
                f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{uuid.uuid4().hex}",
                {
                    "msgtype": msgtype,
                    "body": fname,
                    "filename": fname,
                    "url": mxc,
                    "info": {"mimetype": mime, "size": size_b},
                },
            )

        if room and not room.is_quiet:
            room.write({
                "last_message_id": msg.id,
                "last_subject": subj,
                "last_at": msg.date or fields.Datetime.now(),
            })
        return True

    # ─── Приём ответов из Element X → отправка письма через ERP ──────────────

    def _poll_matrix_replies(self):
        """Прочитать новые сообщения сотрудников в комнатах Почты ПМК и отправить ответ клиенту."""
        self.ensure_one()
        if not self.bot_access_token or not self.allow_reply_from_matrix:
            return 0

        filt = json.dumps({"room": {"timeline": {"limit": 20}, "ephemeral": {"types": []}}})
        qs = {"timeout": "0", "filter": filt}
        if self.matrix_since:
            qs["since"] = self.matrix_since
        data = self._mx_call("GET", "/_matrix/client/v3/sync?" + urllib.parse.urlencode(qs), timeout=25)
        next_batch = data.get("next_batch")

        # При первом sync просто запоминаем курсор, чтобы не отправлять старые сообщения
        if not self.matrix_since:
            if next_batch:
                self.matrix_since = next_batch
            return 0

        joined = (data.get("rooms") or {}).get("join") or {}
        Room = self.env["pmk.mail.matrix.room"].sudo()
        rooms_by_id = {
            r.matrix_room_id: r
            for r in Room.search([("bridge_id", "=", self.id), ("is_quiet", "=", False)])
        }

        sent_cnt = 0
        for room_id, rdata in joined.items():
            room = rooms_by_id.get(room_id)
            if not room:
                continue
            events = (rdata.get("timeline") or {}).get("events") or []
            for ev in events:
                if ev.get("type") != "m.room.message":
                    continue
                sender = ev.get("sender") or ""
                if not sender or sender == self.bot_user_id:
                    continue
                content = ev.get("content") or {}
                msgtype = content.get("msgtype") or "m.text"
                if msgtype not in ("m.text", "m.file", "m.image"):
                    continue
                body_txt = (content.get("body") or "").strip()
                att_ids = []
                if msgtype in ("m.file", "m.image") and content.get("url"):
                    try:
                        raw, mime = self._mx_download(content["url"])
                        fname = content.get("filename") or body_txt or "attachment.bin"
                        att = self.env["ir.attachment"].sudo().create({
                            "name": fname,
                            "type": "binary",
                            "datas": base64.b64encode(raw).decode("ascii"),
                            "mimetype": mime,
                        })
                        att_ids.append(att.id)
                        if body_txt == fname:
                            body_txt = ""
                    except Exception as exc:
                        _logger.warning("Failed to download Matrix reply attachment: %s", exc)

                if not body_txt and not att_ids:
                    continue

                self._send_email_reply_from_matrix(room, body_txt, att_ids, sender)
                sent_cnt += 1

        if next_batch:
            self.matrix_since = next_batch
        return sent_cnt

    def _send_email_reply_from_matrix(self, room, body_text, att_ids, mx_sender):
        """Создать и отправить ответ на email через штатный mail.client.compose."""
        self.ensure_one()
        parent = room.last_message_id
        raw_subj = (room.last_subject or (parent.subject if parent else "") or "Сообщение от ПМК Парк").strip()
        subj = raw_subj if raw_subj.lower().startswith("re:") else f"Re: {raw_subj}"
        body_html = f"<p>{escape(body_text).replace(chr(10), '<br/>')}</p>" if body_text else "<p>Во вложении файл.</p>"

        compose = self.env["mail.client.compose"].sudo().create({
            "account_id": self.account_id.id,
            "user_id": self.account_id.user_id.id or self.env.user.id,
            "email_to": room.sender_email,
            "subject": subj,
            "body_html": body_html,
            "parent_id": parent.id if parent else False,
            "compose_mode": "reply" if parent else "new",
            "attachment_ids": [(6, 0, att_ids)] if att_ids else False,
        })

        room_enc = urllib.parse.quote(room.matrix_room_id, safe="")
        is_safe_dry = bool(self.dry_run or self._is_neutralized())
        if is_safe_dry:
            notice = (
                f"📝 [Тестовый режим] Ответ для {room.sender_email} сохранён в черновик ERP "
                f"(Тема: {subj}). Реальное письмо наружу не отправлено."
            )
            self._mx_call("PUT", f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{uuid.uuid4().hex}", {
                "msgtype": "m.notice",
                "body": notice,
            })
            return

        try:
            compose.action_send()
            notice = f"✉️ Письмо отправлено на {room.sender_email} (Тема: {subj})"
        except Exception as exc:
            notice = f"⚠️ Не удалось отправить письмо на {room.sender_email}: {exc}"
        self._mx_call("PUT", f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{uuid.uuid4().hex}", {
            "msgtype": "m.notice",
            "body": notice,
        })

    # ─── Синхронизация и тестовые кнопки ─────────────────────────────────────

    def action_sync_now(self):
        self.ensure_one()
        if not self.space_room_id:
            self.action_setup_space()
        pushed = 0
        msgs = self.env["mail.client.message"].sudo().search(
            [("account_id", "=", self.account_id.id), ("id", ">", self.last_mail_id or 0)],
            order="id asc",
            limit=30,
        )
        for m in msgs:
            try:
                self._push_email_to_matrix(m)
                pushed += 1
            except Exception as exc:
                _logger.warning("Push email %s to Matrix failed: %s", m.id, exc)
            self.last_mail_id = m.id

        replied = 0
        try:
            replied = self._poll_matrix_replies()
        except Exception as exc:
            _logger.warning("Poll Matrix mail replies failed: %s", exc)

        self.write({
            "last_sync_at": fields.Datetime.now(),
            "status_note": f"Синхронизация: +{pushed} писем в Element, {replied} ответов ({fields.Datetime.now().strftime('%H:%M:%S')})",
        })
        return True

    def action_push_recent_test(self):
        """Тестовая кнопка: отправить последние 5 писем из базы в Space «Почта ПМК»."""
        self.ensure_one()
        if not self.space_room_id:
            self.action_setup_space()
        msgs = self.env["mail.client.message"].sudo().search(
            [("account_id", "=", self.account_id.id)],
            order="id desc",
            limit=5,
        )
        pushed = 0
        for m in reversed(msgs):
            self._push_email_to_matrix(m)
            pushed += 1
            if m.id > (self.last_mail_id or 0):
                self.last_mail_id = m.id
        # Инициализируем курсор ответов
        self._poll_matrix_replies()
        self.write({
            "last_sync_at": fields.Datetime.now(),
            "status_note": f"Тест: отправлено {pushed} последних писем в Space «Почта ПМК»",
        })
        return True

    @api.model
    def _cron_sync_mail_matrix(self):
        bridges = self.sudo().search([("active", "=", True), ("bot_access_token", "!=", False)])
        for b in bridges:
            try:
                b.action_sync_now()
            except Exception as exc:
                _logger.warning("Mail↔Matrix cron failed for %s: %s", b.name, exc)


class PmkMailMatrixRoom(models.Model):
    _name = "pmk.mail.matrix.room"
    _description = "Комната почтового отправителя в Matrix"
    _order = "last_at desc, id desc"

    bridge_id = fields.Many2one("pmk.mail.matrix.bridge", "Мост", required=True, ondelete="cascade", index=True)
    sender_email = fields.Char("Email отправителя", required=True, index=True)
    display_name = fields.Char("Имя / Компания")
    partner_id = fields.Many2one("res.partner", "Контрагент")
    matrix_room_id = fields.Char("Matrix Room ID", required=True, index=True)
    is_quiet = fields.Boolean("Тихая комната (рассылки/спам)", default=False)
    last_message_id = fields.Many2one("mail.client.message", "Последнее письмо")
    last_subject = fields.Char("Последняя тема")
    last_at = fields.Datetime("Последнее письмо от")

    _sql_constraints = [
        ("uniq_bridge_email", "unique(bridge_id, sender_email)", "Комната для этого email уже существует."),
    ]
