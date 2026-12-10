"""Сервер новой почты (pmk_mail_next).

Всё здесь работает ТОЛЬКО для экрана «Почта (новая)»: его запросы несут в
контексте pmk_mail_next=True (static/src/next_inbox.js, nextOrm). Старая
«Почта» (mail_client + pmk_mail_ui) получает ровно то же, что до модуля, —
лишних запросов и полей у неё нет. Когда новая станет основной, флаг уйдёт,
а правила переедут в основной модуль.

Что добавляем новому экрану:
  - строка списка и переписки: компания отправителя (pmk_company), чистое
    превью без цитаты и подписи (pmk_preview), номер и этап сделки у
    значка лида (pmk_lead.number / .stage);
  - письмо: сделка переписки (pmk_lead) для ссылки над письмом; НАША
    подпись под «▸ Подпись» (клиента — всегда на виду); повтор цитаты Outlook в ответе с файлом свёрнут;
    широкие таблицы письма прокручиваются вбок, а не обрезаются.
"""
from odoo import _, api, models

from ..tools import blank_lines, preview, quote_fold, signature_fold

# Дополнение к оформлению листа pmk_mail_ui (_FRAME_HEAD): ставится перед
# ним же, в начало документа рамки. Таблица шире листа — прокрутка у самой
# таблицы (display:block), а не обрезка: рамку по ширине не растянуть.
_NEXT_HEAD = (
    "<style>"
    "details.pmk-signature{margin:8px 0}"
    "details.pmk-signature>summary{color:#4b535c;cursor:pointer;font-size:12px;"
    "font-weight:600;width:fit-content;user-select:none}"
    "details.pmk-signature[open]>summary{margin-bottom:6px}"
    # «··· Показать цитату» вместо голого «···» (прототип 07.12): подпись —
    # псевдоэлементом, свёртку и её правила (tools/quote_fold.py) не трогаем.
    "details.pmk-quote>summary::after{content:'Показать цитату';margin-left:6px;"
    "font-weight:500;letter-spacing:0}"
    "details.pmk-quote[open]>summary::after{content:'Скрыть цитату'}"
    # Поля листа сверху и снизу — тоньше: поля даёт карточка письма (осмотр
    # 07.12). Пустые строки самого письма не трогаем: CSS не отличит
    # <div><br></div> от <div>текст<br></div> — сжали бы и строки с текстом.
    "body{margin-top:4px!important;margin-bottom:4px!important}"
    "table{max-width:100%}"
    "body>table,body>div>table,body>div>div>table{display:block;overflow-x:auto}"
    "</style>"
)


class MailClientMessage(models.Model):
    _inherit = "mail.client.message"

    def _pmk_next(self):
        return bool(self.env.context.get("pmk_mail_next"))

    # ------------------------------------------------------------------
    # строки списка и переписки
    # ------------------------------------------------------------------
    def _to_list_payload(self):
        rows = super()._to_list_payload()
        if not self._pmk_next() or not self:
            return rows
        # Одним запросом на страницу: компании видимых строк (Кодекс).
        companies = self.partner_id.commercial_partner_id._filtered_access("read")
        names = {company.id: company.name for company in companies if company.is_company}
        for message, row in zip(self, rows):
            row["pmk_company"] = "" if row.get("is_outgoing") else names.get(
                message.partner_id.commercial_partner_id.id, "")
            row["pmk_preview"] = preview.clean_preview(row.get("preview"))
        return rows

    @api.model
    def _pmk_lead_badge(self, lead):
        badge = super()._pmk_lead_badge(lead)
        if self._pmk_next():
            badge["number"] = lead.pmk_number if "pmk_number" in lead._fields else False
            badge["stage"] = lead.stage_id.name or ""
        return badge

    # ------------------------------------------------------------------
    # письмо
    # ------------------------------------------------------------------
    def _block_remote_assets(self, html):
        # В новой почте внешние изображения не блокируем (Антон 10.12.2026:
        # жёлтая плашка блокировки только мешает работе). Безопасность HTML
        # сохраняем через _pmk_block_assets(..., allow_remote=True).
        if self._pmk_next() and hasattr(self, "_pmk_block_assets"):
            return self._pmk_block_assets(html, allow_remote=True)
        return super()._block_remote_assets(html)

    @api.model
    def get_message_detail(self, message_id):
        result = super().get_message_detail(message_id)
        if not self._pmk_next():
            return result
        # Доступ проверил super(). Сделка — та же, что у строки списка:
        # сделка письма или самая новая сделка его переписки.
        message = self.browse(message_id)
        result["has_blocked_images"] = False
        result["pmk_lead"] = message._pmk_thread_leads().get(message_id, False)
        result.update(message._pmk_next_head())
        if result.get("body"):
            result["body"] = "%s%s" % (_NEXT_HEAD, result["body"])
        return result

    def _pmk_next_head(self):
        """Шапка письма в стиле прототипа (согласован 07.12.2026):
        наше ли письмо, компания и должность отправителя, кто кому должен
        ответить в переписке (то же правило, что у плашки строки списка —
        _awaiting_by_thread модуля почты). Должность — только если она есть
        в карточке контакта (на 07.12 заполнена у 3 из 1281)."""
        self.ensure_one()
        ours = self._is_outgoing()
        company = function = ""
        partner = self.partner_id._filtered_access("read")
        if partner and not ours:
            commercial = partner.commercial_partner_id._filtered_access("read")
            if commercial.is_company:
                company = commercial.name or ""
            if partner != commercial:
                function = partner.function or ""
        awaiting = False
        if self.thread_key:
            members = self.search([
                ("account_id", "=", self.account_id.id),
                ("thread_key", "=", self.thread_key),
            ])
            awaiting = members._awaiting_by_thread().get(self.thread_key, False)
        return {
            "pmk_ours": ours,
            "pmk_company": company,
            "pmk_function": function,
            "pmk_awaiting": awaiting,
        }

    def _pmk_fold_quotes(self, body):
        """Новая почта: правила Кодекса поверх правил pmk_mail_ui.

        - ответ Outlook с приложенным документом: цитата свёрнута, даже если
          своего текста в письме нет (письмо = «файл + старая переписка»);
        - наша подпись — под «▸ Подпись», подпись клиента не трогаем.
        Глушилка картинок — как у pmk_mail_ui: после пересборки разметки ещё
        раз (см. pmk_mail_ui._pmk_fold_quotes)."""
        if not self._pmk_next():
            return super()._pmk_fold_quotes(body)
        self.ensure_one()
        has_document = any(
            not (part.content_type or "").lower().startswith("image/") and not part.pmk_inline
            for part in self.client_attachment_ids
        )
        folded, rule = quote_fold.fold_quotes(body, self.subject, has_document=has_document)
        # Сворачиваем только НАШУ подпись. Подпись клиента — его телефон и
        # должность, менеджеру они нужны на виду (Антон, 07.12.2026: «у
        # клиента не видно» — у Кодекса сворачивались и помеченные Gmail /
        # Outlook подписи клиентов, 97 писем на копии).
        shown = folded
        if self._is_outgoing():
            shown = signature_fold.fold_for_display(folded, _("Подпись"), outgoing=True)
        # Пустые строки письма подряд — одна, перед «складкой» и в конце —
        # ни одной (tools/blank_lines.py; осмотр 07.12).
        shown = blank_lines.squeeze(shown)
        if not rule and shown is folded and folded is body:
            return body
        if self.images_allowed:
            return self._pmk_block_assets(shown, allow_remote=True)
        return self._block_remote_assets(shown)
