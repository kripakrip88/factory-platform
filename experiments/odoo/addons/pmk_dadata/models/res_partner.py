# -*- coding: utf-8 -*-
"""Заполнение реквизитов контрагента по ИНН через DaData."""

import logging

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..tools.legal_name import short_name

_logger = logging.getLogger(__name__)

API_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
# Поиск по названию (14.10.2026, «Новый контрагент из письма»): ИНН в письме
# нет — выбрать организацию из похожих.
SUGGEST_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/party"
# Одноимённых организаций по стране много («ООО «АПЕКС ГРУПП»» — пять штук):
# свой край — выше в выдаче (КЛАДР 27 — Хабаровский край).
BOOST_KLADR = "27"
CHECKO_COMPANY_URL = "https://api.checko.ru/v2/company"
CHECKO_ENTREPRENEUR_URL = "https://api.checko.ru/v2/entrepreneur"
TIMEOUT = 10


class ResPartner(models.Model):
    _inherit = "res.partner"

    pmk_legal_name = fields.Text(
        "Полное наименование",
        help="Как в ЕГРЮЛ, с организационно-правовой формой. "
             "Идёт в договоры и печатные формы.",
    )
    # ─── Короткое название (Антон 14.10.2026) ─────────────────────────────
    # «ООО «ПРОЦЕСС»», «ИП Чулков В.В.» вместо «ОБЩЕСТВО С ОГРАНИЧЕННОЙ
    # ОТВЕТСТВЕННОСТЬЮ…» и полного ФИО. Сокращаем при любой записи названия —
    # руками, по ИНН, из МоегоСклада; длинное уходит в «Полное наименование»,
    # если там пусто (договоры, печать). Контекст pmk_keep_full_name — не
    # сокращать.
    @api.model
    def _pmk_short_vals(self, vals):
        name = vals.get("name")
        if not name or self.env.context.get("pmk_keep_full_name"):
            return vals, None
        short = short_name(name)
        if short == name:
            return vals, None
        return dict(vals, name=short), name

    @api.model_create_multi
    def create(self, vals_list):
        new_list = []
        for vals in vals_list:
            vals, full = self._pmk_short_vals(vals)
            if full and not vals.get("pmk_legal_name"):
                vals["pmk_legal_name"] = full
            new_list.append(vals)
        return super().create(new_list)

    def write(self, vals):
        vals, full = self._pmk_short_vals(vals)
        if full and "pmk_legal_name" not in vals:
            empty = self.filtered(lambda p: not p.pmk_legal_name)
            if empty:
                super(ResPartner, empty).write({"pmk_legal_name": full})
        return super().write(vals)

    pmk_legal_address = fields.Text(
        "Юридический адрес",
        help="Одной строкой, как в выписке. Адрес доставки и почтовый "
             "заполняются отдельно в блоке контактов.",
    )
    # Разбор UX, шаг 8 (Антон, 28.09.2026): «сделаем одну плашку как
    # юридический адрес такого же размера, только фактический адрес». Вместо
    # девяти полей разложенного адреса (улица, дом, город, индекс, страна…),
    # которые завод не заполняет: их по-прежнему пишет «Заполнить по ИНН» из
    # юридического адреса — для печатных форм, — но на экране их больше нет.
    pmk_actual_address = fields.Text(
        "Фактический адрес",
        help="Где контрагент на самом деле: склад, производство, куда везти "
             "или откуда забирать. Одной строкой. Совпадает с юридическим — "
             "можно не заполнять.",
    )
    pmk_address_note = fields.Char(
        "Комментарий к адресу",
        help="Ориентир, номер офиса, как проехать — то, чего нет в выписке.",
    )
    pmk_dadata_status = fields.Char(
        "Состояние по ЕГРЮЛ", readonly=True,
        help="Что ответил справочник при последнем заполнении по ИНН.",
    )
    pmk_checko_contacts = fields.Text(
        "Все контакты (Checko.ru)",
        readonly=True,
        help="Полный список телефонов и email, найденных по ИНН в Checko.ru.",
    )

    # ------------------------------------------------------------------
    def _pmk_inn_checked(self):
        """ИНН карточки или понятный отказ."""
        self.ensure_one()
        inn = (self.inn or "").strip()
        if not inn:
            raise UserError(_("Сначала укажите ИНН."))
        if not inn.isdigit() or len(inn) not in (10, 12):
            raise UserError(_(
                "ИНН должен быть из 10 цифр у организации или 12 у "
                "предпринимателя. Сейчас там «%s».", inn))
        return inn

    @api.model
    def _pmk_dadata_values(self, data):
        """Ответ справочника → значения полей карточки (пустое — False) и
        код состояния (ACTIVE, LIQUIDATED…). Один разбор и для «Заполнить по
        ИНН», и для «Сверить по ИНН» (шаг З-17)."""
        name = data.get("name") or {}
        address = data.get("address") or {}
        addr_data = address.get("data") or {}
        state = data.get("state") or {}
        street = False
        if addr_data.get("street_with_type"):
            house = addr_data.get("house_with_type") or ""
            street = " ".join(x for x in (addr_data["street_with_type"], house) if x)
        values = {
            "name": short_name(name.get("short_with_opf") or name.get("full_with_opf")) or False,
            "pmk_legal_name": name.get("full_with_opf") or False,
            "pmk_legal_address": address.get("value") or False,
            "pmk_dadata_status": self._pmk_status_label(state.get("status")),
            "kpp": data.get("kpp") or False,
            "ogrn": data.get("ogrn") or False,
            "okpo": data.get("okpo") or False,
            "fias_id": addr_data.get("fias_id") or False,
            "zip": addr_data.get("postal_code") or False,
            "city": addr_data.get("city") or addr_data.get("settlement") or False,
            "street": street,
        }
        return values, state.get("status")

    def action_pmk_fill_by_inn(self):
        """Заполнить реквизиты по ИНН."""
        self.ensure_one()
        inn = self._pmk_inn_checked()
        found, status = self._pmk_dadata_values(self._pmk_dadata_find(inn))

        vals = {
            "pmk_legal_name": found["pmk_legal_name"],
            "pmk_legal_address": found["pmk_legal_address"],
            "pmk_dadata_status": found["pmk_dadata_status"],
        }
        # Короткое имя подставляем только в пустое поле: у заведённых вручную
        # контрагентов название часто привычнее выписочного.
        if not self.name or self.name == inn:
            vals["name"] = found["name"]

        for field in ("kpp", "ogrn", "okpo", "fias_id"):
            if found[field] and field in self._fields:
                vals[field] = found[field]

        # Разложенный адрес нужен Odoo для доставки и печатных форм —
        # заполняем, но не затираем уже введённое руками.
        for field in ("zip", "city", "street"):
            if not self[field] and found[field]:
                vals[field] = found[field]
        if not self.country_id:
            ru = self.env.ref("base.ru", raise_if_not_found=False)
            if ru:
                vals["country_id"] = ru.id

        self.write(vals)

        if status and status != "ACTIVE":
            # Не ошибка: ликвидированного контрагента иногда заводят намеренно,
            # чтобы закрыть старые документы. Но сказать об этом надо громко.
            return self._pmk_notify(
                "warning", _("Реквизиты заполнены"),
                _("Внимание: по ЕГРЮЛ организация «%s». Проверьте, тот ли это контрагент.",
                  self._pmk_status_label(status)))
        return self._pmk_notify(
            "success", _("Реквизиты заполнены"),
            _("Данные получены из справочника по ИНН %s.", inn))

    def action_pmk_check_by_inn(self):
        """«Сверить по ИНН» (шаг З-17): показать, что поменяется, и ничего не
        менять до «Применить» в окне сверки (models/dadata_check.py).

        «Заполнить по ИНН» пишет сразу и перезаписывает выписочные поля —
        поэтому у заполненной карточки вместо неё эта кнопка."""
        self.ensure_one()
        inn = self._pmk_inn_checked()
        found, status = self._pmk_dadata_values(self._pmk_dadata_find(inn))
        return self.env["pmk.dadata.check"]._pmk_open(self, inn, found, status)

    def action_pmk_checko_contacts(self):
        """Подгружает телефоны, email и сайт контрагента по ИНН из Checko.ru.

        Не перезаписывает уже заполненные телефон/email/сайт: пустые поля
        заполняет сразу, а полный список найденных контактов фиксирует в ленте
        карточки и показывает в уведомлении.
        """
        self.ensure_one()
        inn = self._pmk_inn_checked()
        api_key = (self.env["ir.config_parameter"].sudo().get_param("pmk.checko.api_key") or "").strip()
        if not api_key:
            raise UserError(_("Не задан ключ Checko.ru. Системный параметр pmk.checko.api_key пуст."))

        url = CHECKO_COMPANY_URL if len(inn) == 10 else CHECKO_ENTREPRENEUR_URL
        try:
            response = requests.get(
                url,
                params={"key": api_key, "inn": inn},
                headers={"Accept": "application/json", "User-Agent": "PMK-Park-ERP/1.0"},
                timeout=TIMEOUT,
            )
        except requests.Timeout:
            raise UserError(_("Checko.ru не ответил за %s секунд. Попробуйте ещё раз.", TIMEOUT))
        except requests.RequestException as exc:
            _logger.warning("Checko.ru недоступен: %s", exc)
            raise UserError(_("Не удалось связаться с Checko.ru: %s", exc))

        if response.status_code != 200:
            raise UserError(_("Checko.ru ответил ошибкой HTTP %s.", response.status_code))

        payload = response.json() or {}
        meta = payload.get("meta") or {}
        if meta.get("status") not in ("ok", None):
            raise UserError(_("Checko.ru: %s", meta.get("message") or meta.get("status")))

        data = payload.get("data") or {}
        if not data:
            return self._pmk_notify(
                "warning", _("Checko.ru"), _("По ИНН %s компания не найдена.", inn))

        def _to_list(val):
            if not val:
                return []
            if isinstance(val, str):
                return [val.strip()] if val.strip() else []
            if isinstance(val, list):
                return [str(x).strip() for x in val if x and str(x).strip()]
            return []

        contacts = data.get("Контакты") if isinstance(data.get("Контакты"), dict) else {}
        phones = _to_list(contacts.get("Тел"))
        emails = _to_list(contacts.get("Емэйл"))
        websites = _to_list(contacts.get("ВебСайт"))
        website = websites[0] if websites else ""
        if website and not website.startswith(("http://", "https://")):
            website = "https://" + website

        vals = {}
        if phones and not self.phone:
            vals["phone"] = phones[0]
        if emails and not self.email:
            vals["email"] = emails[0]
        if website and not self.website:
            vals["website"] = website

        # Если карточка совсем пустая (новый контрагент) — заодно заполним базовые поля
        if not self.name and (data.get("НаимСокр") or data.get("НаимПолн")):
            vals["name"] = data.get("НаимСокр") or data.get("НаимПолн")
        if not self.kpp and data.get("КПП"):
            vals["kpp"] = str(data.get("КПП")).strip()
        if not self.ogrn and (data.get("ОГРН") or data.get("ОГРНИП")):
            vals["ogrn"] = str(data.get("ОГРН") or data.get("ОГРНИП")).strip()
        jur = data.get("ЮрАдрес")
        if not self.pmk_legal_address and isinstance(jur, dict) and jur.get("АдресРФ"):
            vals["pmk_legal_address"] = str(jur.get("АдресРФ")).strip()

        if vals:
            self.write(vals)

        summary_parts = []
        if phones:
            summary_parts.append(_("Телефоны: %s", ", ".join(phones[:10])))
        if emails:
            summary_parts.append(_("Email: %s", ", ".join(emails[:10])))
        if website:
            summary_parts.append(_("Сайт: %s", website))

        if not summary_parts:
            return self._pmk_notify(
                "info", _("Checko.ru"),
                _("В Checko.ru по ИНН %s открытых телефонов, email и сайта не найдено.", inn))

        # Сохраняем полный список найденных телефонов/email в видимое поле на «Реквизитах»
        extra_lines = []
        if phones:
            extra_lines.append("Телефоны: " + ", ".join(phones[:10]))
        if emails:
            extra_lines.append("Email: " + ", ".join(emails[:10]))
        if extra_lines:
            self.write({"pmk_checko_contacts": "\n".join(extra_lines)})

        self.message_post(
            body=_("Проверка Checko.ru (ИНН %s): %s", inn, " · ".join(summary_parts)),
            subtype_xmlid="mail.mt_note",
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "title": _("Контакты Checko.ru"),
                "message": " · ".join(summary_parts),
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    # ------------------------------------------------------------------
    def _pmk_dadata_find(self, inn):
        ICP = self.env["ir.config_parameter"].sudo()
        api_key = ICP.get_param("pmk.dadata.api_key")
        if not api_key:
            raise UserError(_(
                "Не задан ключ DaData. Системный параметр pmk.dadata.api_key пуст."))
        try:
            response = requests.post(
                API_URL,
                json={"query": inn},
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Authorization": "Token %s" % api_key,
                },
                timeout=TIMEOUT,
            )
        except requests.Timeout:
            raise UserError(_(
                "Справочник не ответил за %s секунд. Попробуйте ещё раз.", TIMEOUT))
        except requests.RequestException as exc:
            _logger.warning("DaData недоступна: %s", exc)
            raise UserError(_("Не удалось связаться со справочником: %s", exc))

        if response.status_code == 401:
            raise UserError(_("Справочник не принял ключ. Проверьте pmk.dadata.api_key."))
        if response.status_code == 403:
            raise UserError(_(
                "Справочник отказал в доступе — обычно это исчерпанный дневной лимит."))
        if response.status_code != 200:
            raise UserError(_("Справочник ответил ошибкой %s.", response.status_code))

        suggestions = (response.json() or {}).get("suggestions") or []
        if not suggestions:
            raise UserError(_(
                "По ИНН %s ничего не нашлось. Проверьте номер.", inn))
        if len(suggestions) > 1:
            _logger.info("DaData вернула %s записей по ИНН %s, берём первую",
                         len(suggestions), inn)
        return suggestions[0].get("data") or {}

    @api.model
    def _pmk_dadata_suggest(self, query, count=5):
        """Организации, похожие на название: [данные справочника, …] — как
        у _pmk_dadata_find, только списком. Ошибка связи — понятный отказ."""
        query = (query or "").strip()
        if len(query) < 3:
            return []
        api_key = self.env["ir.config_parameter"].sudo().get_param("pmk.dadata.api_key")
        if not api_key:
            raise UserError(_(
                "Не задан ключ DaData. Системный параметр pmk.dadata.api_key пуст."))
        try:
            response = requests.post(
                SUGGEST_URL,
                json={"query": query[:300], "count": count,
                      "locations_boost": [{"kladr_id": BOOST_KLADR}]},
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Authorization": "Token %s" % api_key,
                },
                timeout=TIMEOUT,
            )
        except requests.RequestException as exc:
            _logger.warning("DaData недоступна: %s", exc)
            raise UserError(_("Не удалось связаться со справочником: %s", exc))
        if response.status_code != 200:
            raise UserError(_("Справочник ответил ошибкой %s.", response.status_code))
        return [item.get("data") or {} for item in
                (response.json() or {}).get("suggestions") or []]

    @staticmethod
    def _pmk_status_label(status):
        return {
            "ACTIVE": "Действующая",
            "LIQUIDATING": "В стадии ликвидации",
            "LIQUIDATED": "Ликвидирована",
            "REORGANIZING": "В стадии реорганизации",
            "BANKRUPT": "Банкротство",
        }.get(status, status or "")

    def _pmk_notify(self, kind, title, message):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"type": kind, "title": title, "message": message, "sticky": False},
        }
