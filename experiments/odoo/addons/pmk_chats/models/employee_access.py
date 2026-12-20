# -*- coding: utf-8 -*-
"""Управление ролями доступа и автоматическая выдача доступа в Odoo + Element X.

Архитектура:
  - pmk.matrix.room — справочник комнат/пространств Element X (chat.erppark.ru),
    загружается одной кнопкой через Synapse Admin API.
  - pmk.access.role — редактируемый справочник ролей (Менеджер продаж, Снабженец,
    Инженер / ПТО, Производство, Руководитель и любые свои роли). Поддерживает
    совмещение нескольких ролей у одного сотрудника (Many2many): итоговые права =
    объединение прав всех выбранных ролей (по максимальному уровню в каждом модуле).
  - hr.employee — привязка ролей, Matrix ID, кнопки «Выдать / обновить доступ»
    и «Заблокировать доступ» (архивация Odoo + деактивация в Synapse).
  - pmk.employee.access.wizard — мастер с авто-транслитом логина, генерацией
    общего пароля (Odoo + Element X), совмещением ролей, выбором комнат Element X
    и готовой памяткой для сотрудника с копированием в буфер обмена.
"""
import json
import logging
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

_SALES_ORDER = {"none": 0, "own": 1, "all": 2, "manager": 3}
_STD_ORDER = {"none": 0, "user": 1, "manager": 2}

# Управляемые группы, которые пересчитываются из ролей (остальные системные не затираем)
_MANAGED_GROUP_XMLIDS = (
    "sales_team.group_sale_salesman",
    "sales_team.group_sale_salesman_all_leads",
    "sales_team.group_sale_manager",
    "purchase.group_purchase_user",
    "purchase.group_purchase_manager",
    "project.group_project_user",
    "project.group_project_manager",
    "stock.group_stock_user",
    "stock.group_stock_manager",
    "pmk_theme.group_pmk_money",
    "pmk_theme.group_pmk_production",
    "pmk_theme.group_pmk_stock",
    "pmk_orders.group_invoice_approver",
    "pmk_chats.group_chats_manager",
)


def _translit_login(name):
    """«Иванов Иван Петрович» → «ivanov» (только a-z, 0-9, ., _)."""
    txt = (name or "").strip().lower()
    if not txt:
        return ""
    first_word = re.split(r"[\s,]+", txt)[0]
    out = "".join(_TRANSLIT.get(ch, ch) for ch in first_word)
    out = re.sub(r"[^a-z0-9._-]", "", out).strip("._-")
    return out[:32]


def _gen_password():
    """Читаемый надёжный пароль без похожих символов (O/0, I/l/1)."""
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    digits = "23456789"
    p1 = "".join(secrets.choice(letters) for _ in range(3))
    p2 = "".join(secrets.choice(digits) for _ in range(4))
    p3 = "".join(secrets.choice(letters) for _ in range(3))
    return f"{p1}-{p2}-{p3}"


def _synapse_admin_channel(env):
    ch = env["pmk.chat.channel"].sudo().search(
        [("channel_type", "=", "matrix"), ("matrix_access_token", "!=", False)],
        order="id asc",
        limit=1,
    )
    if not ch:
        raise UserError(_("Не найден подключённый канал Matrix с токеном администратора (pmk.chat.channel)."))
    base = (ch.matrix_url or "https://chat.erppark.ru").rstrip("/")
    server_name = urllib.parse.urlparse(base).hostname or "chat.erppark.ru"
    if ch.matrix_user_id and ":" in ch.matrix_user_id:
        server_name = ch.matrix_user_id.split(":", 1)[1]
    return base, server_name, ch.matrix_access_token


def _synapse_call(base, token, method, path, payload=None, timeout=15):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(body)
            msg = err_json.get("error") or body
        except Exception:
            msg = body
        raise UserError(_("Ошибка Element X (Synapse HTTP %s): %s") % (exc.code, msg[:300]))
    except Exception as exc:
        raise UserError(_("Не удалось связаться с сервером Element X (%s): %s") % (base, exc))


def _is_neutralized(env):
    val = env["ir.config_parameter"].sudo().get_param("database.is_neutralized", "")
    return str(val).lower() in ("1", "true", "yes")


class PmkMatrixRoom(models.Model):
    _name = "pmk.matrix.room"
    _description = "Комната Element X (Matrix)"
    _order = "is_space desc, name asc"

    name = fields.Char("Название", required=True)
    room_id = fields.Char("Room ID", required=True, index=True)
    canonical_alias = fields.Char("Адрес")
    member_count = fields.Integer("Участников")
    is_space = fields.Boolean("Пространство (Space)")
    active = fields.Boolean("Активна", default=True)

    _sql_constraints = [
        ("room_id_uniq", "unique(room_id)", "Комната с таким Room ID уже загружена."),
    ]

    @api.model
    def sync_from_synapse(self):
        base, _srv, tok = _synapse_admin_channel(self.env)
        _st, data = _synapse_call(base, tok, "GET", "/_synapse/admin/v1/rooms?limit=200")
        rooms = data.get("rooms") or []
        existing = {r.room_id: r for r in self.sudo().with_context(active_test=False).search([])}
        created = 0
        updated = 0
        for item in rooms:
            rid = item.get("room_id")
            if not rid:
                continue
            rname = (item.get("name") or item.get("canonical_alias") or "").strip()
            # Пропускаем безымянные личные переписки 1-на-1 без названия
            if not rname:
                continue
            vals = {
                "name": rname[:200],
                "room_id": rid,
                "canonical_alias": item.get("canonical_alias") or False,
                "member_count": int(item.get("joined_members") or 0),
                "is_space": (item.get("room_type") == "m.space"),
                "active": True,
            }
            if rid in existing:
                existing[rid].write(vals)
                updated += 1
            else:
                self.sudo().create(vals)
                created += 1
        return {"created": created, "updated": updated, "total": created + updated}

    def action_sync_from_synapse(self):
        res = self.sync_from_synapse()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Комнаты Element X",
                "message": f"Загружено комнат: {res['total']} (новых: {res['created']}, обновлено: {res['updated']}).",
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }


class PmkAccessRole(models.Model):
    _name = "pmk.access.role"
    _description = "Роль доступа сотрудника (Odoo + Element X)"
    _order = "sequence, id"

    name = fields.Char("Название роли", required=True)
    code = fields.Char("Код", index=True)
    sequence = fields.Integer("Порядок", default=10)
    active = fields.Boolean("Активна", default=True)
    description = fields.Text("Описание")

    # ── Быстрые настройки прав в Odoo ──
    perm_sales = fields.Selection(
        [
            ("none", "Нет доступа"),
            ("own", "Только свои документы"),
            ("all", "Все документы продаж"),
            ("manager", "Руководитель продаж"),
        ],
        string="Продажи и CRM",
        default="none",
        required=True,
    )
    perm_purchase = fields.Selection(
        [
            ("none", "Нет доступа"),
            ("user", "Пользователь закупок"),
            ("manager", "Руководитель закупок"),
        ],
        string="Закупки",
        default="none",
        required=True,
    )
    perm_projects = fields.Selection(
        [
            ("none", "Нет доступа"),
            ("user", "Пользователь"),
            ("manager", "Руководитель проектов"),
        ],
        string="Проекты / Заказы в работе",
        default="none",
        required=True,
    )
    perm_stock = fields.Selection(
        [
            ("none", "Нет доступа"),
            ("user", "Пользователь склада"),
            ("manager", "Администратор склада"),
        ],
        string="Склад",
        default="none",
        required=True,
    )
    perm_money = fields.Boolean("Видит деньги, себестоимость и маржу")
    perm_production = fields.Boolean("Раздел «Производство»")
    perm_stock_menu = fields.Boolean("Раздел «Склад» в меню")
    perm_approve_invoices = fields.Boolean("Согласование счетов покупателям")
    perm_chats_manager = fields.Boolean("Все рабочие чаты (руководитель)")
    perm_admin = fields.Boolean("Администратор системы (настройки)")

    extra_group_ids = fields.Many2many(
        "res.groups",
        "pmk_access_role_group_rel",
        "role_id",
        "group_id",
        string="Дополнительные группы прав Odoo",
    )
    matrix_room_ids = fields.Many2many(
        "pmk.matrix.room",
        "pmk_access_role_room_rel",
        "role_id",
        "room_id",
        string="Комнаты Element X по умолчанию",
    )
    employee_count = fields.Integer("Сотрудников", compute="_compute_employee_count")

    def _compute_employee_count(self):
        Emp = self.env["hr.employee"].sudo()
        for role in self:
            role.employee_count = Emp.search_count([("pmk_role_ids", "in", role.id)])

    @api.model
    def _ref_group_id(self, xmlid):
        rec = self.env.ref(xmlid, raise_if_not_found=False)
        return rec.id if rec else False

    @api.model
    def compute_effective_groups(self, roles):
        """Объединяет права всех переданных ролей (совмещение ролей)."""
        sales_lvl = max((_SALES_ORDER.get(r.perm_sales, 0) for r in roles), default=0)
        purch_lvl = max((_STD_ORDER.get(r.perm_purchase, 0) for r in roles), default=0)
        proj_lvl = max((_STD_ORDER.get(r.perm_projects, 0) for r in roles), default=0)
        stock_lvl = max((_STD_ORDER.get(r.perm_stock, 0) for r in roles), default=0)

        xmlids = ["base.group_user"]
        if sales_lvl == 1:
            xmlids.append("sales_team.group_sale_salesman")
        elif sales_lvl == 2:
            xmlids.append("sales_team.group_sale_salesman_all_leads")
        elif sales_lvl >= 3:
            xmlids.append("sales_team.group_sale_manager")

        if purch_lvl == 1:
            xmlids.append("purchase.group_purchase_user")
        elif purch_lvl >= 2:
            xmlids.append("purchase.group_purchase_manager")

        if proj_lvl == 1:
            xmlids.append("project.group_project_user")
        elif proj_lvl >= 2:
            xmlids.append("project.group_project_manager")

        if stock_lvl == 1:
            xmlids.append("stock.group_stock_user")
        elif stock_lvl >= 2:
            xmlids.append("stock.group_stock_manager")

        if any(r.perm_money for r in roles):
            xmlids.append("pmk_theme.group_pmk_money")
        if any(r.perm_production for r in roles):
            xmlids.append("pmk_theme.group_pmk_production")
        if any(r.perm_stock_menu for r in roles):
            xmlids.append("pmk_theme.group_pmk_stock")
        if any(r.perm_approve_invoices for r in roles):
            xmlids.append("pmk_orders.group_invoice_approver")
        if any(r.perm_chats_manager for r in roles):
            xmlids.append("pmk_chats.group_chats_manager")
        if any(r.perm_admin for r in roles):
            xmlids.append("base.group_system")

        add_ids = {gid for x in xmlids if (gid := self._ref_group_id(x))}
        for r in roles:
            add_ids.update(r.extra_group_ids.ids)
        managed_ids = {gid for x in _MANAGED_GROUP_XMLIDS if (gid := self._ref_group_id(x))}
        return add_ids, managed_ids

    @api.model
    def apply_roles_to_user(self, user, roles):
        """Применяет объединённый набор прав ролей к пользователю Odoo."""
        add_ids, managed_ids = self.compute_effective_groups(roles)
        remove_ids = managed_ids - add_ids
        cmds = [(3, gid) for gid in remove_ids] + [(4, gid) for gid in add_ids]
        # В Odoo 19 поле групп у res.users — group_ids
        grp_field = "group_ids" if "group_ids" in user._fields else "groups_id"
        user.sudo().write({grp_field: cmds})

    def action_sync_matrix_rooms(self):
        return self.env["pmk.matrix.room"].action_sync_from_synapse()

    def action_apply_to_employees(self):
        self.ensure_one()
        emps = self.env["hr.employee"].sudo().search(
            [("pmk_role_ids", "in", self.id), ("user_id", "!=", False)]
        )
        updated = 0
        for emp in emps:
            if emp.user_id.active:
                self.apply_roles_to_user(emp.user_id, emp.pmk_role_ids)
                updated += 1
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Права обновлены",
                "message": f"Роль «{self.name}» применена к сотрудникам: {updated}.",
                "type": "success",
                "sticky": False,
            },
        }


class HrEmployeeAccess(models.Model):
    _inherit = "hr.employee"

    pmk_role_ids = fields.Many2many(
        "pmk.access.role",
        "pmk_employee_access_role_rel",
        "employee_id",
        "role_id",
        string="Роли доступа",
    )
    pmk_matrix_user_id = fields.Char("Element X (Matrix ID)", readonly=True, copy=False)
    pmk_access_state = fields.Selection(
        [
            ("none", "Нет доступа"),
            ("active", "Доступ активен"),
            ("blocked", "Заблокирован"),
        ],
        string="Статус доступа",
        compute="_compute_pmk_access_state",
    )

    @api.depends("user_id", "user_id.active")
    def _compute_pmk_access_state(self):
        for emp in self:
            if not emp.user_id:
                emp.pmk_access_state = "none"
            elif emp.user_id.active:
                emp.pmk_access_state = "active"
            else:
                emp.pmk_access_state = "blocked"

    def action_open_access_wizard(self):
        return self._open_access_wizard(force_new_password=False)

    def action_reset_password_wizard(self):
        """Быстрый перевыпуск общего пароля (Odoo + Element X) в 1 клик."""
        return self._open_access_wizard(force_new_password=True)

    def _open_access_wizard(self, force_new_password=False):
        self.ensure_one()
        default_login = ""
        if self.user_id:
            default_login = self.user_id.login
        elif self.work_email and "@" in self.work_email:
            default_login = self.work_email.split("@", 1)[0].lower()
        else:
            default_login = _translit_login(self.name)

        default_rooms = self.pmk_role_ids.mapped("matrix_room_ids")
        gen_pwd = _gen_password() if (force_new_password or not self.user_id) else ""
        wiz = self.env["pmk.employee.access.wizard"].create({
            "employee_id": self.id,
            "login": default_login,
            "password": gen_pwd,
            "role_ids": [(6, 0, self.pmk_role_ids.ids)],
            "matrix_room_ids": [(6, 0, default_rooms.ids)],
            "sync_matrix": True,
        })
        title = (
            "Перевыпуск пароля (Odoo + Element X)"
            if force_new_password
            else "Доступ сотрудника (Odoo + Element X)"
        )
        return {
            "type": "ir.actions.act_window",
            "name": title,
            "res_model": "pmk.employee.access.wizard",
            "res_id": wiz.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_block_access(self):
        self.ensure_one()
        notes = []
        if self.user_id:
            self.user_id.sudo().write({"active": False})
            notes.append(f"Odoo ({self.user_id.login}) заблокирован")
        if self.pmk_matrix_user_id:
            if _is_neutralized(self.env):
                notes.append(f"Element X ({self.pmk_matrix_user_id}): тестовая база, боевой чат не тронут")
            else:
                base, _srv, tok = _synapse_admin_channel(self.env)
                uid_enc = urllib.parse.quote(self.pmk_matrix_user_id, safe="")
                _synapse_call(base, tok, "POST", f"/_synapse/admin/v1/deactivate/{uid_enc}", {"erase": False})
                notes.append(f"Element X ({self.pmk_matrix_user_id}) деактивирован")
        if not notes:
            notes.append("У сотрудника не было активных доступов.")
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Блокировка доступа",
                "message": "; ".join(notes) + ".",
                "type": "warning",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }


class PmkEmployeeAccessWizard(models.TransientModel):
    _name = "pmk.employee.access.wizard"
    _description = "Мастер выдачи доступа (Odoo + Element X)"

    step = fields.Selection([("setup", "Настройка"), ("done", "Готово")], default="setup")
    employee_id = fields.Many2one("hr.employee", string="Сотрудник", required=True, readonly=True)
    has_existing_user = fields.Boolean(compute="_compute_existing")
    login = fields.Char("Логин (общий для Odoo и Element X)", required=True)
    password = fields.Char(
        "Общий пароль",
        help="Будет установлен и в Odoo, и в Element X. Для существующего пользователя можно оставить пустым, чтобы обновить только роли.",
    )
    role_ids = fields.Many2many(
        "pmk.access.role",
        "pmk_access_wiz_role_rel",
        "wiz_id",
        "role_id",
        string="Роли доступа (можно совмещать)",
    )
    sync_matrix = fields.Boolean("Создать / обновить доступ в Element X (chat.erppark.ru)", default=True)
    matrix_room_ids = fields.Many2many(
        "pmk.matrix.room",
        "pmk_access_wiz_room_rel",
        "wiz_id",
        "room_id",
        string="Добавить в комнаты Element X",
    )
    result_summary = fields.Text("Результат", readonly=True)
    memo_text = fields.Text("Памятка для сотрудника", readonly=True)

    @api.depends("employee_id")
    def _compute_existing(self):
        for w in self:
            w.has_existing_user = bool(w.employee_id.user_id)

    @api.onchange("role_ids")
    def _onchange_role_ids(self):
        if self.role_ids:
            rooms = self.role_ids.mapped("matrix_room_ids")
            if rooms:
                self.matrix_room_ids = [(6, 0, (self.matrix_room_ids | rooms).ids)]

    def action_regen_password(self):
        self.ensure_one()
        self.password = _gen_password()
        return self._reopen()

    def action_sync_rooms(self):
        self.ensure_one()
        self.env["pmk.matrix.room"].sync_from_synapse()
        return self._reopen()

    def _reopen(self):
        return {
            "type": "ir.actions.act_window",
            "name": "Доступ сотрудника (Odoo + Element X)",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_apply(self):
        self.ensure_one()
        emp = self.employee_id.sudo()
        login = re.sub(r"[^a-z0-9._@-]", "", (self.login or "").strip().lower())
        if not login:
            raise UserError(_("Укажите корректный логин (латиница, цифры, точка или подчёркивание)."))
        if not self.role_ids:
            raise UserError(_("Выберите хотя бы одну роль доступа."))
        if not emp.user_id and not (self.password or "").strip():
            raise UserError(_("Для нового пользователя нужно задать пароль (или нажмите «Сгенерировать»)."))

        pwd = (self.password or "").strip()
        Users = self.env["res.users"].sudo().with_context(no_reset_password=True)
        Role = self.env["pmk.access.role"].sudo()
        summary_lines = []

        # ── 1. Пользователь Odoo ──
        user = emp.user_id
        if not user:
            user = Users.with_context(active_test=False).search([("login", "=", login)], limit=1)
        if user:
            vals = {"active": True, "name": emp.name, "login": login}
            if pwd:
                vals["password"] = pwd
            user.write(vals)
            summary_lines.append(f"Odoo: обновлён пользователь {login}" + (" (пароль обновлён)" if pwd else ""))
        else:
            user = Users.create({
                "name": emp.name,
                "login": login,
                "password": pwd,
                "email": emp.work_email or f"{login}@pmkpark.ru",
                "company_id": self.env.company.id,
                "company_ids": [(6, 0, [self.env.company.id])],
            })
            summary_lines.append(f"Odoo: создан пользователь {login}")

        Role.apply_roles_to_user(user, self.role_ids)
        emp.write({
            "user_id": user.id,
            "pmk_role_ids": [(6, 0, self.role_ids.ids)],
        })
        roles_str = ", ".join(self.role_ids.mapped("name"))
        summary_lines.append(f"Назначены роли: {roles_str}")

        # ── 2. Пользователь Element X (Synapse Admin API) ──
        matrix_local = login.split("@", 1)[0]
        matrix_local = re.sub(r"[^a-z0-9._=-]", "", matrix_local)
        matrix_uid = ""
        server_name = "chat.erppark.ru"

        if self.sync_matrix:
            if _is_neutralized(self.env):
                matrix_uid = f"@{matrix_local}:{server_name}"
                emp.write({"pmk_matrix_user_id": matrix_uid})
                summary_lines.append(
                    f"Element X: [тестовая база — симуляция] {matrix_uid} (на боевом создастся реально)"
                )
            else:
                base, server_name, tok = _synapse_admin_channel(self.env)
                matrix_uid = f"@{matrix_local}:{server_name}"
                uid_enc = urllib.parse.quote(matrix_uid, safe="")
                payload = {
                    "displayname": emp.name,
                    "admin": bool(any(r.perm_admin for r in self.role_ids)),
                    "deactivated": False,
                }
                if pwd:
                    payload["password"] = pwd
                _synapse_call(base, tok, "PUT", f"/_synapse/admin/v2/users/{uid_enc}", payload)
                emp.write({"pmk_matrix_user_id": matrix_uid})
                summary_lines.append(f"Element X: аккаунт {matrix_uid} готов")

                joined = 0
                for room in self.matrix_room_ids:
                    rid_enc = urllib.parse.quote(room.room_id, safe="")
                    try:
                        _synapse_call(base, tok, "POST", f"/_synapse/admin/v1/join/{rid_enc}", {"user_id": matrix_uid})
                        joined += 1
                    except Exception as exc:
                        _logger.warning("pmk_chats: не удалось добавить %s в комнату %s: %s", matrix_uid, room.name, exc)
                if self.matrix_room_ids:
                    summary_lines.append(f"Element X: добавлен в комнат — {joined} из {len(self.matrix_room_ids)}")

        # ── 3. Готовая памятка для сотрудника ──
        pwd_line = pwd if pwd else "(прежний пароль без изменений)"
        memo = [
            f"Доступ в систему ПМК Парк — {emp.name}",
            f"Роли: {roles_str}",
            "",
            "1. ERP-система (Odoo):",
            "   Сайт: https://erppark.ru",
            f"   Логин: {login}",
            f"   Пароль: {pwd_line}",
        ]
        if self.sync_matrix:
            memo += [
                "",
                "2. Корпоративный чат (Element X):",
                f"   Сервер: {server_name}",
                f"   Логин: {matrix_local}",
                f"   Пароль: {pwd_line}",
            ]

        self.write({
            "step": "done",
            "result_summary": "\n".join(summary_lines),
            "memo_text": "\n".join(memo),
        })
        return self._reopen()
