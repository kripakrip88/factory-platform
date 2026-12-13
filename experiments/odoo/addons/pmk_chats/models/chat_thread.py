# -*- coding: utf-8 -*-
"""Диалоги и сообщения единого окна мессенджеров + создание сделок с чертежами в 1 клик."""
import base64
import re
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
        [("whatsapp", "WhatsApp"), ("telegram", "Telegram"), ("max", "MAX"), ("matrix", "Внутренний чат")],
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
        if channel_type == "max":
            domain.append(("source_type", "=", "max"))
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
                    "peer_phone": t.peer_phone or "",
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
        for m in thread.message_ids.sorted(key=lambda r: (r.sent_at or fields.Datetime.now(), r.id)):
            atts = []
            for a in m.attachment_ids:
                mime = a.mimetype or ""
                item = {
                    "id": a.id,
                    "name": a.name,
                    "mimetype": mime,
                    "is_image": mime.startswith("image/"),
                    "url": f"/web/content/{a.id}?download=false",
                    "download_url": f"/web/content/{a.id}?download=true",
                }
                atts.append(item)
                all_files.append(item)
            msgs.append({
                "id": m.id,
                "direction": m.direction,
                "body": m.body or "",
                "author_name": m.author_name or "",
                "sent_at": fields.Datetime.to_string(m.sent_at) if m.sent_at else "",
                "attachments": atts,
            })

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
        return {
            "id": thread.id,
            "channel_id": ch.id,
            "channel_name": ch.name,
            "channel_type": thread.source_type or thread.channel_type,
            "channel_state": ch.state,
            "peer_name": thread.peer_name,
            "peer_phone": thread.peer_phone or "",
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
    def forward_message_to_thread(self, message_id, target_thread_id, attachment_id=False):
        """Переслать файл и/или текст сообщения в другой диалог."""
        msg = self.env["pmk.chat.message"].browse(int(message_id)).exists()
        if not msg:
            raise UserError(_("Сообщение не найдено."))
        target = self.browse(int(target_thread_id)).exists()
        if not target:
            raise UserError(_("Целевой диалог не найден."))

        atts = msg.attachment_ids
        if attachment_id:
            atts = atts.filtered(lambda a: a.id == int(attachment_id))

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
