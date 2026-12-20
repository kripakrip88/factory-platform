# -*- coding: utf-8 -*-
"""Диалоги и сообщения единого окна мессенджеров + создание сделок с чертежами в 1 клик."""
import base64
import re
import time
import urllib.parse
import uuid
from datetime import datetime

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError


def _digits_tail(phone):
    digits = re.sub(r"\D+", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else digits


class PmkChatThread(models.Model):
    _name = "pmk.chat.thread"
    _description = "Диалог в мессенджере"
    _order = "last_message_at desc, id desc"

    channel_id = fields.Many2one("pmk.chat.channel", "Рабочий номер", required=True, ondelete="cascade", index=True)
    channel_type = fields.Selection(related="channel_id.channel_type", store=True, index=True)
    source_type = fields.Selection(
        [("whatsapp", "WhatsApp"), ("telegram", "Telegram"), ("max", "MAX"), ("mail", "Почта"), ("matrix", "Внутренний чат")],
        "Источник", default="whatsapp", index=True,
    )
    user_id = fields.Many2one(related="channel_id.user_id", store=True, index=True, string="Менеджер")

    external_peer_id = fields.Char("ID собеседника", required=True, index=True)
    peer_name = fields.Char("Имя клиента", required=True)
    peer_phone = fields.Char("Телефон клиента")
    peer_username = fields.Char("Username")
    avatar_128 = fields.Image("Аватар", max_width=128, max_height=128)
    avatar_mxc = fields.Char("Matrix avatar mxc", copy=False)

    partner_id = fields.Many2one("res.partner", "Контрагент", index=True)
    lead_ids = fields.Many2many("crm.lead", string="Связанные сделки")
    shared_user_ids = fields.Many2many(
        "res.users",
        "pmk_chat_thread_shared_user_rel",
        "thread_id",
        "user_id",
        string="Доступ сотрудникам",
    )

    last_message_at = fields.Datetime("Последнее сообщение", index=True)
    last_message_preview = fields.Char("Последний текст")
    unread_count = fields.Integer("Непрочитанных", default=0)

    message_ids = fields.One2many("pmk.chat.message", "thread_id", string="Сообщения")

    _sql_constraints = [
        ("uniq_channel_peer", "unique(channel_id, external_peer_id)", "Диалог для этого собеседника уже существует."),
    ]

    @api.model
    def _find_partner_by_phone(self, phone):
        tail = _digits_tail(phone)
        if not tail or len(tail) < 7:
            return self.env["res.partner"]
        self.env.cr.execute("""
            SELECT id FROM res_partner
             WHERE active = true
               AND regexp_replace(COALESCE(phone, ''), '[^0-9]', '', 'g') LIKE %s
             ORDER BY is_company DESC, id ASC
             LIMIT 1
        """, (f"%{tail}",))
        row = self.env.cr.fetchone()
        if not row:
            return self.env["res.partner"]
        partner = self.env["res.partner"].browse(row[0])
        return partner.commercial_partner_id or partner

    def _ensure_contact_in_company(self, company):
        """Автоматически добавляет собеседника чата в «Контактные лица» организации (без дублей)."""
        self.ensure_one()
        company = company.commercial_partner_id
        if not company or not company.is_company:
            return False
        phone = (self.peer_phone or "").strip()
        name = (self.peer_name or "").strip()
        tail = _digits_tail(phone)
        if not tail and not name:
            return False

        # Не создаём дубль, если номер уже стоит на самой компании или у кого-то из её контактных лиц
        if tail:
            if _digits_tail(company.phone) == tail:
                return False
            for ch in company.child_ids:
                if _digits_tail(ch.phone) == tail:
                    return ch
        elif name:
            if name.lower() == (company.name or "").strip().lower():
                return False
            for ch in company.child_ids:
                if (ch.name or "").strip().lower() == name.lower():
                    return ch

        src_labels = {"whatsapp": "WhatsApp", "telegram": "Telegram", "max": "Max", "matrix": "Чат"}
        src_label = src_labels.get(self.source_type or self.channel_type, "Мессенджер")
        return self.env["res.partner"].sudo().create({
            "parent_id": company.id,
            "type": "contact",
            "is_company": False,
            "name": name or phone,
            "phone": phone or False,
            "comment": f"Добавлен автоматически из {src_label}",
        })

    @api.model
    def link_thread_to_partner(self, thread_id, partner_id):
        """Привязать диалог к организации и автоматически добавить собеседника в её контактные лица."""
        thread = self.browse(int(thread_id)).exists()
        partner = self.env["res.partner"].browse(int(partner_id)).exists()
        if not thread or not partner:
            raise UserError(_("Диалог или контрагент не найдены."))
        company = partner.commercial_partner_id or partner
        thread.sudo().write({"partner_id": company.id})
        contact = thread._ensure_contact_in_company(company)
        return {
            "ok": True,
            "partner_id": company.id,
            "partner_name": company.name,
            "contact_created": bool(contact),
            "contact_name": contact.name if contact else "",
        }

    @api.model
    def _ingest_bridge_event(self, ev):
        """Сохранить событие от шлюза (Telegram / WhatsApp) в thread + message + attachments."""
        cid = int(ev.get("channel_id") or 0)
        channel = self.env["pmk.chat.channel"].sudo().browse(cid).exists()
        if not channel:
            return False

        peer_id = str(ev.get("peer_id") or "").strip()
        ext_id = str(ev.get("ext_msg_id") or "").strip()
        if not peer_id:
            return False

        Msg = self.env["pmk.chat.message"].sudo()
        if ext_id and Msg.search_count([("channel_id", "=", channel.id), ("external_id", "=", ext_id)], limit=1):
            return False

        thread = self.search([("channel_id", "=", channel.id), ("external_peer_id", "=", peer_id)], limit=1)
        peer_phone = (ev.get("peer_phone") or "").strip()
        peer_name = (ev.get("peer_name") or "").strip() or peer_phone or peer_id
        peer_username = (ev.get("peer_username") or "").strip()

        if not thread:
            partner = self._find_partner_by_phone(peer_phone) if peer_phone else self.env["res.partner"]
            thread = self.create({
                "channel_id": channel.id,
                "external_peer_id": peer_id,
                "peer_name": peer_name,
                "peer_phone": peer_phone,
                "peer_username": peer_username,
                "partner_id": partner.id if partner else False,
            })
        else:
            upd = {}
            if peer_phone and not thread.peer_phone:
                upd["peer_phone"] = peer_phone
                if not thread.partner_id:
                    partner = self._find_partner_by_phone(peer_phone)
                    if partner:
                        upd["partner_id"] = partner.id
            if peer_username and not thread.peer_username:
                upd["peer_username"] = peer_username
            if upd:
                thread.write(upd)

        sent_dt = fields.Datetime.now()
        raw_date = ev.get("date")
        if raw_date:
            try:
                sent_dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                pass

        direction = "out" if ev.get("direction") == "out" else "in"
        body = (ev.get("text") or "").strip()
        att_ids = []
        Attachment = self.env["ir.attachment"].sudo()
        for a in (ev.get("attachments") or []):
            if not a.get("data_b64"):
                continue
            att = Attachment.create({
                "name": a.get("filename") or "file.bin",
                "type": "binary",
                "datas": a["data_b64"],
                "mimetype": a.get("mimetype") or "application/octet-stream",
                "res_model": "pmk.chat.thread",
                "res_id": thread.id,
            })
            att_ids.append(att.id)

        Msg.create({
            "thread_id": thread.id,
            "channel_id": channel.id,
            "direction": direction,
            "body": body,
            "author_name": channel.user_id.name if direction == "out" else thread.peer_name,
            "sent_at": sent_dt,
            "external_id": ext_id,
            "attachment_ids": [(6, 0, att_ids)] if att_ids else False,
        })

        preview = body or (f"📎 {len(att_ids)} файл(а)" if att_ids else "")
        thread_upd = {
            "last_message_at": sent_dt,
            "last_message_preview": preview[:120],
        }
        if direction == "in":
            thread_upd["unread_count"] = (thread.unread_count or 0) + 1
        thread.write(thread_upd)
        channel.write({"last_sync_at": fields.Datetime.now()})
        return True

    # ─── RPC-методы для 3-колоночного OWL-окна «Чаты» ────────────────────
    def _avatar_meta(self):
        self.ensure_one()
        url = ""
        if self.avatar_128:
            url = f"/web/image/pmk.chat.thread/{self.id}/avatar_128"
        elif self.partner_id and self.partner_id.avatar_128:
            url = f"/web/image/res.partner/{self.partner_id.id}/avatar_128"
        name = (self.partner_id.name if self.partner_id else self.peer_name) or "?"
        words = [w for w in re.split(r"[\s«»\"'()]+", name.strip()) if w]
        initials = (words[0][0] + words[1][0]).upper() if len(words) >= 2 else (words[0][:2].upper() if words else "?")
        palette = ["#0284c7", "#0f766e", "#6d28d9", "#b45309", "#be123c", "#4d7c0f", "#4338ca", "#0891b2"]
        color = palette[self.id % len(palette)]
        return url, initials, color

    @api.model
    def get_hub_data(self, filter_type="all", channel_type="all", search=""):
        """Список диалогов и каналов с учётом прав (менеджер — свои, руководитель — все)."""
        domain = []
        if filter_type == "unread":
            domain.append(("unread_count", ">", 0))
        if channel_type in ("max", "mail"):
            domain.append(("source_type", "=", channel_type))
        elif channel_type in ("telegram", "whatsapp"):
            domain.append("|")
            domain.append(("source_type", "=", channel_type))
            domain.append(("channel_type", "=", channel_type))
        q = (search or "").strip()
        if q:
            domain += ["|", "|", "|",
                       ("peer_name", "ilike", q),
                       ("peer_phone", "ilike", q),
                       ("peer_username", "ilike", q),
                       ("partner_id.name", "ilike", q)]

        threads = self.search(domain, limit=120)
        channels = self.env["pmk.chat.channel"].search([])
        is_manager = (
            self.env.user.has_group("pmk_chats.group_chats_manager")
            or self.env.user.has_group("base.group_system")
        )
        mail_emails = {}
        if "pmk.mail.matrix.room" in self.env:
            rids = [t.external_peer_id for t in threads if t.external_peer_id]
            if rids:
                for mr in self.env["pmk.mail.matrix.room"].sudo().search([("matrix_room_id", "in", rids)]):
                    mail_emails[mr.matrix_room_id] = mr.sender_email or ""
        return {
            "is_manager": is_manager,
            "channels": [
                {
                    "id": c.id,
                    "name": c.name,
                    "channel_type": c.channel_type,
                    "phone": c.phone,
                    "state": c.state,
                    "user_name": c.user_id.name,
                    "status_note": c.status_note or "",
                }
                for c in channels
            ],
            "threads": [
                {
                    "id": t.id,
                    "channel_id": t.channel_id.sudo().id,
                    "channel_name": t.channel_id.sudo().name,
                    "channel_type": t.source_type or t.channel_type,
                    "manager_name": t.user_id.sudo().name,
                    "peer_name": t.peer_name,
                    "peer_phone": t.peer_phone or (t.partner_id.phone if t.partner_id else "") or "",
                    "peer_email": mail_emails.get(t.external_peer_id, "") or (t.partner_id.email if t.partner_id else "") or "",
                    "peer_username": t.peer_username or "",
                    "partner_id": t.partner_id.id if t.partner_id else False,
                    "partner_name": t.partner_id.name if t.partner_id else "",
                    "avatar_url": t._avatar_meta()[0],
                    "initials": t._avatar_meta()[1],
                    "avatar_color": t._avatar_meta()[2],
                    "last_message_at": fields.Datetime.to_string(t.last_message_at) if t.last_message_at else "",
                    "last_message_preview": t.last_message_preview or "",
                    "unread_count": t.unread_count or 0,
                    "lead_count": len(t.lead_ids),
                    "shared_count": len(t.shared_user_ids),
                    "is_shared_for_me": bool(t.user_id.sudo().id != self.env.user.id and self.env.user in t.shared_user_ids),
                    "can_manage_share": bool(is_manager or t.user_id.sudo().id == self.env.user.id),
                }
                for t in threads
            ],
        }

    @api.model
    def poll_now(self):
        """Ручной/периодический опрос шлюза из открытого окна «Чаты»."""
        created = self.env["pmk.chat.channel"].sudo()._cron_poll_bridge()
        return {"created": created}

    @api.model
    def get_thread_detail(self, thread_id):
        """Полная переписка + вложения + карточка клиента, сделки и счета."""
        thread = self.browse(int(thread_id)).exists()
        if not thread:
            return {}
        if thread.unread_count:
            thread.write({"unread_count": 0})

        msgs = []
        all_files = []
        last_dt = None
        for m in thread.message_ids.sorted(key=lambda r: (r.sent_at or fields.Datetime.now(), r.id)):
            atts = []
            for a in m.attachment_ids:
                mime = a.mimetype or ""
                fname = a.name or ""
                item = {
                    "id": a.id,
                    "name": fname,
                    "mimetype": mime,
                    "is_image": mime.startswith("image/"),
                    "is_pdf": mime == "application/pdf" or fname.lower().endswith(".pdf"),
                    "url": f"/web/content/{a.id}?download=false",
                    "download_url": f"/web/content/{a.id}?download=true",
                }
                atts.append(item)
                all_files.append(item)
            body_clean = (m.body or "").strip()
            att_names = {a["name"].strip().lower() for a in atts if a["name"]}
            is_file_only = bool(atts) and (not body_clean or body_clean.lower() in att_names)
            cur_dt = m.sent_at

            # Склеиваем файлы, пришедшие отдельными сообщениями следом за письмом (в пределах 3 минут, того же направления)
            if (
                is_file_only
                and msgs
                and msgs[-1]["direction"] == m.direction
                and last_dt and cur_dt
                and abs((cur_dt - last_dt).total_seconds()) <= 180
            ):
                msgs[-1]["attachments"].extend(atts)
                # Убираем дублирующую текстовую строку "📎 ИмяФайла..." из тела, если файлы уже прикреплены карточками
                prev_body = msgs[-1]["body"]
                if prev_body and "📎" in prev_body:
                    kept = [ln for ln in prev_body.splitlines() if not ln.strip().startswith("📎")]
                    msgs[-1]["body"] = "\n".join(kept).strip()
                continue

            if is_file_only:
                body_clean = ""

            # Определяем пересланное сообщение ("Переслано: Имя" / "Forwarded from: Имя")
            forwarded_info = None
            if body_clean:
                m_fwd = re.match(r"^(?:Переслано|Forwarded(?:\s+from)?)\s*:\s*([^\n]{1,120})(?:\n+)?", body_clean, re.I)
                if m_fwd:
                    fwd_name = m_fwd.group(1).strip().strip("*_")
                    body_clean = body_clean[m_fwd.end():].strip()
                    forwarded_info = self._resolve_forwarded_sender(fwd_name)

            msgs.append({
                "id": m.id,
                "direction": m.direction,
                "body": body_clean,
                "author_name": m.author_name or "",
                "sent_at": fields.Datetime.to_string(m.sent_at) if m.sent_at else "",
                "attachments": atts,
                "forwarded": forwarded_info,
            })
            last_dt = cur_dt

        partner_info = False
        leads_data = []
        orders_data = []
        if thread.partner_id:
            p = thread.partner_id.commercial_partner_id
            partner_info = {
                "id": p.id,
                "name": p.name,
                "vat": p.vat or "",
                "phone": p.phone or "",
                "email": p.email or "",
            }
            leads = (thread.lead_ids | self.env["crm.lead"].search(
                [("partner_id", "child_of", p.id), ("active", "=", True)], limit=10, order="id desc",
            ))
            orders = self.env["sale.order"].search(
                [("partner_id", "child_of", p.id), ("state", "!=", "cancel")], limit=8, order="id desc",
            )
            orders_data = [
                {
                    "id": o.id,
                    "name": o.name,
                    "amount_total": o.amount_total,
                    "date": fields.Date.to_string(o.date_order.date()) if o.date_order else "",
                }
                for o in orders
            ]
        else:
            leads = thread.lead_ids

        leads_data = [
            {
                "id": l.id,
                "name": l.name,
                "stage": l.stage_id.name if l.stage_id else "",
            }
            for l in leads[:12]
        ]

        av_url, av_init, av_col = thread._avatar_meta()
        owner = thread.user_id.sudo()
        owner_parts = [p for p in re.split(r"\s+", (owner.name or "").strip()) if p]
        owner_initials = "".join(p[0].upper() for p in owner_parts[:2]) or "Я"
        is_mgr = (
            self.env.user.has_group("pmk_chats.group_chats_manager")
            or self.env.user.has_group("base.group_system")
        )
        can_manage = bool(is_mgr or owner.id == self.env.user.id)
        shared_list = [
            {
                "id": u.id,
                "name": u.name,
                "avatar_url": f"/web/image/res.users/{u.id}/avatar_128",
            }
            for u in thread.shared_user_ids.sudo()
        ]
        ch = thread.channel_id.sudo()
        peer_email = ""
        if "pmk.mail.matrix.room" in self.env and thread.external_peer_id:
            mr = self.env["pmk.mail.matrix.room"].sudo().search(
                [("matrix_room_id", "=", thread.external_peer_id)], limit=1
            )
            if mr:
                peer_email = mr.sender_email or ""
        if not peer_email and thread.partner_id:
            peer_email = thread.partner_id.email or ""
        resolved_phone = thread.peer_phone or (thread.partner_id.phone if thread.partner_id else "") or ""
        return {
            "id": thread.id,
            "channel_id": ch.id,
            "channel_name": ch.name,
            "channel_type": thread.source_type or thread.channel_type,
            "channel_state": ch.state,
            "peer_name": thread.peer_name,
            "peer_phone": resolved_phone,
            "peer_email": peer_email,
            "peer_username": thread.peer_username or "",
            "avatar_url": av_url,
            "initials": av_init,
            "avatar_color": av_col,
            "owner_name": owner.name or "Мы",
            "owner_initials": owner_initials,
            "owner_avatar_url": f"/web/image/res.users/{owner.id}/avatar_128" if owner else "",
            "can_send": can_manage,
            "can_manage_share": can_manage,
            "shared_users": shared_list,
            "partner": partner_info,
            "leads": leads_data,
            "orders": orders_data,
            "files_count": len(all_files),
            "messages": msgs,
        }

    @api.model
    def send_message(self, thread_id, body="", file_b64=None, filename=None):
        """Отправить ответ/файл клиенту через шлюз и сохранить в ленте."""
        thread = self.browse(int(thread_id)).exists()
        if not thread:
            raise UserError(_("Диалог не найден."))
        text = (body or "").strip()
        if not text and not file_b64:
            raise UserError(_("Введите текст сообщения или прикрепите файл."))
        ch = thread.channel_id.sudo()
        is_mgr = (
            self.env.user.has_group("pmk_chats.group_chats_manager")
            or self.env.user.has_group("base.group_system")
        )
        if not is_mgr and ch.user_id.id != self.env.user.id:
            raise UserError(_("Этот диалог открыт вам только для просмотра — отправлять сообщения может владелец рабочего номера."))
        if ch.state != "connected":
            raise UserError(_("Канал «%s» не подключён — авторизуйте его в настройках каналов.") % ch.name)

        if ch.channel_type == "matrix":
            import mimetypes
            import urllib.parse
            import uuid

            room_enc = urllib.parse.quote(thread.external_peer_id, safe="")
            txn_id = uuid.uuid4().hex
            if file_b64:
                raw = base64.b64decode(file_b64)
                fname = filename or "file.bin"
                mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
                up = ch._matrix_call(
                    "POST",
                    "/_matrix/media/v3/upload?" + urllib.parse.urlencode({"filename": fname}),
                    raw_bytes=raw,
                    content_type=mime,
                )
                mxc = up.get("content_uri")
                msgtype = "m.image" if mime.startswith("image/") else "m.file"
                res = ch._matrix_call(
                    "PUT",
                    f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{txn_id}",
                    {"msgtype": msgtype, "body": text or fname, "filename": fname, "url": mxc, "info": {"mimetype": mime, "size": len(raw)}},
                )
            else:
                res = ch._matrix_call(
                    "PUT",
                    f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{txn_id}",
                    {"msgtype": "m.text", "body": text},
                )
            ext_id = str(res.get("event_id") or "")
        else:
            res = ch._bridge_call("POST", f"/sessions/{ch.id}/send", {
                "peer": thread.external_peer_id,
                "text": text,
                "file_b64": file_b64 or None,
                "filename": filename or None,
            })
            ext_id = str(res.get("ext_msg_id") or "")
        att_ids = []
        if file_b64:
            att = self.env["ir.attachment"].sudo().create({
                "name": filename or "file.bin",
                "type": "binary",
                "datas": file_b64,
                "res_model": "pmk.chat.thread",
                "res_id": thread.id,
            })
            att_ids.append(att.id)

        now = fields.Datetime.now()
        self.env["pmk.chat.message"].sudo().create({
            "thread_id": thread.id,
            "channel_id": ch.id,
            "direction": "out",
            "body": text,
            "author_name": self.env.user.name,
            "sent_at": now,
            "external_id": ext_id,
            "attachment_ids": [(6, 0, att_ids)] if att_ids else False,
        })
        thread.write({
            "last_message_at": now,
            "last_message_preview": (text or f"📎 {filename}")[:120],
        })
        return {"ok": True}

    @api.model
    def create_lead_from_thread(self, thread_id, lead_name=None):
        """Создать сделку CRM из чата + перенести текст заявки и все чертежи/фото."""
        thread = self.browse(int(thread_id)).exists()
        if not thread:
            raise UserError(_("Диалог не найден."))

        src_type = thread.source_type or thread.channel_type
        src_labels = {
            "whatsapp": "WhatsApp",
            "telegram": "Telegram",
            "max": "Max",
            "matrix": "Чат",
        }
        src_label = src_labels.get(src_type, (src_type or "Чат").upper())
        title = (lead_name or "").strip() or f"Заявка из {src_label}: {thread.partner_id.name or thread.peer_name}"
        recent = thread.message_ids.sorted(key=lambda r: (r.sent_at or fields.Datetime.now(), r.id))[-15:]
        desc_lines = [
            f"<p><strong>Источник:</strong> {escape(thread.channel_id.name)} ({escape(thread.peer_name)}"
            + (f", {escape(thread.peer_phone)}" if thread.peer_phone else "")
            + ")</p>"
        ]
        for m in recent:
            who = "Мы" if m.direction == "out" else m.author_name or thread.peer_name
            if m.body:
                desc_lines.append(f"<p><b>{escape(who)}:</b> {escape(m.body)}</p>")

        lead_vals = {
            "name": title,
            "type": "opportunity",
            "partner_id": thread.partner_id.id if thread.partner_id else False,
            "contact_name": thread.peer_name,
            "phone": thread.peer_phone or False,
            "user_id": thread.user_id.id or self.env.user.id,
            "description": Markup("".join(desc_lines)),
        }
        Lead = self.env["crm.lead"]
        if "pmk_source" in Lead._fields and src_type in ("whatsapp", "telegram", "max"):
            allowed_keys = {k for k, _lbl in Lead._fields["pmk_source"].selection}
            if src_type in allowed_keys:
                lead_vals["pmk_source"] = src_type
        lead = Lead.create(lead_vals)
        thread.write({"lead_ids": [(4, lead.id)]})

        # Копируем все чертежи / фото / PDF из чата в сделку
        copied = 0
        Attachment = self.env["ir.attachment"].sudo()
        for m in thread.message_ids:
            for att in m.attachment_ids:
                att.copy({"res_model": "crm.lead", "res_id": lead.id})
                copied += 1
        if copied:
            lead.message_post(body=f"Прикреплено {copied} файл(ов) из чата ({thread.channel_id.name}).")

        return {"lead_id": lead.id, "files_copied": copied}

    @api.model
    def attach_files_to_lead(self, thread_id, lead_id):
        """Прикрепить все чертежи/фото чата к существующей сделке."""
        thread = self.browse(int(thread_id)).exists()
        lead = self.env["crm.lead"].browse(int(lead_id)).exists()
        if not thread or not lead:
            raise UserError(_("Диалог или сделка не найдены."))
        thread.write({"lead_ids": [(4, lead.id)]})
        copied = 0
        for m in thread.message_ids:
            for att in m.attachment_ids:
                att.copy({"res_model": "crm.lead", "res_id": lead.id})
                copied += 1
        if copied:
            lead.message_post(body=f"Добавлено {copied} файл(ов) из чата ({thread.channel_id.sudo().name}).")
        return {"files_copied": copied}

    @api.model
    def toggle_thread_unread(self, thread_id):
        """Переключить отметку непрочитанности у диалога."""
        thread = self.browse(int(thread_id)).exists()
        if not thread:
            raise UserError(_("Диалог не найден."))
        new_cnt = 0 if thread.unread_count else 1
        thread.write({"unread_count": new_cnt})
        return {"unread_count": new_cnt}

    @api.model
    def get_share_candidates(self, thread_id):
        """Список внутренних сотрудников ERP для выдачи доступа к диалогу."""
        thread = self.browse(int(thread_id)).exists()
        if not thread:
            raise UserError(_("Диалог не найден."))
        owner_id = thread.user_id.sudo().id
        users = self.env["res.users"].sudo().search([
            ("active", "=", True),
            ("share", "=", False),
            ("id", "!=", owner_id),
        ], order="name asc", limit=100)
        selected = set(thread.shared_user_ids.ids)
        return {
            "owner_name": thread.user_id.sudo().name,
            "selected_ids": list(selected),
            "users": [
                {
                    "id": u.id,
                    "name": u.name,
                    "login": u.login or "",
                    "avatar_url": f"/web/image/res.users/{u.id}/avatar_128",
                }
                for u in users
            ],
        }

    @api.model
    def set_thread_shared_users(self, thread_id, user_ids):
        """Обновить список сотрудников, имеющих доступ к просмотру переписки."""
        thread = self.browse(int(thread_id)).exists()
        if not thread:
            raise UserError(_("Диалог не найден."))
        is_mgr = (
            self.env.user.has_group("pmk_chats.group_chats_manager")
            or self.env.user.has_group("base.group_system")
        )
        if not is_mgr and thread.user_id.sudo().id != self.env.user.id:
            raise UserError(_("Только владелец рабочего номера или руководитель может менять доступ к диалогу."))
        clean_ids = [int(uid) for uid in (user_ids or []) if int(uid) != thread.user_id.sudo().id]
        thread.sudo().write({"shared_user_ids": [(6, 0, clean_ids)]})
        return {"ok": True, "shared_count": len(clean_ids)}

    @api.model
    def search_link_targets(self, target_model, query="", thread_id=False):
        """Быстрый поиск сделок, счетов или организаций для привязки."""
        if target_model not in ("crm.lead", "sale.order", "res.partner"):
            raise UserError(_("Неподдерживаемый тип документа."))
        q = (query or "").strip()
        thread = self.browse(int(thread_id)).exists() if thread_id else self.browse()
        partner_id = thread.partner_id.commercial_partner_id.id if thread and thread.partner_id else False

        if target_model == "res.partner":
            dom = [("active", "=", True), ("is_company", "=", True)]
            if q:
                dom += ["|", ("name", "ilike", q), ("vat", "ilike", q)]
            recs = self.env["res.partner"].search(dom, order="name asc", limit=25)
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "sub": " · ".join(x for x in [f"ИНН {r.vat}" if r.vat else "", r.phone or ""] if x),
                }
                for r in recs[:20]
            ]

        if target_model == "crm.lead":
            dom = [("active", "=", True)]
            if q:
                dom += ["|", ("name", "ilike", q), ("partner_id.name", "ilike", q)]
            recs = self.env["crm.lead"].search(dom, order="id desc", limit=25)
            # Поднимаем сделки этого контрагента вверх списка
            if partner_id:
                recs = recs.sorted(key=lambda r: (0 if r.partner_id.commercial_partner_id.id == partner_id else 1, -r.id))
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "sub": " · ".join(x for x in [r.partner_id.name, r.stage_id.name] if x),
                }
                for r in recs[:20]
            ]

        dom = [("state", "!=", "cancel")]
        if q:
            dom += ["|", ("name", "ilike", q), ("partner_id.name", "ilike", q)]
        recs = self.env["sale.order"].search(dom, order="id desc", limit=25)
        if partner_id:
            recs = recs.sorted(key=lambda r: (0 if r.partner_id.commercial_partner_id.id == partner_id else 1, -r.id))
        return [
            {
                "id": r.id,
                "name": f"Счёт № {r.name}",
                "sub": " · ".join(
                    x for x in [
                        r.partner_id.name,
                        f"{int(round(r.amount_total or 0)):,} ₽".replace(",", " "),
                    ] if x
                ),
            }
            for r in recs[:20]
        ]

    @api.model
    def attach_message_to_record(self, message_id, target_model, target_id, attachment_id=False):
        """Привязать сообщение и/или файл из чата к сделке (crm.lead) или счёту (sale.order)."""
        if target_model not in ("crm.lead", "sale.order"):
            raise UserError(_("Неподдерживаемый тип документа."))
        msg = self.env["pmk.chat.message"].browse(int(message_id)).exists()
        if not msg:
            raise UserError(_("Сообщение не найдено."))
        record = self.env[target_model].browse(int(target_id)).exists()
        if not record:
            raise UserError(_("Документ не найден."))

        atts = msg.attachment_ids
        if attachment_id:
            atts = atts.filtered(lambda a: a.id == int(attachment_id))

        copied = 0
        new_att_ids = []
        for att in atts.sudo():
            dup = att.copy({"res_model": target_model, "res_id": record.id})
            new_att_ids.append(dup.id)
            copied += 1

        thread = msg.thread_id
        ch_name = thread.channel_id.sudo().name
        who = msg.author_name or ("Мы" if msg.direction == "out" else thread.peer_name)
        parts = [f"<p><strong>Из чата ({escape(ch_name)} / {escape(thread.peer_name)}):</strong></p>"]
        if msg.body:
            parts.append(f"<p><b>{escape(who)}:</b> {escape(msg.body)}</p>")
        if copied:
            parts.append(f"<p>Прикреплено файлов: {copied}</p>")

        record.message_post(
            body=Markup("".join(parts)),
            attachment_ids=new_att_ids,
        )
        if target_model == "crm.lead" and record.id not in thread.lead_ids.ids:
            thread.sudo().write({"lead_ids": [(4, record.id)]})
        return {"ok": True, "files_copied": copied, "record_name": record.display_name}

    @api.model
    def forward_message_to_thread(self, message_id, target_thread_id, attachment_id=False, attachment_ids=False):
        """Переслать файл и/или текст сообщения в другой диалог."""
        msg = self.env["pmk.chat.message"].browse(int(message_id)).exists()
        if not msg:
            raise UserError(_("Сообщение не найдено."))
        target = self.browse(int(target_thread_id)).exists()
        if not target:
            raise UserError(_("Целевой диалог не найден."))

        if attachment_id:
            atts = self.env["ir.attachment"].sudo().browse([int(attachment_id)]).exists()
        elif attachment_ids:
            atts = self.env["ir.attachment"].sudo().browse([int(x) for x in attachment_ids if x]).exists()
        else:
            atts = msg.attachment_ids

        sent = 0
        text = (msg.body or "").strip()
        if atts:
            for idx, att in enumerate(atts.sudo()):
                b64 = att.datas.decode("ascii") if isinstance(att.datas, bytes) else (att.datas or "")
                self.send_message(
                    target.id,
                    body=text if idx == 0 else "",
                    file_b64=b64 or None,
                    filename=att.name,
                )
                sent += 1
        elif text:
            self.send_message(target.id, body=text)
            sent = 1
        else:
            raise UserError(_("В сообщении нет ни текста, ни файлов для пересылки."))
        return {"ok": True, "sent": sent, "target_name": target.peer_name}

    @api.model
    def _resolve_forwarded_sender(self, fwd_name):
        """Найти автора пересланного сообщения среди чатов и контрагентов ERP (аватар, телефон, email, ссылка на чат)."""
        name = (fwd_name or "").strip()
        if not name:
            return None
        parts = [p for p in re.split(r"\s+", name) if p]
        initials = "".join(p[0].upper() for p in parts[:2]) or "?"
        palette = ["#2563eb", "#059669", "#7c3aed", "#d97706", "#0891b2", "#be123c"]
        color = palette[sum(ord(c) for c in name) % len(palette)]
        info = {
            "name": name,
            "thread_id": False,
            "partner_id": False,
            "partner_name": "",
            "phone": "",
            "email": "",
            "avatar_url": "",
            "initials": initials,
            "avatar_color": color,
        }
        # 1. Ищем среди существующих чатов
        t = self.sudo().search([("peer_name", "ilike", name)], limit=1)
        if t:
            av_url, av_init, av_col = t._avatar_meta()
            info.update({
                "thread_id": t.id,
                "phone": t.peer_phone or "",
                "avatar_url": av_url or "",
                "initials": av_init or initials,
                "avatar_color": av_col or color,
            })
            if t.partner_id:
                p = t.partner_id
                info.update({
                    "partner_id": p.id,
                    "partner_name": p.name or "",
                    "phone": info["phone"] or p.phone or getattr(p, "mobile", "") or "",
                    "email": p.email or "",
                })
        # 2. Если контрагент/телефон не нашлись — ищем в res.partner
        if not info["partner_id"] and len(name) >= 3:
            p = self.env["res.partner"].sudo().search([("name", "ilike", name)], limit=1)
            if p:
                info["partner_id"] = p.id
                info["partner_name"] = p.name or ""
                if not info["phone"]:
                    info["phone"] = p.phone or getattr(p, "mobile", "") or ""
                if not info["email"]:
                    info["email"] = p.email or ""
                if not info["avatar_url"] and p.image_128:
                    info["avatar_url"] = f"/web/image/res.partner/{p.id}/image_128"
        return info

    @api.model
    def _normalize_ru_phone(self, raw):
        digits = re.sub(r"\D+", "", raw or "")
        if len(digits) == 10 and digits.startswith("9"):
            return "+7" + digits
        if len(digits) == 11 and digits.startswith("8"):
            return "+7" + digits[1:]
        if len(digits) == 11 and digits.startswith("7"):
            return "+" + digits
        if len(digits) >= 10:
            return "+" + digits
        return ""

    @api.model
    def _find_bot_room(self, ch, bot_mxid):
        """Найти незашифрованную комнату управления с указанным ботом (@maxbot / @whatsappbot)."""
        try:
            b_enc = urllib.parse.quote(bot_mxid, safe="")
            jr = ch._matrix_call("GET", f"/_synapse/admin/v1/users/{b_enc}/joined_rooms", timeout=8)
            rids = (jr or {}).get("joined_rooms") or []
            my_mxid = (ch.matrix_user_id or "").strip()
            for rid in rids:
                r_enc = urllib.parse.quote(rid, safe="")
                det = ch._matrix_call("GET", f"/_synapse/admin/v1/rooms/{r_enc}", timeout=8) or {}
                if det.get("encryption"):
                    continue
                if det.get("joined_members", 0) != 2:
                    continue
                mem = ch._matrix_call("GET", f"/_synapse/admin/v1/rooms/{r_enc}/members", timeout=8) or {}
                members = mem.get("members") or []
                if bot_mxid in members and (not my_mxid or my_mxid in members):
                    return rid
        except Exception:
            return None
        return None

    @api.model
    def _ask_bot_and_wait(self, ch, room_id, bot_mxid, command_text, wait_sec=4.0, skip_substr=""):
        """Отправить команду боту в Matrix и дождаться его ответа."""
        r_enc = urllib.parse.quote(room_id, safe="")
        before_ts = int(time.time() * 1000) - 500
        ch._matrix_call(
            "PUT",
            f"/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{uuid.uuid4().hex}",
            {"msgtype": "m.text", "body": command_text},
            timeout=10,
        )
        deadline = time.time() + wait_sec
        last_reply = ""
        while time.time() < deadline:
            time.sleep(0.7)
            msgs = ch._matrix_call("GET", f"/_synapse/admin/v1/rooms/{r_enc}/messages?limit=6&dir=b", timeout=8) or {}
            for ev in msgs.get("chunk") or []:
                if ev.get("type") != "m.room.message":
                    continue
                if ev.get("sender") != bot_mxid:
                    continue
                if (ev.get("origin_server_ts") or 0) < before_ts:
                    continue
                body = ((ev.get("content") or {}).get("body") or "").strip()
                if not body:
                    continue
                if skip_substr and skip_substr in body:
                    continue
                return body
        return last_reply

    @api.model
    def lookup_contact_channels(self, query):
        """Проверить номер телефона / email / имя и показать доступные мессенджеры (MAX, WhatsApp, Почта)."""
        q = (query or "").strip()
        if not q:
            return {"error": "Введите номер телефона, email или имя контрагента."}

        phone = self._normalize_ru_phone(q)
        email = q.lower() if ("@" in q and "." in q) else ""

        # 1. Ищем контрагента в Odoo
        Partner = self.env["res.partner"].sudo()
        partner = Partner.browse()
        if phone:
            partner = self._find_partner_by_phone(phone)
        elif email:
            partner = Partner.search([("email_normalized", "=", email)], limit=1)
        else:
            partner = Partner.search([("name", "ilike", q)], limit=1)

        if partner:
            if not phone:
                phone = self._normalize_ru_phone(partner.phone or getattr(partner, "mobile", "") or "")
            if not email and partner.email:
                email = partner.email.strip().lower()

        partner_info = False
        if partner:
            partner_info = {
                "id": partner.id,
                "name": partner.name,
                "phone": phone,
                "email": email,
                "avatar_url": f"/web/image/res.partner/{partner.id}/image_128" if partner.image_128 else "",
            }

        # 2. Уже существующие диалоги в ERP
        tail = _digits_tail(phone)
        existing_by_type = {}
        if tail or email or partner:
            dom = []
            if tail:
                dom = [("peer_phone", "ilike", tail)]
            elif email:
                dom = [("peer_name", "ilike", email)]
            elif partner:
                dom = [("partner_id", "=", partner.id)]
            for t in self.sudo().search(dom, limit=10):
                st = t.source_type or t.channel_type
                if st not in existing_by_type:
                    existing_by_type[st] = t

        is_neutralized = str(
            self.env["ir.config_parameter"].sudo().get_param("database.is_neutralized") or ""
        ).lower() in ("1", "true", "yes")

        channels = []
        ch = self.env["pmk.chat.channel"].sudo().search(
            [("channel_type", "=", "matrix"), ("matrix_access_token", "!=", False)], limit=1
        )

        # --- MAX ---
        max_entry = {
            "type": "max",
            "label": "MAX",
            "status": "not_found",
            "detail": "Укажите номер телефона для проверки в MAX",
            "peer_name": (partner.name if partner else ""),
            "avatar_url": "",
            "target": phone,
            "existing_thread_id": existing_by_type["max"].id if "max" in existing_by_type else False,
        }
        if "max" in existing_by_type:
            t = existing_by_type["max"]
            max_entry.update({
                "status": "found",
                "detail": f"Диалог уже есть: {t.peer_name}",
                "peer_name": t.peer_name,
                "avatar_url": t._avatar_meta()[0],
            })
        elif phone:
            if is_neutralized:
                max_entry.update({"status": "test", "detail": "Тестовая база — живая проверка MAX работает на боевом"})
            elif ch:
                max_rid = self._find_bot_room(ch, "@maxbot:chat.erppark.ru")
                if max_rid:
                    reply = self._ask_bot_and_wait(
                        ch, max_rid, "@maxbot:chat.erppark.ru",
                        f"поиск {phone}", wait_sec=5.0, skip_substr="Поиск пользователя",
                    )
                    # Отменяем интерактивный вопрос "Создать комнату? да / нет", чтобы не завис
                    if "да / нет" in reply.lower():
                        try:
                            r_enc = urllib.parse.quote(max_rid, safe="")
                            ch._matrix_call(
                                "PUT",
                                f"/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{uuid.uuid4().hex}",
                                {"msgtype": "m.text", "body": "нет"},
                                timeout=6,
                            )
                        except Exception:
                            pass
                    if "Найден пользователь" in reply:
                        m_name = re.search(r"Имя:\s*(.+)", reply)
                        m_av = re.search(r"(https?://\S+?)[\)\s]", reply)
                        found_name = m_name.group(1).strip() if m_name else phone
                        max_entry.update({
                            "status": "found",
                            "detail": f"Найден в MAX: {found_name}",
                            "peer_name": found_name,
                            "avatar_url": m_av.group(1).strip() if m_av else "",
                        })
                    elif reply:
                        max_entry.update({"status": "not_found", "detail": "Номер не найден в MAX"})
                    else:
                        max_entry.update({"status": "offline", "detail": "MAX-бот не ответил вовремя"})
                else:
                    max_entry.update({"status": "offline", "detail": "Чат управления MAX-бота не найден"})
        channels.append(max_entry)

        # --- WhatsApp ---
        wa_entry = {
            "type": "whatsapp",
            "label": "WhatsApp",
            "status": "not_found",
            "detail": "Укажите номер телефона для проверки в WhatsApp",
            "peer_name": (partner.name if partner else ""),
            "avatar_url": "",
            "target": phone,
            "existing_thread_id": existing_by_type["whatsapp"].id if "whatsapp" in existing_by_type else False,
        }
        if "whatsapp" in existing_by_type:
            t = existing_by_type["whatsapp"]
            wa_entry.update({
                "status": "found",
                "detail": f"Диалог уже есть: {t.peer_name}",
                "peer_name": t.peer_name,
                "avatar_url": t._avatar_meta()[0],
            })
        elif phone:
            if is_neutralized:
                wa_entry.update({"status": "test", "detail": "Тестовая база — живая проверка WhatsApp работает на боевом"})
            elif ch:
                wa_rid = self._find_bot_room(ch, "@whatsappbot:chat.erppark.ru")
                if wa_rid:
                    reply = self._ask_bot_and_wait(
                        ch, wa_rid, "@whatsappbot:chat.erppark.ru",
                        f"resolve-identifier {phone}", wait_sec=4.0,
                    )
                    rl = (reply or "").lower()
                    if "not logged in" in rl:
                        wa_entry.update({"status": "offline", "detail": "WhatsApp не авторизован на сервере"})
                    elif "found" in rl and "not found" not in rl and "failed" not in rl:
                        wa_entry.update({"status": "found", "detail": f"Найден в WhatsApp ({phone})"})
                    elif reply:
                        wa_entry.update({"status": "not_found", "detail": "Номер не зарегистрирован в WhatsApp"})
                    else:
                        wa_entry.update({"status": "offline", "detail": "WhatsApp-бот не ответил"})
                else:
                    wa_entry.update({"status": "offline", "detail": "WhatsApp-мост не подключён"})
        channels.append(wa_entry)

        # --- Почта ---
        mail_entry = {
            "type": "mail",
            "label": "Почта",
            "status": "found" if email else "not_found",
            "detail": email if email else "Email не указан (введите email или выберите контрагента с почтой)",
            "peer_name": (partner.name if partner else email),
            "avatar_url": "",
            "target": email,
            "existing_thread_id": existing_by_type["mail"].id if "mail" in existing_by_type else False,
        }
        if email and not mail_entry["existing_thread_id"] and "pmk.mail.matrix.room" in self.env:
            mr = self.env["pmk.mail.matrix.room"].sudo().search([("sender_email", "=", email)], limit=1)
            if mr:
                ex_t = self.sudo().search([("external_peer_id", "=", mr.matrix_room_id)], limit=1)
                if ex_t:
                    mail_entry["existing_thread_id"] = ex_t.id
                    mail_entry["detail"] = f"Диалог уже есть ({email})"
        channels.append(mail_entry)

        return {
            "phone": phone,
            "email": email,
            "partner": partner_info,
            "channels": channels,
            "is_neutralized": is_neutralized,
        }

    @api.model
    def start_new_chat(self, channel_type, target, peer_name="", existing_thread_id=False):
        """Открыть существующий или создать новый диалог в MAX / WhatsApp / Почте."""
        if existing_thread_id:
            t = self.browse(int(existing_thread_id)).exists()
            if t:
                return {"ok": True, "thread_id": t.id}

        is_neutralized = str(
            self.env["ir.config_parameter"].sudo().get_param("database.is_neutralized") or ""
        ).lower() in ("1", "true", "yes")
        if is_neutralized:
            raise UserError(_("В тестовой базе создание новых чатов наружу отключено (работает на боевом erppark.ru)."))

        ch = self.env["pmk.chat.channel"].sudo().search(
            [("channel_type", "=", "matrix"), ("matrix_access_token", "!=", False)], limit=1
        )
        if not ch:
            raise UserError(_("Не найден подключённый Matrix-канал."))

        target = (target or "").strip()
        if not target:
            raise UserError(_("Не указан номер телефона или email."))

        room_id = None
        final_name = (peer_name or target).strip()
        peer_phone = ""

        if channel_type == "max":
            phone = self._normalize_ru_phone(target)
            if not phone:
                raise UserError(_("Укажите корректный номер телефона для MAX."))
            peer_phone = phone
            max_rid = self._find_bot_room(ch, "@maxbot:chat.erppark.ru")
            if not max_rid:
                raise UserError(_("Чат управления @maxbot не найден."))
            reply1 = self._ask_bot_and_wait(
                ch, max_rid, "@maxbot:chat.erppark.ru",
                f"поиск {phone}", wait_sec=5.0, skip_substr="Поиск пользователя",
            )
            if "Найден пользователь" not in reply1:
                raise UserError(_("Пользователь %s не найден в MAX.") % phone)
            m_name = re.search(r"Имя:\s*(.+)", reply1)
            if m_name:
                final_name = m_name.group(1).strip()
            reply2 = self._ask_bot_and_wait(
                ch, max_rid, "@maxbot:chat.erppark.ru",
                "да", wait_sec=6.0,
            )
            m_rid = re.search(r"(![A-Za-z0-9_.:-]+)", reply2 or "")
            if not m_rid:
                raise UserError(_("MAX-бот не вернул ID комнаты: %s") % (reply2 or "таймаут"))
            room_id = m_rid.group(1).rstrip(")")

        elif channel_type == "whatsapp":
            phone = self._normalize_ru_phone(target)
            if not phone:
                raise UserError(_("Укажите корректный номер телефона для WhatsApp."))
            peer_phone = phone
            wa_rid = self._find_bot_room(ch, "@whatsappbot:chat.erppark.ru")
            if not wa_rid:
                raise UserError(_("Чат управления @whatsappbot не найден."))
            reply = self._ask_bot_and_wait(
                ch, wa_rid, "@whatsappbot:chat.erppark.ru",
                f"start-chat {phone}", wait_sec=6.0,
            )
            m_rid = re.search(r"(![A-Za-z0-9_.:-]+)", reply or "")
            if not m_rid:
                raise UserError(_("WhatsApp не смог открыть чат: %s") % (reply or "таймаут"))
            room_id = m_rid.group(1).rstrip(")")

        elif channel_type == "mail":
            email = target.lower()
            bridge = self.env["pmk.mail.matrix.bridge"].sudo().search([("active", "=", True)], limit=1)
            if not bridge:
                raise UserError(_("Почтовый мост не настроен."))
            partner = self.env["res.partner"].sudo().search([("email_normalized", "=", email)], limit=1)
            mr = bridge._get_or_create_sender_room(email, final_name, partner=partner)
            room_id = mr.matrix_room_id
            final_name = (partner.name if partner else "") or mr.display_name or email
        else:
            raise UserError(_("Неподдерживаемый канал: %s") % channel_type)

        existing = self.sudo().search([("channel_id", "=", ch.id), ("external_peer_id", "=", room_id)], limit=1)
        if existing:
            return {"ok": True, "thread_id": existing.id}

        partner = self._find_partner_by_phone(peer_phone) if peer_phone else self.env["res.partner"]
        if not partner and channel_type == "mail":
            partner = self.env["res.partner"].sudo().search([("email_normalized", "=", target.lower())], limit=1)
        new_thread = self.sudo().create({
            "channel_id": ch.id,
            "source_type": channel_type,
            "external_peer_id": room_id,
            "peer_name": final_name,
            "peer_phone": peer_phone,
            "partner_id": partner.id if partner else False,
            "last_message_at": fields.Datetime.now(),
        })
        return {"ok": True, "thread_id": new_thread.id}


class PmkChatMessage(models.Model):
    _name = "pmk.chat.message"
    _description = "Сообщение в мессенджере"
    _order = "sent_at asc, id asc"

    thread_id = fields.Many2one("pmk.chat.thread", "Диалог", required=True, ondelete="cascade", index=True)
    channel_id = fields.Many2one("pmk.chat.channel", "Канал", required=True, ondelete="cascade", index=True)
    direction = fields.Selection([("in", "Входящее"), ("out", "Исходящее")], "Направление", required=True, default="in")
    body = fields.Text("Текст")
    author_name = fields.Char("Автор")
    sent_at = fields.Datetime("Время", default=fields.Datetime.now, index=True)
    external_id = fields.Char("Внешний ID", index=True)
    attachment_ids = fields.Many2many("ir.attachment", string="Файлы / чертежи")
