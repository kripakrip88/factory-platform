# -*- coding: utf-8 -*-
from datetime import date, datetime

from odoo import api, fields, models

_MONTHS_GEN = (
    "", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")


def _greeting(now):
    h = now.hour
    if 5 <= h < 12:
        return "Доброе утро"
    if 12 <= h < 18:
        return "Добрый день"
    if 18 <= h < 23:
        return "Добрый вечер"
    return "Доброй ночи"


def _fmt_date(d):
    return f"{_WEEKDAYS[d.weekday()]}, {d.day} {_MONTHS_GEN[d.month]}"


def _deadline_meta(dl, today):
    if not dl:
        return ("без срока", "")
    d = dl.date() if isinstance(dl, datetime) else dl
    diff = (d - today).days
    if diff < 0:
        return (f"просрочено {-diff} дн.", "bad")
    if diff == 0:
        return ("сегодня", "warn")
    if diff == 1:
        return ("завтра", "warn")
    return (f"{d.day} {_MONTHS_GEN[d.month]}", "")


class PmkProjHome(models.AbstractModel):
    _name = "pmk.proj.home"
    _description = "Данные главной страницы раздела «Проекты»"

    @api.model
    def get_data(self):
        user = self.env.user
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        today = now.date()
        first_name = (user.name or "").strip().split(" ")[0]
        hello = f"{_greeting(now)}, {first_name}" if first_name else _greeting(now)

        Project = self.env["project.project"]
        Task = self.env["project.task"]

        projects = Project.search([("active", "=", True)], order="sequence, id")
        # Открытые задачи (не в закрытых стадиях и не отменены/выполнены)
        open_domain = [
            ("active", "=", True),
            ("state", "not in", ("1_done", "1_canceled")),
            ("stage_id.fold", "=", False),
        ]

        # Задачи по проектам одним проходом
        proj_tasks = Task.search(open_domain + [("project_id", "in", projects.ids)])
        by_proj = {}
        for t in proj_tasks:
            pid = t.project_id.id
            info = by_proj.setdefault(pid, {"open": 0, "overdue": 0, "my": 0})
            info["open"] += 1
            dl_val = t.date_deadline or (getattr(t, "pmk_date_due", False) or False)
            if dl_val:
                dl = dl_val.date() if isinstance(dl_val, datetime) else dl_val
                if dl < today:
                    info["overdue"] += 1
            if user.id in t.user_ids.ids:
                info["my"] += 1

        # Определяем специальные проекты (Заказы в работе, Доработка системы)
        orders_proj = self.env.ref("pmk_orders.project_orders", raise_if_not_found=False)
        dev_proj = self.env.ref("pmk_theme.project_dev", raise_if_not_found=False)

        project_rows = []
        total_open = 0
        total_overdue = 0
        for p in projects:
            info = by_proj.get(p.id, {"open": 0, "overdue": 0, "my": 0})
            total_open += info["open"]
            total_overdue += info["overdue"]
            project_rows.append({
                "id": p.id,
                "name": p.name,
                "manager": p.user_id.name or "Без ответственного",
                "open": info["open"],
                "overdue": info["overdue"],
                "my": info["my"],
                "is_orders": bool(orders_proj and p.id == orders_proj.id),
                "is_dev": bool(dev_proj and p.id == dev_proj.id),
            })

        # Личные дела (Список дел: project_id = False) + мои задачи в проектах
        my_open_tasks = Task.search(
            [
                ("active", "=", True),
                ("state", "not in", ("1_done", "1_canceled")),
                ("user_ids", "in", [user.id]),
                "|", ("project_id", "=", False), ("stage_id.fold", "=", False),
            ],
            limit=120,
        )
        my_overdue = 0
        task_items = []
        for t in my_open_tasks:
            dl = t.date_deadline or (getattr(t, "pmk_date_due", False) or False)
            d = dl.date() if isinstance(dl, datetime) else dl
            if d and d < today:
                my_overdue += 1
            label, level = _deadline_meta(dl, today)
            sort_key = (
                0 if level == "bad" else (1 if level == "warn" else (2 if d else 3)),
                d or date(2099, 12, 31),
                -t.id,
            )
            task_items.append((
                sort_key,
                {
                    "id": t.id,
                    "name": t.name,
                    "project": t.project_id.name if t.project_id else "Список дел",
                    "stage": t.stage_id.name if t.stage_id else "",
                    "deadline": label,
                    "level": level,
                    "is_todo": not bool(t.project_id),
                },
            ))
        task_items.sort(key=lambda x: x[0])
        top_tasks = [item for _, item in task_items[:10]]

        orders_info = by_proj.get(orders_proj.id, {"open": 0, "overdue": 0}) if orders_proj else {"open": 0, "overdue": 0}
        dev_info = by_proj.get(dev_proj.id, {"open": 0, "overdue": 0}) if dev_proj else {"open": 0, "overdue": 0}

        kpis = [
            {
                "key": "all_projects",
                "label": "Проекты",
                "value": str(len(projects)),
                "sub": f"открытых задач: {total_open}",
                "level": "",
            },
            {
                "key": "orders",
                "label": "Заказы в работе",
                "value": str(orders_info["open"]),
                "sub": f"просрочено: {orders_info['overdue']}" if orders_info["overdue"] else "всё по графику",
                "level": "bad" if orders_info["overdue"] else "",
            },
            {
                "key": "dev",
                "label": "Доработка системы",
                "value": str(dev_info["open"]),
                "sub": f"просрочено: {dev_info['overdue']}" if dev_info["overdue"] else "активных задач",
                "level": "warn" if dev_info["overdue"] else "",
            },
            {
                "key": "todo",
                "label": "Мои задачи и дела",
                "value": str(len(my_open_tasks)),
                "sub": f"просрочено: {my_overdue}" if my_overdue else "просроченных нет",
                "level": "bad" if my_overdue else "",
            },
        ]

        return {
            "hello": hello,
            "date": _fmt_date(today),
            "kpis": kpis,
            "projects": project_rows,
            "tasks": top_tasks,
            "total_my_tasks": len(my_open_tasks),
        }
