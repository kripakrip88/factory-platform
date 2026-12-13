# -*- coding: utf-8 -*-
import json
import re
from datetime import datetime
from markupsafe import Markup, escape

from odoo import api, fields, models

from .tender_config import DFO_REGION_NAMES


def _clean_inn(raw):
    if not raw:
        return ""
    return re.sub(r"\D", "", str(raw))


def _safe_http_url(url):
    text = str(url or "").strip()
    if text.startswith(("https://", "http://")):
        return text
    return ""


def _parse_iso_dt(value):
    if not value:
        return False
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1]
    # Отрезаем часовой пояс и доли секунды для хранения в Odoo UTC Datetime
    text = re.sub(r"[+-]\d{2}:?\d{2}$", "", text)
    text = text.split(".")[0].replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return False


class PmkTender(models.Model):
    _name = "pmk.tender"
    _description = "Победитель тендера (ДФО)"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "published_at desc, id desc"
    _rec_name = "display_title"

    _law_reg_num_uniq = models.Constraint(
        "UNIQUE(law, reg_num)",
        "Контракт с таким реестровым номером по этому закону уже загружен.",
    )

    display_title = fields.Char(
        "Заголовок", compute="_compute_display_title", store=True,
    )
    reg_num = fields.Char("Реестровый № контракта", required=True, index=True)
    purchase_number = fields.Char("№ закупки (ЕИС)", index=True)
    law = fields.Selection(
        [
            ("44", "44-ФЗ"),
            ("223", "223-ФЗ"),
            ("615", "615-ПП"),
        ],
        string="Закон",
        required=True,
        index=True,
    )
    region_code = fields.Char("Код региона", index=True)
    region_name = fields.Char("Регион", index=True)
    published_at = fields.Datetime("Дата публикации", index=True)

    currency_id = fields.Many2one(
        "res.currency",
        string="Валюта",
        default=lambda self: self.env.ref("base.RUB", raise_if_not_found=False)
        or self.env.company.currency_id,
    )
    price = fields.Monetary("Сумма контракта", currency_field="currency_id", index=True)

    subject = fields.Text("Предмет контракта / закупки")
    subject_short = fields.Char("Предмет", compute="_compute_subject_short")
    okpd2_codes = fields.Char("ОКПД 2 / коды работ")

    customer_inn = fields.Char("ИНН заказчика", index=True)
    customer_name = fields.Char("Заказчик")

    winner_inn = fields.Char("ИНН победителя", index=True)
    winner_name = fields.Char("Победитель")
    winner_display = fields.Char("Победитель", compute="_compute_winner_display")
    # Авто-обогащение реквизитов и контактов из DaData + ЕИС (в предслое, без засорения res.partner)
    winner_kpp = fields.Char("КПП победителя")
    winner_ogrn = fields.Char("ОГРН / ОГРНИП")
    winner_address = fields.Char("Юридический адрес")
    winner_director = fields.Char("Руководитель")
    winner_status = fields.Char("Статус в ЕГРЮЛ")
    winner_okved = fields.Char("Основной ОКВЭД")
    winner_phones = fields.Char("Телефоны (ЕИС / Checko)")
    winner_emails = fields.Char("Email (ЕИС / Checko)")
    winner_website = fields.Char("Сайт (Checko)")
    dadata_enriched = fields.Boolean("Обогащено DaData", default=False)
    # Поля прозвона прямо в тендере до создания сделки и контрагента
    contact_name = fields.Char("Контактное лицо", tracking=True)
    contact_phone = fields.Char("Телефон для связи", tracking=True)
    contact_email = fields.Char("Email для связи", tracking=True)
    winner_partner_id = fields.Many2one(
        "res.partner",
        string="Контрагент в Odoo",
        index=True,
        tracking=True,
        help="Подбирается автоматически по ИНН (поле vat).",
    )
    is_existing_partner = fields.Boolean(
        "Уже наш контрагент",
        compute="_compute_is_existing_partner",
        store=True,
        index=True,
    )

    matched_keywords = fields.Char("Найденные ключевые слова", index=True)
    matched_in_docs = fields.Boolean("Найдено в ТЗ / сметах", default=False, index=True)
    match_snippets = fields.Text("Цитаты из документации")

    eis_url = fields.Char("Ссылка на ЕИС")
    doc_line_ids = fields.One2many(
        "pmk.tender.doc", "tender_id", string="Файлы документации",
    )

    state = fields.Selection(
        [
            ("new", "Новый"),
            ("review", "Прозвон"),
            ("negotiation", "Переговоры"),
            ("lead", "Создана сделка"),
            ("irrelevant", "Не целевой"),
        ],
        string="Статус",
        default="new",
        required=True,
        index=True,
        tracking=True,
    )
    lead_id = fields.Many2one("crm.lead", string="Сделка в CRM", readonly=True)
    note = fields.Text("Комментарий менеджера")

    @api.depends("law", "reg_num", "winner_name", "subject")
    def _compute_display_title(self):
        law_labels = {"44": "44-ФЗ", "223": "223-ФЗ", "615": "615-ПП"}
        for rec in self:
            prefix = law_labels.get(rec.law, rec.law or "")
            tail = (rec.winner_name or rec.subject or rec.reg_num or "")[:70]
            rec.display_title = f"[{prefix}] {rec.reg_num} — {tail}".strip()

    @api.depends("subject")
    def _compute_subject_short(self):
        for rec in self:
            text = re.sub(r"\s+", " ", (rec.subject or "")).strip()
            rec.subject_short = (text[:95] + "…") if len(text) > 95 else text

    @api.depends("winner_name", "winner_inn", "law")
    def _compute_winner_display(self):
        for rec in self:
            if rec.winner_name:
                rec.winner_display = rec.winner_name
            elif rec.law == "223":
                rec.winner_display = "Скрыт в ЕИС (223-ФЗ)"
            else:
                rec.winner_display = rec.winner_inn or "—"

    @api.depends("winner_partner_id")
    def _compute_is_existing_partner(self):
        for rec in self:
            rec.is_existing_partner = bool(rec.winner_partner_id)

    def action_open_eis(self):
        self.ensure_one()
        url = _safe_http_url(self.eis_url) or self._build_default_eis_url()
        if not url:
            return False
        return {
            "type": "ir.actions.act_url",
            "url": url,
            "target": "new",
        }

    def action_open_listorg(self):
        self.ensure_one()
        inn = _clean_inn(self.winner_inn)
        if not inn:
            return False
        return {
            "type": "ir.actions.act_url",
            "url": f"https://www.list-org.com/search?type=inn&val={inn}",
            "target": "new",
        }

    def _build_default_eis_url(self):
        self.ensure_one()
        if self.law == "44" and self.reg_num:
            return f"https://zakupki.gov.ru/epz/contract/contractCard/common-info.html?reestrNumber={self.reg_num}"
        if self.law == "223" and self.purchase_number:
            return f"https://zakupki.gov.ru/epz/order/notice/notice223/common-info.html?noticeInfoId={self.purchase_number}"
        if self.law == "615" and self.purchase_number:
            return f"https://zakupki.gov.ru/epz/order/notice/ea615/view/common-info.html?regNumber={self.purchase_number}"
        return ""

    def action_mark_review(self):
        self.write({"state": "review"})

    def action_mark_negotiation(self):
        self.write({"state": "negotiation"})

    def action_mark_irrelevant(self):
        self.write({"state": "irrelevant"})

    def _ensure_winner_partner(self):
        """Находит существующего контрагента по ИНН или создаёт нового с полными реквизитами DaData.
        Вызывается только при реальном переходе в сделку, чтобы не засорять справочник Контрагентов."""
        self.ensure_one()
        if self.winner_partner_id:
            return self.winner_partner_id

        inn = _clean_inn(self.winner_inn)
        Partner = self.env["res.partner"]
        if inn:
            existing_id = self._find_partner_by_inn(inn)
            if existing_id:
                existing = Partner.browse(existing_id)
                self.winner_partner_id = existing.id
                return existing

        phone = (self.contact_phone or "").strip() or (self.winner_phones or "").split(",")[0].strip()
        email = (self.contact_email or "").strip() or (self.winner_emails or "").split(",")[0].strip()
        comment_lines = [f"Создано из тендера {self.reg_num} ({self.region_name or ''})"]
        if self.winner_director:
            comment_lines.append(f"Руководитель: {self.winner_director}")
        if self.winner_okved:
            comment_lines.append(f"ОКВЭД: {self.winner_okved}")
        if self.contact_name:
            comment_lines.append(f"Контакт по тендеру: {self.contact_name}")

        partner_vals = {
            "name": self.winner_name or f"Поставщик ИНН {inn or self.reg_num}",
            "company_type": "company",
            "vat": inn or False,
            "phone": phone or False,
            "email": email or False,
            "website": _safe_http_url(self.winner_website) or False,
            "street": self.winner_address or False,
            "comment": "\n".join(comment_lines),
        }
        if "kpp" in Partner._fields and self.winner_kpp:
            partner_vals["kpp"] = self.winner_kpp
        if "ogrn" in Partner._fields and self.winner_ogrn:
            partner_vals["ogrn"] = self.winner_ogrn
        if "pmk_legal_address" in Partner._fields and self.winner_address:
            partner_vals["pmk_legal_address"] = self.winner_address
        if "pmk_dadata_status" in Partner._fields and self.winner_status:
            partner_vals["pmk_dadata_status"] = self.winner_status
        ru = self.env.ref("base.ru", raise_if_not_found=False)
        if ru:
            partner_vals["country_id"] = ru.id

        partner = Partner.create(partner_vals)
        self.winner_partner_id = partner.id
        return partner

    def action_create_partner(self):
        """Создаёт контрагента в res.partner по ИНН победителя, если ещё не привязан."""
        self.ensure_one()
        partner = self._ensure_winner_partner()
        return self._open_partner(partner)

    def _open_partner(self, partner):
        return {
            "type": "ir.actions.act_window",
            "res_model": "res.partner",
            "res_id": partner.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_create_lead(self):
        """Создаёт сделку в CRM (crm.lead) по победителю тендера."""
        self.ensure_one()
        if self.lead_id:
            return {
                "type": "ir.actions.act_window",
                "res_model": "crm.lead",
                "res_id": self.lead_id.id,
                "view_mode": "form",
                "target": "current",
            }

        if not self.winner_partner_id and (self.winner_inn or self.winner_name):
            self._ensure_winner_partner()

        law_label = dict(self._fields["law"].selection).get(self.law, self.law)
        eis_link = _safe_http_url(self.eis_url) or self._build_default_eis_url()
        html_parts = [
            f"<p><b>Закон:</b> {escape(law_label)}<br/>"
            f"<b>Регион:</b> {escape(self.region_name or self.region_code or '—')}<br/>"
            f"<b>Реестровый № контракта:</b> {escape(self.reg_num)}<br/>"
            f"<b>№ закупки:</b> {escape(self.purchase_number or '—')}<br/>"
            f"<b>Победитель:</b> {escape(self.winner_name or '—')} (ИНН: {escape(self.winner_inn or '—')})<br/>"
            f"<b>Заказчик:</b> {escape(self.customer_name or '—')} (ИНН: {escape(self.customer_inn or '—')})<br/>"
            f"<b>Найденные ключевые слова:</b> {escape(self.matched_keywords or '—')}</p>",
        ]
        if eis_link:
            html_parts.append(
                f'<p><b>Ссылка на ЕИС:</b> <a href="{escape(eis_link)}" target="_blank">{escape(eis_link)}</a></p>'
            )
        if self.subject:
            html_parts.append(f"<p><b>Предмет:</b><br/>{escape(self.subject).replace(chr(10), Markup('<br/>'))}</p>")
        if self.match_snippets:
            html_parts.append(
                f"<p><b>Фрагменты из ТЗ:</b><br/>{escape(self.match_snippets).replace(chr(10), Markup('<br/>'))}</p>"
            )

        lead_vals = {
            "name": f"Тендер {law_label}: {(self.winner_name or self.reg_num)[:80]}",
            "type": "opportunity",
            "partner_id": self.winner_partner_id.id or False,
            "expected_revenue": self.price or 0.0,
            "description": Markup("").join(Markup(p) for p in html_parts),
        }
        phone = (self.contact_phone or "").strip() or (self.winner_phones or "").split(",")[0].strip()
        email = (self.contact_email or "").strip() or (self.winner_emails or "").split(",")[0].strip()
        if phone:
            lead_vals["phone"] = phone
        if email:
            lead_vals["email_from"] = email
        if self.contact_name:
            lead_vals["contact_name"] = self.contact_name
        Lead = self.env["crm.lead"]
        if "pmk_source" in Lead._fields:
            allowed_keys = {k for k, _lbl in Lead._fields["pmk_source"].selection}
            if "tender" in allowed_keys:
                lead_vals["pmk_source"] = "tender"
        lead = Lead.create(lead_vals)
        self.write({"lead_id": lead.id, "state": "lead"})
        return {
            "type": "ir.actions.act_window",
            "res_model": "crm.lead",
            "res_id": lead.id,
            "view_mode": "form",
            "target": "current",
        }

    @api.model
    def _find_partner_by_inn(self, inn):
        inn = _clean_inn(inn)
        if not inn:
            return False
        Partner = self.env["res.partner"]
        domain = [("vat", "in", [inn, "RU" + inn])]
        if hasattr(Partner, "_pmk_own_partner_ids"):
            own_ids = list(Partner._pmk_own_partner_ids())
            if own_ids:
                domain.append(("id", "not in", own_ids))
        partner = Partner.search(domain + [("is_company", "=", True)], limit=1)
        if not partner:
            partner = Partner.search(domain, limit=1)
            if partner and partner.commercial_partner_id:
                partner = partner.commercial_partner_id
        return partner.id if partner else False

    @api.model
    def pmk_ingest_batch(self, payload):
        """Принимает пакет найденных тендеров от фонового воркера (POST /pmk_tenders/ingest)."""
        items = payload.get("items") or []
        created = 0
        updated = 0

        for item in items:
            law = str(item.get("law") or "").strip()
            reg_num = str(item.get("reg_num") or "").strip()
            if law not in ("44", "223", "615") or not reg_num:
                continue

            reg_code = str(item.get("region_code") or "").zfill(2) if item.get("region_code") else ""
            reg_name = item.get("region_name") or DFO_REGION_NAMES.get(reg_code, reg_code)
            winner_inn = _clean_inn(item.get("winner_inn"))
            partner_id = self._find_partner_by_inn(winner_inn)

            winner_phones = (item.get("winner_phones") or "").strip()
            winner_emails = (item.get("winner_emails") or "").strip()
            if item.get("enrich_only"):
                existing = self.search([("law", "=", law), ("reg_num", "=", reg_num)], limit=1)
                if not existing:
                    continue
                enrich_vals = {
                    "winner_kpp": item.get("winner_kpp") or existing.winner_kpp or False,
                    "winner_ogrn": item.get("winner_ogrn") or existing.winner_ogrn or False,
                    "winner_address": item.get("winner_address") or existing.winner_address or False,
                    "winner_director": item.get("winner_director") or existing.winner_director or False,
                    "winner_status": item.get("winner_status") or existing.winner_status or False,
                    "winner_okved": item.get("winner_okved") or existing.winner_okved or False,
                    "winner_phones": winner_phones or existing.winner_phones or False,
                    "winner_emails": winner_emails or existing.winner_emails or False,
                    "winner_website": _safe_http_url(item.get("winner_website")) or existing.winner_website or False,
                    "dadata_enriched": True,
                }
                if not existing.contact_phone and winner_phones:
                    enrich_vals["contact_phone"] = winner_phones.split(",")[0].strip()
                if not existing.contact_email and winner_emails:
                    enrich_vals["contact_email"] = winner_emails.split(",")[0].strip()
                if partner_id and not existing.winner_partner_id:
                    enrich_vals["winner_partner_id"] = partner_id
                existing.write(enrich_vals)
                updated += 1
                continue

            vals = {
                "purchase_number": item.get("purchase_number") or False,
                "region_code": reg_code or False,
                "region_name": reg_name or False,
                "published_at": _parse_iso_dt(item.get("published_at")),
                "price": float(item.get("price") or 0.0),
                "subject": item.get("subject") or False,
                "okpd2_codes": item.get("okpd2_codes") or False,
                "customer_inn": _clean_inn(item.get("customer_inn")) or False,
                "customer_name": item.get("customer_name") or False,
                "winner_inn": winner_inn or False,
                "winner_name": item.get("winner_name") or False,
                "winner_kpp": item.get("winner_kpp") or False,
                "winner_ogrn": item.get("winner_ogrn") or False,
                "winner_address": item.get("winner_address") or False,
                "winner_director": item.get("winner_director") or False,
                "winner_status": item.get("winner_status") or False,
                "winner_okved": item.get("winner_okved") or False,
                "winner_phones": winner_phones or False,
                "winner_emails": winner_emails or False,
                "winner_website": _safe_http_url(item.get("winner_website")) or False,
                "dadata_enriched": bool(item.get("dadata_enriched")),
                "matched_keywords": item.get("matched_keywords") or False,
                "matched_in_docs": bool(item.get("matched_in_docs")),
                "match_snippets": item.get("match_snippets") or False,
                "eis_url": item.get("eis_url") or False,
            }
            if partner_id:
                vals["winner_partner_id"] = partner_id

            existing = self.search([("law", "=", law), ("reg_num", "=", reg_num)], limit=1)
            if existing:
                # Не перетираем ручной выбор контрагента и заполненные контакты прозвона
                if existing.winner_partner_id:
                    vals.pop("winner_partner_id", None)
                if not existing.contact_phone and winner_phones:
                    vals["contact_phone"] = winner_phones.split(",")[0].strip()
                if not existing.contact_email and winner_emails:
                    vals["contact_email"] = winner_emails.split(",")[0].strip()
                existing.write(vals)
                tender = existing
                updated += 1
            else:
                if winner_phones:
                    vals["contact_phone"] = winner_phones.split(",")[0].strip()
                if winner_emails:
                    vals["contact_email"] = winner_emails.split(",")[0].strip()
                vals.update({"law": law, "reg_num": reg_num})
                tender = self.create(vals)
                created += 1

            docs = item.get("docs")
            if isinstance(docs, list) and docs:
                tender.doc_line_ids.unlink()
                doc_vals = []
                for d in docs[:30]:
                    doc_vals.append({
                        "tender_id": tender.id,
                        "file_name": (d.get("file_name") or "Документ")[:255],
                        "file_url": d.get("file_url") or False,
                        "matched_keywords": d.get("matched_keywords") or False,
                        "snippet": d.get("snippet") or False,
                        "parsed_ok": bool(d.get("parsed_ok")),
                    })
                self.env["pmk.tender.doc"].create(doc_vals)

        # Обновляем журнал синхронизации в настройках, если воркер передал статус
        sync_status = payload.get("sync_status")
        if sync_status:
            cfg_id = payload.get("config_id")
            Config = self.env["pmk.tender.config"]
            cfg = Config.browse(int(cfg_id)) if cfg_id else Config.search([("active", "=", True)], limit=1)
            if cfg.exists():
                cfg.write({
                    "sync_requested": False,
                    "last_sync_at": fields.Datetime.now(),
                    "last_sync_status": sync_status if sync_status in ("ok", "partial", "error") else "ok",
                    "last_sync_log": (payload.get("sync_log") or "")[:10000],
                })

        return {"ok": True, "created": created, "updated": updated}


class PmkTenderDoc(models.Model):
    _name = "pmk.tender.doc"
    _description = "Файл закупочной документации"
    _order = "matched_keywords desc, id asc"

    tender_id = fields.Many2one("pmk.tender", string="Тендер", required=True, ondelete="cascade", index=True)
    file_name = fields.Char("Файл", required=True)
    file_url = fields.Char("Ссылка ЕИС")
    parsed_ok = fields.Boolean("Прочитан", default=False)
    matched_keywords = fields.Char("Найденные слова")
    snippet = fields.Text("Фрагмент текста")

    def action_preview_file(self):
        self.ensure_one()
        if not self.file_url:
            return False
        return {
            "type": "ir.actions.client",
            "tag": "pmk_tender_doc_preview",
            "params": {
                "file_name": self.file_name or "Документ",
                "embed_url": f"/pmk_tenders/doc/{self.id}/preview?embed=1",
                "full_url": f"/pmk_tenders/doc/{self.id}/preview",
                "download_url": f"/pmk_tenders/doc/{self.id}/preview?download=1",
            },
        }

    def action_open_file(self):
        self.ensure_one()
        url = _safe_http_url(self.file_url)
        if not url:
            return False
        return {
            "type": "ir.actions.act_url",
            "url": url,
            "target": "new",
        }
