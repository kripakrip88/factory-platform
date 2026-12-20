# -*- coding: utf-8 -*-
"""Каналы мессенджеров (рабочие номера Telegram / WhatsApp) и связь со шлюзом на claude-vps."""
import json
import logging
import urllib.error
import urllib.request

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

CHANNEL_TYPES = [
    ("matrix", "Matrix (WA + MAX + TG + Чат)"),
    ("telegram", "Telegram (прямой)"),
    ("whatsapp", "WhatsApp (прямой)"),
]

HISTORY_CHATS_LIMITS = [
    ("20", "Последние 20 чатов"),
    ("50", "Последние 50 чатов"),
    ("150", "Последние 150 чатов"),
    ("all", "Все доступные чаты"),
]

HISTORY_MSGS_LIMITS = [
    ("0", "Только новые сообщения"),
    ("50", "Последние 50 сообщений в чате"),
    ("200", "Последние 200 сообщений в чате"),
    ("all", "Вся доступная история"),
]

HISTORY_SYNC_STATES = [
    ("idle", "Не запускалась"),
    ("queued", "В очереди (фон)"),
    ("running", "Загружается…"),
    ("done", "Загружено"),
    ("error", "Ошибка"),
]

CHANNEL_STATES = [
    ("disconnected", "Не подключён"),
    ("code_sent", "Ожидает код / QR"),
    ("connected", "Подключён"),
]


class PmkChatChannel(models.Model):
    _name = "pmk.chat.channel"
    _description = "Рабочий номер мессенджера (Telegram / WhatsApp)"
    _order = "channel_type, name, id"

    name = fields.Char("Название канала", required=True, help="Например: TG Антон (основной) или WA Менеджер 1")
    channel_type = fields.Selection(CHANNEL_TYPES, "Мессенджер", required=True, default="telegram")
    phone = fields.Char("Рабочий номер", required=True, help="В международном формате, например +79141234567")
    user_id = fields.Many2one(
        "res.users", "Закреплённый менеджер", required=True,
        default=lambda self: self.env.user,
        help="Менеджер видит только свои закреплённые номера; руководитель видит все.",
    )
    state = fields.Selection(CHANNEL_STATES, "Статус", default="disconnected", readonly=True)
    status_note = fields.Char("Статус подключения", readonly=True)
    last_sync_at = fields.Datetime("Последний обмен", readonly=True)
    active = fields.Boolean("Активен", default=True)

    # Поля для подключения к Matrix (chat.erppark.ru — объединяет WA + TG + внутренний чат)
    matrix_url = fields.Char("Сервер Matrix", default="https://chat.erppark.ru")
    matrix_user = fields.Char("Логин Matrix", help="Например: anton (или @anton:chat.erppark.ru)")
    matrix_password = fields.Char("Пароль Matrix", help="Используется один раз для получения токена, после входа очищается.")
    matrix_access_token = fields.Char("Matrix Access Token", readonly=True, copy=False)
    matrix_user_id = fields.Char("Matrix ID", readonly=True, copy=False)
    matrix_since = fields.Char("Matrix sync token", readonly=True, copy=False)

    # Настройки глубины загрузки истории (каждый сотрудник выбирает при подключении)
    history_chats_limit = fields.Selection(
        HISTORY_CHATS_LIMITS, "Сколько чатов загружать", default="50", required=True,
    )
    history_msgs_limit = fields.Selection(
        HISTORY_MSGS_LIMITS, "Сообщений в каждом чате", default="50", required=True,
    )
    history_sync_state = fields.Selection(
        HISTORY_SYNC_STATES, "Загрузка истории", default="idle", readonly=True, copy=False,
    )
    history_sync_note = fields.Char("Прогресс истории", readonly=True, copy=False)

    # Поля для подключения личного аккаунта Telegram (Telethon)
    api_id = fields.Char(
        "Telegram API ID",
        help="Получается один раз на https://my.telegram.org/apps — подходит для всех рабочих номеров.",
    )
    api_hash = fields.Char("Telegram API Hash")
    auth_code = fields.Char("Код из Telegram", help="Впишите код, пришедший в Telegram/SMS, и нажмите «Подтвердить вход».")
    auth_password = fields.Char("Облачный пароль 2FA", help="Только если на аккаунте включена двухфакторная защита.")

    thread_count = fields.Integer("Диалогов", compute="_compute_thread_count")

    def _compute_thread_count(self):
        Thread = self.env["pmk.chat.thread"]
        for rec in self:
            rec.thread_count = Thread.search_count([("channel_id", "=", rec.id)])

    @api.model
    def _bridge_cfg(self):
        Param = self.env["ir.config_parameter"].sudo()
        url = (Param.get_param("pmk_chats.tg_bridge_url") or "").rstrip("/")
        token = Param.get_param("pmk_chats.tg_bridge_token") or ""
        if not url:
            raise UserError(_("Не задан адрес шлюза pmk_chats.tg_bridge_url в системных параметрах."))
        return url, token

    @api.model
    def _bridge_call(self, method, path, payload=None, timeout=25):
        url, token = self._bridge_cfg()
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"X-Bridge-Token": token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                err = json.loads(raw).get("error") or raw
            except ValueError:
                err = raw
            raise UserError(_("Шлюз мессенджеров: %s") % err) from exc
        except Exception as exc:
            raise UserError(_("Нет связи со шлюзом мессенджеров: %s") % exc) from exc

    def _effective_tg_creds(self):
        self.ensure_one()
        Param = self.env["ir.config_parameter"].sudo()
        api_id = (self.api_id or Param.get_param("pmk_chats.tg_api_id") or "").strip()
        api_hash = (self.api_hash or Param.get_param("pmk_chats.tg_api_hash") or "").strip()
        return api_id, api_hash

    # ─── Подключение к Matrix (chat.erppark.ru) ──────────────────────────
    def _matrix_call(self, method, path, payload=None, raw_bytes=None, content_type=None, timeout=25):
        self.ensure_one()
        base = (self.matrix_url or "https://chat.erppark.ru").rstrip("/")
        headers = {}
        if self.matrix_access_token:
            headers["Authorization"] = f"Bearer {self.matrix_access_token}"
        if raw_bytes is not None:
            data = raw_bytes
            headers["Content-Type"] = content_type or "application/octet-stream"
        elif payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        else:
            data = None
        req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                ctype = resp.headers.get("Content-Type") or ""
                if "application/json" in ctype or path.startswith("/_matrix/client/v3/"):
                    return json.loads(body.decode("utf-8", "replace")) if body else {}
                return body
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                err = json.loads(raw).get("error") or raw
            except ValueError:
                err = raw
            raise UserError(_("Matrix: %s") % err) from exc
        except Exception as exc:
            raise UserError(_("Нет связи с сервером Matrix: %s") % exc) from exc

    def action_matrix_login(self):
        """Войти в Matrix и сохранить постоянный access_token (пароль сразу стирается)."""
        self.ensure_one()
        if not self.matrix_user or not self.matrix_password:
            raise UserError(_("Укажите логин и пароль Matrix."))
        res = self._matrix_call("POST", "/_matrix/client/v3/login", {
            "type": "m.login.password",
            "identifier": {"type": "m.id.user", "user": self.matrix_user.strip()},
            "password": self.matrix_password,
            "initial_device_display_name": "PMK Park ERP",
        })
        tok = res.get("access_token")
        uid = res.get("user_id")
        if not tok:
            raise UserError(_("Matrix не вернул access_token."))
        self.write({
            "matrix_access_token": tok,
            "matrix_user_id": uid,
            "matrix_password": False,
            "matrix_since": False,
            "state": "connected",
            "status_note": f"Подключён к Matrix: {uid}",
            "last_sync_at": fields.Datetime.now(),
        })
        self.sudo()._sync_matrix_channel()
        if self.history_msgs_limit != "0":
            self.action_request_history_sync()
        return True

    def action_request_history_sync(self):
        """Поставить фоновую загрузку истории диалогов в очередь (без блокировки интерфейса)."""
        self.ensure_one()
        if self.channel_type != "matrix" or not self.matrix_access_token:
            raise UserError(_("Сначала подключите канал к Matrix."))
        if self.history_msgs_limit == "0":
            raise UserError(_("Выберите глубину загрузки сообщений (например, «Последние 50» или «Вся доступная история»)."))
        self.write({
            "history_sync_state": "queued",
            "history_sync_note": "Задача поставлена в фоновую очередь…",
        })
        cron = self.env.ref("pmk_chats.ir_cron_pmk_chats_history", raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Фоновая загрузка истории"),
                "message": _("Запущена в фоне — можно спокойно работать дальше, диалоги появятся автоматически."),
                "type": "info",
                "sticky": False,
            },
        }

    def action_matrix_sync_now(self):
        self.ensure_one()
        cnt = self.sudo()._sync_matrix_channel()
        self.write({"status_note": f"Синхронизировано: +{cnt} сообщ. ({fields.Datetime.now().strftime('%H:%M:%S')})"})
        return True

    def _sync_matrix_channel(self):
        """Забрать новые сообщения и файлы из всех комнат Matrix (WA / TG / внутренние)."""
        import base64
        import re
        import urllib.parse
        from datetime import datetime, timezone

        self.ensure_one()
        if self.channel_type != "matrix" or not self.matrix_access_token:
            return 0

        filt = json.dumps({"room": {"timeline": {"limit": 30}, "ephemeral": {"types": []}}})
        qs = {"timeout": "0", "filter": filt}
        if self.matrix_since:
            qs["since"] = self.matrix_since
        data = self._matrix_call("GET", "/_matrix/client/v3/sync?" + urllib.parse.urlencode(qs), timeout=30)
        next_batch = data.get("next_batch")
        joined = (data.get("rooms") or {}).get("join") or {}

        Thread = self.env["pmk.chat.thread"].sudo()
        Msg = self.env["pmk.chat.message"].sudo()
        Attachment = self.env["ir.attachment"].sudo()
        my_mxid = self.matrix_user_id or ""
        wa_dir_cache = None
        created = 0

        for room_id, rdata in joined.items():
            state_events = (rdata.get("state") or {}).get("events") or []
            timeline_events = (rdata.get("timeline") or {}).get("events") or []
            all_ev = state_events + timeline_events

            # Пропускаем пространства (m.space)
            is_space = any(
                e.get("type") == "m.room.create" and (e.get("content") or {}).get("type") == "m.space"
                for e in all_ev
            )
            if is_space:
                continue

            # Собираем участников, название и аватар комнаты (из WhatsApp/Telegram через Matrix)
            room_name = ""
            room_avatar = ""
            members = {}
            member_avatars = {}
            for e in all_ev:
                if e.get("type") == "m.room.name":
                    room_name = (e.get("content") or {}).get("name") or room_name
                elif e.get("type") == "m.room.avatar":
                    room_avatar = (e.get("content") or {}).get("url") or room_avatar
                elif e.get("type") == "m.room.member":
                    uid = e.get("state_key") or ""
                    if uid and uid != my_mxid:
                        c = e.get("content") or {}
                        members[uid] = c.get("displayname") or uid
                        if c.get("avatar_url"):
                            member_avatars[uid] = c["avatar_url"]

            # Пропускаем служебные комнаты с ботами-мостами и WhatsApp Status Broadcast
            if room_name == "WhatsApp Status Broadcast":
                continue
            mail_room = (
                self.env["pmk.mail.matrix.room"].sudo().search([("matrix_room_id", "=", room_id)], limit=1)
                if "pmk.mail.matrix.room" in self.env else False
            )
            if mail_room and mail_room.is_quiet:
                # Тихую комнату рассылок/спама не выводим в единое окно чатов
                continue
            if not mail_room and members and all(u.startswith(("@whatsappbot:", "@telegrambot:", "@maxbot:", "@mailbot:")) for u in members):
                continue

            # Определяем собственный номер канала (последние 10 цифр) для распознавания ответов с телефона
            my_digits = re.sub(r"\D+", "", self.phone or "")
            my_tail = my_digits[-10:] if len(my_digits) >= 10 else my_digits
            my_user_name = (self.user_id.name or "").strip().lower()

            # Определяем подтип источника (Почта / WA / TG / MAX / внутренний чат), телефон и аватар клиента
            src_kind = "mail" if mail_room else "matrix"
            peer_phone = ""
            peer_name = room_name
            peer_avatar = room_avatar
            if mail_room:
                # Для почтовых комнат добираем реальное имя и аватарку из Synapse (если не пришли в delta-state)
                r_enc = urllib.parse.quote(room_id, safe="")
                if not peer_name or peer_name.startswith("!"):
                    try:
                        st_n = self._matrix_call("GET", f"/_matrix/client/v3/rooms/{r_enc}/state/m.room.name", timeout=8)
                        if isinstance(st_n, dict) and st_n.get("name"):
                            peer_name = st_n["name"].replace(" · Почта", "").strip()
                    except Exception:
                        pass
                if not peer_name or peer_name.startswith("!") or "pmk.mail.matrix.room" in peer_name:
                    peer_name = (mail_room.partner_id.name if mail_room.partner_id else "") or mail_room.sender_email
                if not peer_avatar:
                    try:
                        st_a = self._matrix_call("GET", f"/_matrix/client/v3/rooms/{r_enc}/state/m.room.avatar", timeout=8)
                        if isinstance(st_a, dict) and st_a.get("url"):
                            peer_avatar = st_a["url"]
                    except Exception:
                        pass
            for uid, dname in members.items():
                if uid.startswith(("@whatsappbot:", "@telegrambot:", "@maxbot:")):
                    continue
                if my_user_name and dname.strip().lower() == my_user_name:
                    continue
                if uid.startswith("@whatsapp_"):
                    src_kind = "whatsapp"
                    m_ph = re.search(r"whatsapp_(\d{10,15})", uid)
                    if m_ph:
                        ph = m_ph.group(1)
                        if my_tail and ph.endswith(my_tail):
                            continue
                        if not peer_phone:
                            peer_phone = "+" + ph
                    if not peer_name:
                        peer_name = re.sub(r"\s*\(WA\)\s*$", "", dname).strip()
                    if not peer_avatar and member_avatars.get(uid):
                        peer_avatar = member_avatars[uid]
                elif uid.startswith("@telegram_"):
                    src_kind = "telegram"
                    if not peer_name:
                        peer_name = re.sub(r"\s*\(TG\)\s*$", "", dname).strip()
                    if not peer_avatar and member_avatars.get(uid):
                        peer_avatar = member_avatars[uid]
                elif uid.startswith("@max_"):
                    src_kind = "max"
                    if not peer_name:
                        peer_name = re.sub(r"\s*\(MAX\)\s*$", "", dname).strip()
                    if not peer_avatar and member_avatars.get(uid):
                        peer_avatar = member_avatars[uid]
                else:
                    if not peer_name:
                        peer_name = dname
                    if not peer_avatar and member_avatars.get(uid):
                        peer_avatar = member_avatars[uid]

            # Для WhatsApp LID-контактов (без телефона/аватара в state) добираем живую аватарку и телефон из Synapse
            if src_kind == "whatsapp" and peer_name and (not peer_avatar or not peer_phone):
                try:
                    if wa_dir_cache is None:
                        wa_map = {}
                        token_from = "0"
                        for _ in range(10):
                            qs_u = urllib.parse.urlencode({"name": "whatsapp_", "limit": "500", "from": token_from})
                            udata = self._matrix_call("GET", f"/_synapse/admin/v2/users?{qs_u}", timeout=15)
                            for u in (udata.get("users") or []):
                                uname = u.get("name") or ""
                                m_ph = re.search(r"whatsapp_(\d{10,15})", uname)
                                dname = (u.get("displayname") or "").strip().lower()
                                if m_ph and dname:
                                    ph = m_ph.group(1)
                                    if my_tail and ph.endswith(my_tail):
                                        continue
                                    prev = wa_map.get(dname)
                                    if not prev or (u.get("avatar_url") and not prev[1]):
                                        wa_map[dname] = ("+" + ph, u.get("avatar_url") or "")
                            nt = udata.get("next_token")
                            if not nt:
                                break
                            token_from = str(nt)
                        wa_dir_cache = wa_map
                    found = wa_dir_cache.get(peer_name.strip().lower())
                    if found:
                        if not peer_phone and found[0]:
                            peer_phone = found[0]
                        if not peer_avatar and found[1]:
                            peer_avatar = found[1]
                except Exception as exc:
                    _logger.warning("Matrix WA contact lookup skipped: %s", exc)

            msg_events = [e for e in timeline_events if e.get("type") == "m.room.message"]
            if not msg_events:
                continue
            # Пропускаем служебные комнаты управления ботов (@maxbot / @whatsappbot / @telegrambot)
            if not mail_room and any((e.get("sender") or "").startswith(("@maxbot:", "@whatsappbot:", "@telegrambot:")) for e in msg_events):
                continue

            thread = Thread.search([("channel_id", "=", self.id), ("external_peer_id", "=", room_id)], limit=1)
            if not thread:
                partner = (
                    mail_room.partner_id if (mail_room and mail_room.partner_id)
                    else (Thread._find_partner_by_phone(peer_phone) if peer_phone else self.env["res.partner"])
                )
                thread = Thread.create({
                    "channel_id": self.id,
                    "source_type": src_kind,
                    "external_peer_id": room_id,
                    "peer_name": peer_name or peer_phone or room_id,
                    "peer_phone": peer_phone,
                    "partner_id": partner.id if partner else False,
                })
            else:
                upd = {}
                if peer_name and (thread.peer_name == room_id or (thread.peer_name or "").startswith("!")):
                    upd["peer_name"] = peer_name
                if mail_room and mail_room.partner_id and not thread.partner_id:
                    upd["partner_id"] = mail_room.partner_id.id
                if peer_phone and not thread.peer_phone:
                    upd["peer_phone"] = peer_phone
                    if not thread.partner_id:
                        p = Thread._find_partner_by_phone(peer_phone)
                        if p:
                            upd["partner_id"] = p.id
                if src_kind != "matrix" and thread.source_type != src_kind:
                    upd["source_type"] = src_kind
                if upd:
                    thread.write(upd)

            # Подгружаем аватар контакта/комнаты, если появился новый mxc://
            if peer_avatar and peer_avatar.startswith("mxc://") and thread.avatar_mxc != peer_avatar:
                parts = peer_avatar[6:].split("/", 1)
                if len(parts) == 2:
                    try:
                        raw_av = self._matrix_call(
                            "GET", f"/_matrix/client/v1/media/download/{parts[0]}/{parts[1]}", timeout=15,
                        )
                        if isinstance(raw_av, (bytes, bytearray)) and raw_av:
                            thread.write({
                                "avatar_128": base64.b64encode(raw_av).decode("ascii"),
                                "avatar_mxc": peer_avatar,
                            })
                    except Exception as exc:
                        _logger.warning("Matrix avatar download failed %s: %s", peer_avatar, exc)

            created += self._ingest_matrix_events(
                thread, msg_events, members, my_mxid, my_tail, my_user_name,
                bump_unread=bool(self.matrix_since),
            )

        upd_ch = {"last_sync_at": fields.Datetime.now()}
        if next_batch:
            upd_ch["matrix_since"] = next_batch
        self.write(upd_ch)
        return created

    def _ingest_matrix_events(self, thread, msg_events, members, my_mxid, my_tail, my_user_name, bump_unread=False):
        """Сохранить список событий m.room.message в thread (переиспользуется в sync и загрузке истории)."""
        import base64
        import re
        from datetime import datetime, timezone

        Msg = self.env["pmk.chat.message"].sudo()
        Attachment = self.env["ir.attachment"].sudo()
        created = 0

        for e in msg_events:
            ev_id = e.get("event_id") or ""
            if ev_id and Msg.search_count([("channel_id", "=", self.id), ("external_id", "=", ev_id)], limit=1):
                continue
            content = e.get("content") or {}
            msgtype = content.get("msgtype") or "m.text"
            body = (content.get("body") or "").strip()
            sender = e.get("sender") or ""
            sender_name = (members.get(sender) or "").strip()
            sender_digits = re.sub(r"\D+", "", sender.split(":", 1)[0])
            is_me = (
                sender == my_mxid
                or (my_tail and sender_digits.endswith(my_tail))
                or (my_user_name and sender_name.lower() == my_user_name)
            )
            direction = "out" if is_me else "in"
            ts_ms = e.get("origin_server_ts") or 0
            sent_dt = (
                datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).replace(tzinfo=None)
                if ts_ms else fields.Datetime.now()
            )

            att_ids = []
            mxc = content.get("url") or ""
            if msgtype in ("m.image", "m.file", "m.video", "m.audio") and mxc.startswith("mxc://"):
                parts = mxc[6:].split("/", 1)
                if len(parts) == 2:
                    srv, mid = parts
                    try:
                        raw = self._matrix_call(
                            "GET", f"/_matrix/client/v1/media/download/{srv}/{mid}", timeout=20,
                        )
                        if isinstance(raw, (bytes, bytearray)) and raw:
                            info = content.get("info") or {}
                            fname = content.get("filename") or body or f"file_{mid[:8]}"
                            att = Attachment.create({
                                "name": fname[:180],
                                "type": "binary",
                                "datas": base64.b64encode(raw).decode("ascii"),
                                "mimetype": info.get("mimetype") or "application/octet-stream",
                                "res_model": "pmk.chat.thread",
                                "res_id": thread.id,
                            })
                            att_ids.append(att.id)
                            if fname == body:
                                body = ""
                    except Exception as exc:
                        _logger.warning("Matrix media download failed %s: %s", mxc, exc)

            if not body and not att_ids:
                continue

            Msg.create({
                "thread_id": thread.id,
                "channel_id": self.id,
                "direction": direction,
                "body": body,
                "author_name": self.user_id.name if direction == "out" else (members.get(sender) or thread.peer_name),
                "sent_at": sent_dt,
                "external_id": ev_id,
                "attachment_ids": [(6, 0, att_ids)] if att_ids else False,
            })
            preview = body or (f"📎 {len(att_ids)} файл(а)" if att_ids else "")
            t_upd = {}
            if not thread.last_message_at or sent_dt >= thread.last_message_at:
                t_upd["last_message_at"] = sent_dt
                t_upd["last_message_preview"] = preview[:120]
            if direction == "in" and bump_unread:
                t_upd["unread_count"] = (thread.unread_count or 0) + 1
            if t_upd:
                thread.write(t_upd)
            created += 1

        return created

    def _run_matrix_history_import(self):
        """Фоновая выгрузка истории чатов из Matrix с пагинацией назад по выбранным лимитам."""
        import base64
        import re
        import urllib.parse

        self.ensure_one()
        if self.channel_type != "matrix" or not self.matrix_access_token:
            return 0

        self.write({
            "history_sync_state": "running",
            "history_sync_note": "Подключаюсь к Matrix и получаю список чатов…",
        })
        self.env.cr.commit()

        try:
            chat_limit = 9999 if self.history_chats_limit == "all" else int(self.history_chats_limit or 50)
            msg_limit = 2000 if self.history_msgs_limit == "all" else int(self.history_msgs_limit or 50)

            filt = json.dumps({"room": {"timeline": {"limit": 10}, "ephemeral": {"types": []}}})
            data = self._matrix_call(
                "GET",
                "/_matrix/client/v3/sync?" + urllib.parse.urlencode({"timeout": "0", "filter": filt}),
                timeout=35,
            )
            joined = (data.get("rooms") or {}).get("join") or {}

            Thread = self.env["pmk.chat.thread"].sudo()
            my_mxid = self.matrix_user_id or ""
            my_digits = re.sub(r"\D+", "", self.phone or "")
            my_tail = my_digits[-10:] if len(my_digits) >= 10 else my_digits
            my_user_name = (self.user_id.name or "").strip().lower()

            # Собираем подходящие комнаты и сортируем по свежести последнего события
            candidates = []
            for room_id, rdata in joined.items():
                state_ev = (rdata.get("state") or {}).get("events") or []
                tl = rdata.get("timeline") or {}
                tl_ev = tl.get("events") or []
                all_ev = state_ev + tl_ev
                if any(e.get("type") == "m.room.create" and (e.get("content") or {}).get("type") == "m.space" for e in all_ev):
                    continue
                room_name = ""
                room_avatar = ""
                members = {}
                member_avatars = {}
                for e in all_ev:
                    et = e.get("type")
                    if et == "m.room.name":
                        room_name = (e.get("content") or {}).get("name") or room_name
                    elif et == "m.room.avatar":
                        room_avatar = (e.get("content") or {}).get("url") or room_avatar
                    elif et == "m.room.member":
                        uid = e.get("state_key") or ""
                        if uid and uid != my_mxid:
                            c = e.get("content") or {}
                            members[uid] = c.get("displayname") or uid
                            if c.get("avatar_url"):
                                member_avatars[uid] = c["avatar_url"]
                if room_name == "WhatsApp Status Broadcast":
                    continue
                if any(u.startswith("@mailbot:") for u in members):
                    continue
                if members and all(u.startswith(("@whatsappbot:", "@telegrambot:", "@maxbot:", "@mailbot:")) for u in members):
                    continue
                last_ts = max((e.get("origin_server_ts") or 0 for e in tl_ev), default=0)
                candidates.append((last_ts, room_id, room_name, room_avatar, members, member_avatars, tl_ev, tl.get("prev_batch") or ""))

            candidates.sort(key=lambda x: x[0], reverse=True)
            selected = candidates[:chat_limit]
            total_rooms = len(selected)
            total_created = 0

            for idx, (_ts, room_id, room_name, room_avatar, members, member_avatars, tl_ev, prev_batch) in enumerate(selected, 1):
                src_kind = "matrix"
                peer_phone = ""
                peer_name = room_name
                peer_avatar = room_avatar
                for uid, dname in members.items():
                    if uid.startswith(("@whatsappbot:", "@telegrambot:", "@maxbot:", "@mailbot:")):
                        continue
                    if my_user_name and dname.strip().lower() == my_user_name:
                        continue
                    if uid.startswith("@whatsapp_"):
                        src_kind = "whatsapp"
                        m_ph = re.search(r"whatsapp_(\d{10,15})", uid)
                        if m_ph:
                            ph = m_ph.group(1)
                            if my_tail and ph.endswith(my_tail):
                                continue
                            if not peer_phone:
                                peer_phone = "+" + ph
                        if not peer_name:
                            peer_name = re.sub(r"\s*\(WA\)\s*$", "", dname).strip()
                        if not peer_avatar and member_avatars.get(uid):
                            peer_avatar = member_avatars[uid]
                    elif uid.startswith("@telegram_"):
                        src_kind = "telegram"
                        if not peer_name:
                            peer_name = re.sub(r"\s*\(TG\)\s*$", "", dname).strip()
                        if not peer_avatar and member_avatars.get(uid):
                            peer_avatar = member_avatars[uid]
                    elif uid.startswith("@max_"):
                        src_kind = "max"
                        if not peer_name:
                            peer_name = re.sub(r"\s*\(MAX\)\s*$", "", dname).strip()
                        if not peer_avatar and member_avatars.get(uid):
                            peer_avatar = member_avatars[uid]
                    else:
                        if not peer_name:
                            peer_name = dname
                        if not peer_avatar and member_avatars.get(uid):
                            peer_avatar = member_avatars[uid]

                # Собираем сообщения: свежие из timeline + пагинация назад через /messages?dir=b
                collected = [e for e in tl_ev if e.get("type") == "m.room.message"]
                cursor = prev_batch
                room_enc = urllib.parse.quote(room_id, safe="")
                while cursor and len(collected) < msg_limit:
                    batch_lim = min(50, msg_limit - len(collected))
                    qs = urllib.parse.urlencode({"dir": "b", "from": cursor, "limit": str(batch_lim)})
                    try:
                        mdata = self._matrix_call("GET", f"/_matrix/client/v3/rooms/{room_enc}/messages?{qs}", timeout=25)
                    except Exception as exc:
                        _logger.warning("History pagination failed for %s: %s", room_id, exc)
                        break
                    chunk = [e for e in (mdata.get("chunk") or []) if e.get("type") == "m.room.message"]
                    if not chunk:
                        break
                    collected.extend(chunk)
                    new_end = mdata.get("end") or ""
                    if not new_end or new_end == cursor:
                        break
                    cursor = new_end

                if not collected:
                    continue

                # Сортируем по времени от старых к новым
                collected.sort(key=lambda e: e.get("origin_server_ts") or 0)

                thread = Thread.search([("channel_id", "=", self.id), ("external_peer_id", "=", room_id)], limit=1)
                if not thread:
                    partner = Thread._find_partner_by_phone(peer_phone) if peer_phone else self.env["res.partner"]
                    thread = Thread.create({
                        "channel_id": self.id,
                        "source_type": src_kind,
                        "external_peer_id": room_id,
                        "peer_name": peer_name or peer_phone or room_id,
                        "peer_phone": peer_phone,
                        "partner_id": partner.id if partner else False,
                    })

                if peer_avatar and peer_avatar.startswith("mxc://") and thread.avatar_mxc != peer_avatar:
                    parts = peer_avatar[6:].split("/", 1)
                    if len(parts) == 2:
                        try:
                            raw_av = self._matrix_call("GET", f"/_matrix/client/v1/media/download/{parts[0]}/{parts[1]}", timeout=15)
                            if isinstance(raw_av, (bytes, bytearray)) and raw_av:
                                thread.write({
                                    "avatar_128": base64.b64encode(raw_av).decode("ascii"),
                                    "avatar_mxc": peer_avatar,
                                })
                        except Exception:
                            pass

                total_created += self._ingest_matrix_events(
                    thread, collected, members, my_mxid, my_tail, my_user_name, bump_unread=False,
                )
                self.write({
                    "history_sync_note": f"Загружено {idx}/{total_rooms} чатов (+{total_created} сообщ.)",
                })
                self.env.cr.commit()

            self.write({
                "history_sync_state": "done",
                "history_sync_note": f"Готово: проверено {total_rooms} чатов, добавлено {total_created} сообщ. ({fields.Datetime.now().strftime('%H:%M')})",
                "last_sync_at": fields.Datetime.now(),
            })
            self.env.cr.commit()
            return total_created
        except Exception as exc:
            self.env.cr.rollback()
            self.write({
                "history_sync_state": "error",
                "history_sync_note": f"Ошибка загрузки: {str(exc)[:180]}",
            })
            self.env.cr.commit()
            _logger.exception("History import failed for channel %s", self.id)
            return 0

    @api.model
    def _cron_run_history_import(self):
        """Фоновый воркер: запускает выгрузку истории для каналов в статусе queued."""
        channels = self.sudo().search([
            ("channel_type", "=", "matrix"),
            ("state", "=", "connected"),
            ("history_sync_state", "=", "queued"),
        ])
        for ch in channels:
            ch._run_matrix_history_import()

    def action_request_code(self):
        """Запросить код авторизации в Telegram для рабочего номера."""
        self.ensure_one()
        if self.channel_type != "telegram":
            raise UserError(_("Подключение WhatsApp (QR-код) будет добавлено на Этапе 3."))
        api_id, api_hash = self._effective_tg_creds()
        if not api_id or not api_hash:
            raise UserError(_(
                "Укажите Telegram API ID и API Hash (получаются один раз на https://my.telegram.org/apps)."
            ))
        # Сохраним общие API ID/Hash, чтобы не вводить их повторно на 2-м и 3-м номере
        Param = self.env["ir.config_parameter"].sudo()
        if not Param.get_param("pmk_chats.tg_api_id"):
            Param.set_param("pmk_chats.tg_api_id", api_id)
            Param.set_param("pmk_chats.tg_api_hash", api_hash)

        res = self._bridge_call("POST", f"/sessions/{self.id}/start", {
            "phone": self.phone,
            "api_id": int(api_id),
            "api_hash": api_hash,
        })
        if res.get("status") == "connected":
            me = res.get("me") or {}
            self.write({
                "state": "connected",
                "status_note": f"Подключён: {me.get('name') or me.get('username') or self.phone}",
                "last_sync_at": fields.Datetime.now(),
            })
        else:
            self.write({
                "state": "code_sent",
                "auth_code": False,
                "status_note": "Код отправлен в Telegram — впишите его ниже и нажмите «Подтвердить вход».",
            })
        return True

    def action_verify_code(self):
        """Завершить вход по коду из Telegram."""
        self.ensure_one()
        if not (self.auth_code or "").strip():
            raise UserError(_("Введите код, который пришёл в Telegram."))
        res = self._bridge_call("POST", f"/sessions/{self.id}/verify", {
            "code": self.auth_code.strip(),
            "password": (self.auth_password or "").strip(),
        })
        me = res.get("me") or {}
        self.write({
            "state": "connected",
            "auth_code": False,
            "auth_password": False,
            "status_note": f"Подключён: {me.get('name') or me.get('username') or self.phone}",
            "last_sync_at": fields.Datetime.now(),
        })
        return True

    def action_check_status(self):
        self.ensure_one()
        if self.channel_type != "telegram":
            return True
        res = self._bridge_call("GET", f"/sessions/{self.id}/status")
        st = res.get("status") or "disconnected"
        me = res.get("me") or {}
        note = (
            f"Подключён: {me.get('name') or me.get('username') or self.phone}"
            if st == "connected"
            else ("Ожидает ввод кода" if st == "code_sent" else "Не подключён")
        )
        self.write({"state": st, "status_note": note, "last_sync_at": fields.Datetime.now()})
        return True

    def action_disconnect(self):
        self.ensure_one()
        if self.channel_type == "telegram":
            try:
                self._bridge_call("POST", f"/sessions/{self.id}/disconnect", {})
            except Exception:
                pass
        self.write({"state": "disconnected", "status_note": "Отключён вручную"})
        return True

    @api.model
    def _cron_poll_bridge(self):
        """Забрать новые входящие/исходящие события из Matrix и (если включён) Telegram-шлюза."""
        created = 0
        # 1. Matrix-каналы (chat.erppark.ru: WhatsApp + Telegram + внутренние чаты)
        for ch in self.sudo().search([("channel_type", "=", "matrix"), ("state", "=", "connected")]):
            try:
                created += ch._sync_matrix_channel()
            except Exception as exc:
                _logger.warning("pmk_chats matrix sync error ch=%s: %s", ch.id, exc)

        # 2. Прямой шлюз Telegram (если настроен)
        Param = self.env["ir.config_parameter"].sudo()
        url = (Param.get_param("pmk_chats.tg_bridge_url") or "").rstrip("/")
        if not url:
            return created
        since_id = int(Param.get_param("pmk_chats.tg_last_event_id") or "0")
        try:
            data = self._bridge_call("GET", f"/events?since_id={since_id}&limit=100", timeout=15)
        except Exception as exc:
            _logger.warning("pmk_chats poll error: %s", exc)
            return created

        events = data.get("events") or []
        if not events:
            return created

        Thread = self.env["pmk.chat.thread"].sudo()
        max_id = since_id
        for ev in events:
            eid = int(ev.get("event_id") or 0)
            if eid > max_id:
                max_id = eid
            try:
                if Thread._ingest_bridge_event(ev):
                    created += 1
            except Exception as exc:
                _logger.exception("pmk_chats ingest error eid=%s: %s", eid, exc)

        if max_id > since_id:
            Param.set_param("pmk_chats.tg_last_event_id", str(max_id))
        return created
