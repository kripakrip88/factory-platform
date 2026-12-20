# -*- coding: utf-8 -*-
"""Главная справочников (09.12.2026): данные страницы одним вызовом.

От имени человека, без sudo; нет прав на модель — раздел не показывается.
Быстрые count-запросы без тяжёлых переборов (правило 11: скорость прежде всего).
"""
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from odoo.addons.pmk_sales_home.models.sales_home import MONTHS, WEEKDAYS, plural

PRICE_STALE_DAYS = 14


def fmt_int(n):
    return "{:,}".format(int(n or 0)).replace(",", "\u00a0")


class PmkRefHome(models.AbstractModel):
    _name = "pmk.ref.home"
    _description = "Главная справочников"

    def _safe_count(self, model_name, domain=None):
        if model_name not in self.env:
            return None
        Model = self.env[model_name]
        if not Model.has_access("read"):
            return None
        try:
            return Model.search_count(domain or [])
        except AccessError:
            return None

    @api.model
    def get_dashboard(self):
        today = fields.Date.context_today(self)
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        hello = "Доброе утро" if now.hour < 12 else ("Добрый день" if now.hour < 18 else "Добрый вечер")
        first = (self.env.user.name or "").split()[0] if self.env.user.name else ""
        stale_before = today - timedelta(days=PRICE_STALE_DAYS)

        # ─── Партнёры и команда ─────────────────────────────────────────
        Partner = self.env["res.partner"]
        has_price_fields = "pmk_price_last_date" in Partner._fields
        cust_domain = [("is_company", "=", True), ("supplier_rank", "=", 0)]
        if "pmk_price_supplier" in Partner._fields:
            cust_domain.append(("pmk_price_supplier", "=", False))
        customers = self._safe_count("res.partner", cust_domain)
        customers_no_vat = self._safe_count(
            "res.partner",
            cust_domain + [("vat", "=", False)],
        )
        supp_domain = (
            ["|", ("supplier_rank", ">", 0), ("pmk_price_supplier", "=", True)]
            if "pmk_price_supplier" in Partner._fields
            else [("supplier_rank", ">", 0)]
        )
        suppliers = self._safe_count("res.partner", supp_domain)
        stale_suppliers = (
            self._safe_count(
                "res.partner",
                supp_domain + [("pmk_price_last_date", "!=", False), ("pmk_price_last_date", "<", stale_before)],
            )
            if has_price_fields
            else None
        )
        no_email_suppliers = (
            self._safe_count(
                "res.partner",
                supp_domain + [("pmk_price_email", "=", False)],
            )
            if "pmk_price_email" in Partner._fields
            else None
        )
        supply_cats = self._safe_count("pmk.supply.category")
        employees = self._safe_count("hr.employee")
        departments = (
            self._safe_count("hr.department")
            if self.env.user.has_group("base.group_system")
            else None
        )

        # ─── Металл, крепёж и покрытия ──────────────────────────────────
        products = self._safe_count("product.template")
        Profile = self.env["pmk.metal.profile"] if "pmk.metal.profile" in self.env else None
        prof_base = [("pmk_pending", "=", False)] if Profile and "pmk_pending" in Profile._fields else []
        profiles = self._safe_count("pmk.metal.profile", prof_base)
        profiles_priced = (
            self._safe_count("pmk.metal.profile", prof_base + [("product_tmpl_id.seller_ids", "!=", False)])
            if Profile and "product_tmpl_id" in Profile._fields
            else None
        )
        profiles_no_price = (
            max(0, profiles - profiles_priced)
            if (profiles is not None and profiles_priced is not None)
            else None
        )
        sheets = self._safe_count("pmk.metal.sheet")
        fasteners = self._safe_count("pmk.metal.fastener")
        grades = self._safe_count("pmk.metal.grade")
        paint_c = self._safe_count("pmk.paint.coating")
        dobor_c = self._safe_count("pmk.dobor.coating")
        coatings = (paint_c or 0) + (dobor_c or 0) if (paint_c is not None or dobor_c is not None) else None

        # ─── Типовые изделия и правила ──────────────────────────────────
        pending = self._safe_count("pmk.metal.pending")
        opora_ref = self._safe_count("pmk.opora.ref")
        price_policy = self._safe_count("pmk.price.policy")

        # ─── Верхние KPI-плитки ─────────────────────────────────────────
        kpis = []
        if pending is not None:
            kpis.append({
                "key": "pending",
                "label": _("На разбор (новые позиции)"),
                "value": fmt_int(pending),
                "sub": _("из счетов и расчётов ждут проверки") if pending else _("очередь пуста"),
                "level": "warn" if pending else "ok",
            })
        if profiles_no_price is not None:
            kpis.append({
                "key": "profiles",
                "label": _("Прокат без цены закупки"),
                "value": fmt_int(profiles_no_price),
                "sub": _("из %s в сортаменте · влияют на КП") % fmt_int(profiles),
                "level": "warn" if profiles_no_price else "ok",
            })
        if stale_suppliers is not None:
            kpis.append({
                "key": "suppliers_stale",
                "label": _("Устаревшие прайсы (>%d дн.)") % PRICE_STALE_DAYS,
                "value": fmt_int(stale_suppliers),
                "sub": _("пора запросить обновление") if stale_suppliers else _("все прайсы свежие"),
                "level": "bad" if stale_suppliers else "ok",
            })
        if customers is not None or suppliers is not None:
            c_cnt = customers or 0
            s_cnt = suppliers or 0
            kpis.append({
                "key": "customers",
                "label": _("Контрагенты и поставщики"),
                "value": fmt_int(c_cnt + s_cnt),
                "sub": "%s %s · %s %s" % (
                    fmt_int(c_cnt), plural(c_cnt, "клиент", "клиента", "клиентов"),
                    fmt_int(s_cnt), plural(s_cnt, "поставщик", "поставщика", "поставщиков"),
                ),
                "level": "",
            })

        # ─── 3 группы разделов ──────────────────────────────────────────
        def item(key, name, desc, count, keywords, badge=None, badge_level=""):
            if count is None:
                return None
            return {
                "key": key,
                "name": name,
                "desc": desc,
                "count": count if isinstance(count, str) else fmt_int(count),
                "keywords": keywords,
                "badge": badge or "",
                "badge_level": badge_level,
            }

        g_partners = [x for x in [
            item("customers", _("Контрагенты"), _("Клиенты, реквизиты по ИНН, контакты"), customers,
                 "контрагенты клиенты инн реквизиты",
                 badge=("%d без ИНН" % customers_no_vat) if customers_no_vat else "",
                 badge_level="warn" if customers_no_vat else ""),
            item("suppliers", _("Поставщики"), _("Реестр поставщиков металла и прайсов"), suppliers,
                 "поставщики металл прайс email",
                 badge=("%d старых" % stale_suppliers) if stale_suppliers else "",
                 badge_level="bad" if stale_suppliers else ""),
            item("contracts", _("Договоры"), _("Договоры с контрагентами и приложения"),
                 self._safe_count("pmk.contract"), "договоры контрагенты приложения"),
            item("supply_cats", _("Группы поставки"), _("Группировка поставщиков для рассылки"), supply_cats,
                 "группы поставки рассылка категории"),
            item("employees", _("Сотрудники"), _("Менеджеры, инженеры, операторы"), employees,
                 "сотрудники люди менеджеры операторы лазер"),
            item("departments", _("Подразделения"), _("Отделы и участки производства"), departments,
                 "подразделения отделы структура"),
            item("access_roles", _("Роли доступа"), _("Шаблоны прав Odoo и комнат Element X"),
                 self._safe_count("pmk.access.role"), "роли доступа права element"),
        ] if x]

        g_metal = [x for x in [
            item("products", _("Номенклатура"), _("Общий каталог позиций и цен закупки"), products,
                 "номенклатура товары мост цены"),
            item("certificates", _("Сертификаты"), _("Сертификаты качества на металл и сканы"),
                 self._safe_count("pmk.metal.certificate", [("parse_status", "=", "ok")]),
                 "сертификаты качество плавки гост сканы"),
            item("profiles", _("Металлопрокат"), _("Сортамент, вес метра, площадь окраски"), profiles,
                 "металлопрокат сортамент швеллер балка труба уголок",
                 badge=("%s с ценой" % fmt_int(profiles_priced)) if profiles_priced is not None else "",
                 badge_level="ok" if profiles_priced else ""),
            item("sheets", _("Листовой металл"), _("Толщины, габариты листов и бухт"), sheets,
                 "листовой металл лист раскрой толщина"),
            item("fasteners", _("Метизы и крепёж"), _("Болты, гайки, шайбы, ГОСТ и массы"), fasteners,
                 "метизы крепёж болты гайки шайбы"),
            item("grades", _("Марки стали"), _("Ст3сп/пс, 09Г2С, С345, оцинковка"), grades,
                 "марки стали ст3 09г2с с345"),
            item("paint_coatings", _("Покрытия и окраска"), _("Покрытия конструкций и доборных (RAL)"), coatings,
                 "покрытия окраска грунт эмаль ral доборки"),
        ] if x]

        g_rules = [x for x in [
            item("product_types", _("Категории изделий"), _("Типы изделий и правила расчёта"),
                 self._safe_count("pmk.product.type"), "категории изделий типы"),
            item("dobor_templates", _("Шаблоны доборки"), _("Типовые профили доборных элементов"),
                 self._safe_count("pmk.dobor.template"), "шаблоны доборки гибка профили"),
            item("opora_ref", _("Справочник опор"), _("ОСТ 36-146-88, ОСТ 36-94-83"), opora_ref,
                 "опоры ост 36-146 36-94 трубопроводы"),
            item("opora_drawings", _("Чертежи опор (в.2)"), _("Параметрические развёртки и DXF"),
                 "в.2" if opora_ref is not None else None,
                 "чертежи опор генератор развертки"),
            item("price_policy", _("Ценовая политика"), _("Наценки, пороги маржи, правила КП"), price_policy,
                 "ценовая политика наценка маржа пороги"),
            item("pending", _("Новые позиции на разбор"), _("Нераспознанный прокат из заявок"), pending,
                 "на разбор новые позиции очередь",
                 badge=("%d шт." % pending) if pending else "",
                 badge_level="warn" if pending else ""),
        ] if x]

        groups = []
        for title, items in (
            (_("Партнёры и команда"), g_partners),
            (_("Металл, крепёж и покрытия"), g_metal),
            (_("Типовые изделия и правила"), g_rules),
        ):
            if items:
                groups.append({
                    "title": title,
                    "count_text": "%d %s" % (len(items), plural(len(items), "раздел", "раздела", "разделов")),
                    "items": items,
                })

        # ─── Сигналы «Требует внимания» ─────────────────────────────────
        alerts = []
        if pending:
            alerts.append({
                "key": "pending",
                "title": "%d %s на разбор" % (pending, plural(pending, "новая позиция", "новые позиции", "новых позиций")),
                "sub": _("Пришли из расчётов и счетов поставщиков"),
                "cta": _("Разобрать →"),
            })
        if stale_suppliers:
            alerts.append({
                "key": "suppliers_stale",
                "title": "%d %s без свежего прайса (>%d дн.)" % (
                    stale_suppliers, plural(stale_suppliers, "поставщик", "поставщика", "поставщиков"), PRICE_STALE_DAYS,
                ),
                "sub": _("Цены в расчётах могут быть неактуальны"),
                "cta": _("Открыть →"),
            })
        if customers_no_vat:
            alerts.append({
                "key": "customers_no_vat",
                "title": "%d %s без ИНН" % (
                    customers_no_vat, plural(customers_no_vat, "компания", "компании", "компаний"),
                ),
                "sub": _("Можно дозаполнить реквизиты по ИНН через DaData"),
                "cta": _("Показать →"),
            })
        if no_email_suppliers:
            alerts.append({
                "key": "suppliers",
                "title": "%d %s без email для рассылки прайсов" % (
                    no_email_suppliers, plural(no_email_suppliers, "поставщик", "поставщика", "поставщиков"),
                ),
                "sub": _("Не указан email для запроса прайсов"),
                "cta": _("Проверить →"),
            })

        return {
            "hello": "%s, %s" % (hello, first) if first else hello,
            "date": "%s, %d %s" % (WEEKDAYS[today.weekday()], today.day, MONTHS[today.month - 1]),
            "kpis": kpis,
            "groups": groups,
            "alerts": alerts,
        }

    @api.model
    def open_block(self, key):
        action_map = {
            "customers": "account.res_partner_action_customer",
            "customers_no_vat": "account.res_partner_action_customer",
            "suppliers": "pmk_purchase.action_price_supplier",
            "suppliers_stale": "pmk_purchase.action_price_supplier",
            "contracts": "pmk_orders.action_pmk_contracts",
            "supply_cats": "pmk_purchase.action_supply_category",
            "employees": "hr.open_view_employee_list_my",
            "departments": "hr.hr_department_tree_action",
            "access_roles": "pmk_chats.action_pmk_access_role",
            "products": "pmk_bridge.action_pmk_catalog_page",
            "certificates": "pmk_orders.action_pmk_metal_certificate",
            "product_types": "pmk_orders.action_pmk_product_types",
            "dobor_templates": "pmk_orders.action_pmk_dobor_templates",
            "profiles": "pmk_calc.action_metal_profile",
            "sheets": "pmk_calc.action_metal_sheet",
            "fasteners": "pmk_calc.action_metal_fastener",
            "grades": "pmk_calc.action_metal_grade",
            "paint_coatings": "pmk_calc.action_paint_coating",
            "pending": "pmk_calc.action_metal_pending",
            "opora_ref": "pmk_opora.action_opora_ref",
            "opora_drawings": "pmk_opora.action_opora_drawings",
            "price_policy": "pmk_bolt.action_price_policy",
        }
        xmlid = action_map.get(key)
        if not xmlid:
            return False
        action = self.env.ref(xmlid, raise_if_not_found=False)
        if not action:
            return False
        res = action.read()[0]
        Partner = self.env["res.partner"]
        cust_domain = [("is_company", "=", True), ("supplier_rank", "=", 0)]
        if "pmk_price_supplier" in Partner._fields:
            cust_domain.append(("pmk_price_supplier", "=", False))
        if key == "customers":
            res["domain"] = cust_domain
        elif key == "customers_no_vat":
            res["domain"] = cust_domain + [("vat", "=", False)]
        elif key == "suppliers_stale":
            stale_before = fields.Date.context_today(self) - timedelta(days=PRICE_STALE_DAYS)
            res["domain"] = [
                "|", ("supplier_rank", ">", 0), ("pmk_price_supplier", "=", True),
                ("pmk_price_last_date", "!=", False), ("pmk_price_last_date", "<", stale_before),
            ]
        return res
