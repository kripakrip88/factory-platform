# -*- coding: utf-8 -*-
"""Инструменты ассистента для действий (19.11.2026): найти письмо, прочитать его, файлы сделки,
и две карточки — «сделка из письма» и «расчёт „Конструкции“ по спецификации».

Всё правами спросившего: письма — те, что ему открыты в почте; сделка и файлы — его доступ.
Карточку выполняет человек (proposal.py → execute_proposal), сам ассистент ничего не создаёт.

Спецификация (Excel, PDF, скан) разбирается отдельным вызовом Claude: файл — теми же блоками,
что разбор почты (pmk_ai_mail/tools/parts.py), ответ — инструментом konstr со строками в записи
таблицы «Конструкции» (как вставка из Excel: № поз., наименование, длина, кол-во на изделие, марка).
"""
import base64
import json
import logging
import re
import time
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import html2plaintext

from odoo.addons.pmk_ai.tools import claude
from odoo.addons.pmk_ai_mail.tools import parts

_logger = logging.getLogger(__name__)

LETTERS_LIMIT = 15
BODY_CHARS = 6000
FILES_LIMIT = 30
KONSTR_TOKENS = 8000
DOBOR_TOKENS = 6000
VISION_TOKENS = 2500
PREVIEW_DETAILS = 12        # строк деталей в карточке; остальные — «… ещё N»
INN_RE = re.compile(r"^\d{10}(\d{2})?$")

ACTIONS_RULES = """

## Действия (карточки с подтверждением)
Создавать и менять сам ты НЕ можешь. Можешь подготовить карточку «Сделаю: …» инструментами
propose_deal (сделка и контрагент из письма), propose_konstr (расчёт «Конструкции» по спецификации
из файла чата, сделки или расчёта), propose_dobor (заказ и векторные эскизы доборных элементов
pmk.dobor.order по фото/чертежу/эскизу от руки) и propose_supplier_invoice (счёт поставщика по письму или файлу
из чата — сразу ставится на распознавание цен). Карточка показывается человеку с кнопкой «Выполнить» — пока он не
нажал, ничего не сделано: так и пиши («подготовил карточку — нажмите «Выполнить»»), не «создал».
- Письмо ищи find_letters (по отправителю — имя или адрес, по теме), читай read_letter. Открыто письмо
  в почте — оно в «Открыт документ», искать не нужно.
- ИНН клиента бери из письма или подписи (10 или 12 цифр); нет ИНН — контрагента не заводим, сделка
  будет с организацией текстом. Контактное лицо — человек из подписи.
- Если человек прикрепил файл или фото прямо в чат (раздел «Файлы, прикреплённые в чате»):
  • просит сделать эскизы / доборные элементы / отливы / парапеты / коньки — вызывай propose_dobor с attachment_id
    этого файла, передай в thickness_mm / coating / plank_length / hint всё, что человек написал в сообщении.
    Если открыт заказ доборки pmk.dobor.order — передай его id в dobor_order_id; если сделка — deal_id.
    Если в ответе propose_dobor есть вопросы (questions) или неясности (unclear) — обязательно перечисли и спроси
    человека в тексте ответа (а карточку можно будет выполнить сразу или уточнить и пересобрать).
  • просит заполнить спецификацию/конструкции — вызывай propose_konstr с attachment_id этого файла:
    – если в «Открыт документ» открыт расчёт pmk.metal.spec — передай его id в spec_id (дозаполнит его);
    – если открыта сделка crm.lead — передай её id в deal_id (создаст расчёт в сделке);
    – если ни расчёт, ни сделка не открыты — передай только attachment_id (создаст новый расчёт).
  • просто задаёт вопрос по содержимому файла или фото — прочитай его инструментом read_chat_file (он видит и фото!).
- Для расчёта из сделки без файла в чате: файлы сделки — deal_files, нужный файл — в propose_konstr.
  Один файл — одна карточка. Из нескольких файлов бери спецификацию («спецификация», «ведомость», «КМД»).
  Разбор файла не удался — так и скажи и предложи повторить; другой файл без спроса не подставляй.
- После карточки коротко скажи, что в ней и что проверить. Не повторяй её строки целиком.
"""

KONSTR_TOOL = {
    "name": "konstr",
    "description": "Спецификация → изделия и детали для таблицы «Конструкции».",
    "input_schema": {"type": "object", "properties": {
        "products": {"type": "array", "description": "Изделия (сборочные единицы, марки).", "items": {
            "type": "object", "properties": {
                "name": {"type": "string", "description": "Название изделия как в спецификации (марка, «МН 111-1», «Площадка ПО-1»)."},
                "qty": {"type": "integer", "description": "Сколько изделий, шт (нет — 1)."},
                "details": {"type": "array", "items": {"type": "object", "properties": {
                    "pos": {"type": "string", "description": "№ позиции детали."},
                    "name": {"type": "string", "description": "Наименование в записи таблицы: «Уголок 63х5», «Лист 10х60» "
                             "(толщина×ширина, длина отдельно), «Труба 57х3,5», «Швеллер 16П», «Двутавр 20Б1», "
                             "«Арматура А500С 12», «Болт М20х100». Не выдумывай размеров."},
                    "length_mm": {"type": "number", "description": "Длина детали, мм (у листа — длина пластины)."},
                    "qty": {"type": "integer", "description": "Кол-во на одно изделие, шт."},
                    "grade": {"type": "string", "description": "Марка стали как в спецификации (С345, Ст3, 09Г2С), если есть."},
                    "mass_kg": {"type": "number", "description": "Масса одной детали по спецификации, кг (для сверки; в расчёт не идёт)."}},
                    "required": ["name"]}}},
            "required": ["name", "details"]}},
        "unclear": {"type": "array", "items": {"type": "string"},
                    "description": "Строки, которые не удалось понять (с причиной) — не угадывай, перечисли здесь."},
        "note": {"type": "string", "description": "Коротко: что за спецификация, сколько изделий."}},
        "required": ["products"]},
}

KONSTR_SYSTEM = """Ты разбираешь спецификацию металлоконструкций завода в Хабаровске (КМД, ведомость деталей,
таблица заказчика) в строки таблицы «Конструкции» расчёта. Изделие — сборочная единица (марка), под ним
детали. Количество детали — на ОДНО изделие (если в спецификации «всего» — раздели на число изделий).
Длины и размеры — в мм. Наименования пиши коротко, как в прайсе: «Уголок 50х50х5», «Лист 10х60» + длина,
«Труба профильная 60х40х3», «Швеллер 16П», «Гайка М30», «Шайба М30». Без ГОСТов и марок в наименовании —
марка отдельным полем grade.
Фундаментные болты и шпильки (ГОСТ 24379.1, «шпилька 1.1М30х600») завод делает сам из круга: пиши
«Круг 30» (диаметр резьбы), длина — длина шпильки, марка — как в спецификации; это не «непонятное».
Ничего не выдумывай: непонятное — в unclear.
Ответь только вызовом инструмента konstr."""

DOBOR_TOOL = {
    "name": "dobor",
    "description": "Эскизы доборных элементов с фото/чертежа → список профилей с полками и углами для pmk.dobor.order.",
    "input_schema": {"type": "object", "properties": {
        "items": {"type": "array", "description": "Список доборных элементов с фото/чертежа.", "items": {
            "type": "object", "properties": {
                "title": {"type": "string", "description": "Название/маркировка элемента («Отлив», «Парапет П-1», «Планка 1»)."},
                "segs": {"type": "array", "description": "Последовательные полки сечения от одного края до другого.", "items": {
                    "type": "object", "properties": {
                        "len": {"type": "number", "description": "Длина полки, мм (> 0)."},
                        "dir": {"type": "number", "description": "Направление полки в градусах: 0=вправо, 90=вверх, 180=влево, -90=вниз, 45=вверх-вправо, 135=вверх-влево, -45=вниз-вправо, -135=вниз-влево."}},
                    "required": ["len", "dir"]}},
                "hem_left": {"type": "boolean", "description": "Есть завальцовка (подгиб 180°) на первом краю."},
                "hem_right": {"type": "boolean", "description": "Есть завальцовка (подгиб 180°) на последнем краю."},
                "hem_len": {"type": "number", "description": "Длина завальцовки, мм (обычно 10–15)."},
                "paint_side": {"type": "integer", "enum": [1, -1], "description": "Сторона окраски: 1 (слева от хода линии / верх) или -1 (справа / низ)."},
                "plank_length": {"type": "number", "description": "Длина планки, мм (если не указана — 2500)."},
                "qty": {"type": "integer", "description": "Количество планок, шт (если не указано — 1)."},
                "thickness_mm": {"type": "number", "description": "Толщина металла, мм (если указана на эскизе или в контексте)."},
                "coating": {"type": "string", "description": "Цвет/покрытие (RAL 9003, Цинк и т.п.), если указано."},
                "note": {"type": "string", "description": "Короткое примечание по позиции (если нужно)."}},
            "required": ["title", "segs"]}},
        "questions": {"type": "array", "items": {"type": "string"},
                      "description": "Конкретные уточняющие вопросы человеку: что не указано на фото (длина, кол-во, сторона окраски, неразборчивый размер или угол)."},
        "unclear": {"type": "array", "items": {"type": "string"},
                    "description": "Элементы или размеры, которые не удалось прочитать."},
        "note": {"type": "string", "description": "Краткое резюме по фото."}},
        "required": ["items"]},
}

DOBOR_SYSTEM = """Ты инженер-конструктор завода металлоконструкций ПМК Парк (Хабаровск).
Твоя задача — распознать с фотографии / скана / чертежа эскизы доборных элементов (отливы, парапеты, коньки,
нащельники, уголки, планки примыкания и т.д.) в точный векторный формат сечения (массив полок `segs`).

Система координат углов `dir` (в градусах, как в тригонометрии, но ось Y на экране идёт вверх):
- `0` = вправо (→)
- `90` = вверх (↑)
- `180` = влево (←)
- `-90` = вниз (↓)
- `45` = вверх-вправо (↗), `135` = вверх-влево (↖), `-45` = вниз-вправо (↘), `-135` = вниз-влево (↙)
- Любой наклонный угол (например, 30°, 120°, -60°) указывай точно по рисунку.

Правила:
1. Обходи каждый профиль последовательно от одного свободного края до другого, не пропуская ни одной полки.
2. Завальцовки (маленький подгиб края на 180°, обычно 10–15 мм) отмечай флагами `hem_left` / `hem_right` и `hem_len`,
   НЕ дублируя их отдельным коротким сегментом в `segs` (если это именно подгиб-завальцовка края).
3. Если на эскизе указана общая длина планки (например, L=2000 или L=2500 или в метрах «20 м.п.») и количество —
   переведи в `plank_length` (мм) и `qty` (шт). Если указаны только погонные метры (например 20 м) без длины планки —
   поставь `plank_length=2500`, `qty=ceil(20/2.5)` и обязательно добавь в `questions` уточнение про длину планки.
4. Ничего не выдумывай: если размер, угол, длина планки, количество или сторона окраски не видны / не указаны —
   честно запиши конкретный вопрос в `questions` (и при сомнении в размере — в `unclear`).
Ответь только вызовом инструмента dobor."""


class PmkAiChatActions(models.AbstractModel):
    _inherit = "pmk.ai.chat"

    # ─── подсказка и инструменты ────────────────────────────────────────
    def _system(self, context):
        blocks = super()._system(context)
        # Постоянный блок (с кэшем) — первый: правила действий дописываем к нему, а прежнее
        # «инструменты только читают — опиши, что нажать» заменяем: теперь есть карточки.
        text = blocks[0]["text"].replace(
            "Инструменты только читают: если нужно что-то создать или изменить — опиши, что нажать человеку.",
            "Инструменты читают; создать можно только карточкой (раздел «Действия»), иначе опиши, что нажать человеку.")
        blocks[0] = dict(blocks[0], text=text + ACTIONS_RULES)
        return blocks

    def _tools(self):
        return super()._tools() + [
            {"name": "find_letters",
             "description": "Найти письма в почте Odoo (что человеку открыто): по отправителю (имя или адрес) и/или "
                            "теме. Свежие первыми.",
             "input_schema": {"type": "object", "properties": {
                 "who": {"type": "string", "description": "Отправитель: «Лыкова», «alena@…»"},
                 "text": {"type": "string", "description": "Слова из темы или текста"},
                 "days": {"type": "integer", "minimum": 1, "maximum": 365, "description": "За сколько дней (по умолчанию 60)"}}}},
            {"name": "read_letter",
             "description": "Письмо целиком: от кого, кому, тема, текст, вложения, привязанная сделка.",
             "input_schema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
            {"name": "deal_files",
             "description": "Файлы сделки (вложения писем в сделке и прикреплённые): id, имя, размер.",
             "input_schema": {"type": "object", "properties": {"deal_id": {"type": "integer"}}, "required": ["deal_id"]}},
            {"name": "read_chat_file",
             "description": "Прочитать файл или просмотреть фото/скан, прикреплённый в чат (Excel, Word, CSV, PDF, JPG, PNG), по его id.",
             "input_schema": {"type": "object", "properties": {
                 "attachment_id": {"type": "integer"},
                 "question": {"type": "string", "description": "Опционально: что именно посмотреть на фото/в файле"}},
                              "required": ["attachment_id"]}},
            {"name": "propose_deal",
             "description": "Карточка «завести сделку из письма»: контрагент (по ИНН — из справочника, или найденный в "
                            "базе), контактное лицо, сделка, письмо с файлами — в сделку. Выполняет человек.",
             "input_schema": {"type": "object", "properties": {
                 "letter_id": {"type": "integer"},
                 "title": {"type": "string", "description": "Название сделки: что и сколько («Закладные МН 111-1, 240 шт»)"},
                 "inn": {"type": "string", "description": "ИНН клиента из письма/подписи, если есть"},
                 "company": {"type": "string", "description": "Организация из письма, если ИНН нет"},
                 "contact": {"type": "string", "description": "Контактное лицо (ФИО)"},
                 "phone": {"type": "string"}},
                 "required": ["letter_id", "title"]}},
            {"name": "propose_konstr",
             "description": "Карточка «заполнить „Конструкции“ по спецификации» (Excel, PDF, скан, фото): "
                            "дозаполняет открытый расчёт (spec_id), создаёт новый в сделке (deal_id) или новый "
                            "отдельный расчёт. Выполняет человек.",
             "input_schema": {"type": "object", "properties": {
                 "attachment_id": {"type": "integer", "description": "id файла из чата или из deal_files"},
                 "spec_id": {"type": "integer", "description": "id открытого расчёта pmk.metal.spec (если заполняем существующий)"},
                 "deal_id": {"type": "integer", "description": "id сделки crm.lead (если создаём новый расчёт в сделке)"},
                 "hint": {"type": "string", "description": "Уточнение человека: какие листы/изделия/кол-во брать"}},
                 "required": ["attachment_id"]}},
            {"name": "propose_dobor",
             "description": "Карточка «создать заказ и векторные эскизы доборных элементов (pmk.dobor.order)» "
                            "по фото/чертежу/эскизу от руки из чата. Дозаполняет открытый заказ доборки "
                            "(dobor_order_id) или создаёт новый (привяжет к сделке, если передан deal_id). "
                            "Выполняет человек кнопкой «Выполнить».",
             "input_schema": {"type": "object", "properties": {
                 "attachment_id": {"type": "integer", "description": "id фото/файла из чата или из deal_files"},
                 "dobor_order_id": {"type": "integer", "description": "id открытого заказа pmk.dobor.order (если дополняем его)"},
                 "deal_id": {"type": "integer", "description": "id сделки crm.lead (если привязываем к сделке)"},
                 "thickness_mm": {"type": "number", "description": "Толщина металла из сообщения человека, мм (напр. 0.65)"},
                 "coating": {"type": "string", "description": "Цвет/покрытие из сообщения человека (напр. «RAL 9003», «Цинк»)"},
                 "plank_length": {"type": "number", "description": "Длина планки из сообщения, мм (напр. 2500)"},
                 "hint": {"type": "string", "description": "Прочие уточнения человека"}},
                 "required": ["attachment_id"]}},
            {"name": "propose_supplier_invoice",
             "description": "Карточка «создать и распознать счёт поставщика (pmk.supplier.invoice)» по письму из "
                            "почты (letter_id) или по файлу, прикреплённому в чат (attachment_id). После нажатия "
                            "«Выполнить» документ создаётся и сразу распознаётся фоновым ассистентом.",
             "input_schema": {"type": "object", "properties": {
                 "letter_id": {"type": "integer", "description": "id письма из find_letters (если счёт во вложении письма)"},
                 "attachment_id": {"type": "integer", "description": "id файла из чата (если счёт прикрепили в чат)"}}}},
        ]

    def _run_tool(self, name, args):
        handlers = {"find_letters": self._tool_letters, "read_letter": self._tool_read_letter,
                    "deal_files": self._tool_deal_files, "read_chat_file": self._tool_read_chat_file,
                    "propose_deal": self._tool_propose_deal, "propose_konstr": self._tool_propose_konstr,
                    "propose_dobor": self._tool_propose_dobor,
                    "propose_supplier_invoice": self._tool_propose_supplier_invoice}
        if name not in handlers:
            return super()._run_tool(name, args)
        try:
            return handlers[name](args or {})
        except AccessError:
            return {"ошибка": "нет доступа"}
        except UserError as exc:
            return {"ошибка": str(exc)}
        except Exception as exc:  # noqa: BLE001 — инструмент не должен ронять ответ
            _logger.warning("pmk_ai_actions: инструмент %s упал: %s", name, exc)
            return {"ошибка": "инструмент не сработал: %s" % exc.__class__.__name__}

    # ─── письма ─────────────────────────────────────────────────────────
    def _letter(self, letter_id):
        msg = self.env["mail.client.message"].browse(int(letter_id or 0)).exists()
        if not msg:
            raise UserError(_("Письмо не найдено."))
        msg.check_access("read")
        return msg

    def _letter_row(self, msg):
        return {"id": msg.id, "дата": fields.Datetime.to_string(msg.date) if msg.date else "",
                "от": msg.email_from or "", "тема": msg.subject or "",
                "файлы": msg._pmk_name_list()[:10] if hasattr(msg, "_pmk_name_list") else [],
                "сделка": {"model": "crm.lead", "id": msg.pmk_lead_id.id, "название": msg.pmk_lead_id.display_name}
                if msg.pmk_lead_id else "нет"}

    def _tool_letters(self, args):
        who, text = (args.get("who") or "").strip(), (args.get("text") or "").strip()
        days = int(args.get("days") or 60)
        domain = [("date", ">=", fields.Datetime.now() - timedelta(days=days))]
        if who:
            domain += [("email_from", "ilike", who)]
        if text:
            domain += ["|", ("subject", "ilike", text), ("preview", "ilike", text)]
        found = self.env["mail.client.message"].search(domain, order="date desc, id desc", limit=LETTERS_LIMIT)
        if not found:
            return {"результат": "писем не найдено (или ящик вам не открыт)"}
        return {"писем": len(found), "письма": [self._letter_row(m) for m in found]}

    def _tool_read_letter(self, args):
        msg = self._letter(args.get("id"))
        if msg.body_state != "fetched":
            try:
                msg._fetch_body()
            except Exception as exc:  # noqa: BLE001 — нет текста — хотя бы шапка
                _logger.info("pmk_ai_actions: тело письма %s: %s", msg.id, exc)
        body = html2plaintext(msg._display_body() or msg.body_html or "")
        row = self._letter_row(msg)
        row.update({"кому": msg.email_to or "", "текст": body[:BODY_CHARS] + ("…" if len(body) > BODY_CHARS else "")})
        return row

    # ─── файлы сделки и чата ────────────────────────────────────────────
    def _deal(self, deal_id):
        deal = self.env["crm.lead"].browse(int(deal_id or 0)).exists()
        if not deal:
            raise UserError(_("Сделка не найдена."))
        deal.check_access("read")
        return deal

    def _spec(self, spec_id):
        spec = self.env["pmk.metal.spec"].browse(int(spec_id or 0)).exists()
        if not spec:
            raise UserError(_("Расчёт не найден."))
        spec.check_access("read")
        return spec

    def _accessible_attachment(self, attachment_id, deal=None, spec=None):
        """Файл из чата пользователя, из сделки или из расчёта — с проверкой прав."""
        att = self.env["ir.attachment"].sudo().browse(int(attachment_id or 0)).exists()
        if not att:
            raise UserError(_("Файл не найден."))
        if att.res_model == "pmk.ai.request":
            req = self.env["pmk.ai.request"].sudo().browse(att.res_id).exists()
            if not req or req.user_id != self.env.user:
                raise AccessError(_("Нет доступа к файлу."))
            return att
        if att.res_model == "crm.lead":
            if deal and att.res_id != deal.id:
                raise UserError(_("Это не файл этой сделки — возьми id из deal_files."))
            self._deal(att.res_id)
            return att
        if att.res_model == "pmk.metal.spec":
            if spec and att.res_id != spec.id:
                raise UserError(_("Это не файл этого расчёта."))
            self._spec(att.res_id)
            return att
        att_user = self.env["ir.attachment"].browse(att.id)
        att_user.check_access("read")
        return att

    def _tool_read_chat_file(self, args):
        att = self._accessible_attachment(args.get("attachment_id"))
        blob = base64.b64decode(att.datas or b"")
        if not blob:
            return {"ошибка": "файл пустой"}
        blocks, notes = parts.build([(att.name or "file", blob)])
        texts = [b.get("text") or "" for b in blocks if b.get("type") == "text" and b.get("text")]
        has_visual = any(b.get("type") in ("image", "document") for b in blocks)
        if texts:
            joined = "\n\n".join(texts)
            return {"файл": att.name, "примечания": notes, "текст": joined[:15000] + ("…" if len(joined) > 15000 else "")}
        if has_visual:
            return self._vision_describe_file(att.name or "image", blocks, notes, args.get("question") or "")
        return {"файл": att.name, "ошибка": "не удалось прочитать файл: %s" % ("; ".join(notes) or att.name)}

    def _vision_describe_file(self, name, blocks, notes, question=""):
        """Прочитать изображение/скан через Claude Vision и вернуть текстовое описание в чат."""
        key = self._param("pmk_ai.api_key")
        if not key:
            return {"файл": name, "ошибка": "не задан ключ API ассистента"}
        model = self._param("pmk_ai.model") or claude.DEFAULT_MODEL
        ask = (
            f"Подробно и точно опиши содержимое файла «{name}»: все эскизы, размеры (мм), "
            f"углы, полки, подписи, таблицы, количества, толщину и цвет металла. "
            f"Ничего не выдумывай — отдельно укажи, что неразборчиво или не указано."
        )
        if question:
            ask += f"\nВопрос пользователя: {question}"
        payload = {
            "model": model,
            "max_tokens": VISION_TOKENS,
            "messages": [{"role": "user", "content": [{"type": "text", "text": ask}] + blocks}],
        }
        started = time.time()
        try:
            response, _sec = claude.messages(key, payload, base=self._param("pmk_ai.api_base") or None)
        except claude.ClaudeError as exc:
            return {"файл": name, "ошибка": str(exc)}
        text = "".join(
            b.get("text", "") for b in (response or {}).get("content") or [] if b.get("type") == "text"
        ).strip()
        usage = (response or {}).get("usage") or {}
        self.env["pmk.ai.usage"].sudo().create({
            "user_id": self.env.uid, "question": ("Фото в чате: %s" % name)[:200], "model": model, "calls": 1,
            "input_tokens": int(usage.get("input_tokens") or 0), "output_tokens": int(usage.get("output_tokens") or 0),
            "cost": self._cost(usage, model), "seconds": time.time() - started, "ok": bool(text),
            "answer": text[:4000], "screen": "Чтение фото в чате",
        })
        if not text:
            return {"файл": name, "ошибка": "модель не вернула описание изображения"}
        return {"файл": name, "примечания": notes, "описание_изображения": text}

    def _deal_attachments(self, deal):
        return self.env["ir.attachment"].search(
            [("res_model", "=", "crm.lead"), ("res_id", "=", deal.id)], order="id desc", limit=FILES_LIMIT)

    def _tool_deal_files(self, args):
        deal = self._deal(args.get("deal_id"))
        files = self._deal_attachments(deal)
        if not files:
            return {"результат": "у сделки нет файлов"}
        return {"сделка": deal.display_name, "файлы": [
            {"id": f.id, "имя": f.name, "КБ": round((f.file_size or 0) / 1024)} for f in files]}

    # ─── карточка: сделка из письма ─────────────────────────────────────
    def _tool_propose_deal(self, args):
        msg = self._letter(args.get("letter_id"))
        if msg.pmk_lead_id:
            return {"ошибка": "письмо уже в сделке %s — новую не заводим" % msg.pmk_lead_id.display_name,
                    "сделка": {"model": "crm.lead", "id": msg.pmk_lead_id.id}}
        title = (args.get("title") or msg.subject or "").strip()[:120]
        inn = re.sub(r"\D", "", args.get("inn") or "")
        company = (args.get("company") or "").strip()
        contact = (args.get("contact") or "").strip()
        lines, warn = [], ""
        payload = {"letter_id": msg.id, "title": title, "contact": contact, "phone": (args.get("phone") or "").strip()}
        if inn and not INN_RE.match(inn):
            warn = "ИНН «%s» не похож на ИНН — контрагента не завожу" % inn
            inn = ""
        partner = self.env["res.partner"]
        if inn:
            partner = partner.search([("vat", "=", inn), ("is_company", "=", True)], limit=1)
            if partner:
                payload["partner_id"] = partner.id
                lines.append(["Контрагент", "%s, ИНН %s — уже в базе" % (partner.display_name, inn)])
            else:
                try:
                    data = self.env["res.partner"]._pmk_dadata_find(inn)
                    values, _state = self.env["res.partner"]._pmk_dadata_values(data)
                    payload.update(inn=inn, company=values.get("name") or company)
                    lines.append(["Контрагент", "%s, ИНН %s — заведу новым (из справочника)" % (
                        values.get("name") or company or "?", inn)])
                except UserError as exc:
                    warn = "Справочник по ИНН %s: %s" % (inn, exc)
                    payload["company"] = company
                    lines.append(["Контрагент", "%s — текстом в сделке (справочник не ответил)" % (company or "?")])
        else:
            payload["company"] = company
            lines.append(["Контрагент", "%s — текстом в сделке, без карточки (нет ИНН)" % company if company
                          else "по адресу письма, как кнопка «Лид» в почте"])
        if contact:
            lines.append(["Контакт", ", ".join(x for x in (contact, msg.email_from or "", payload["phone"]) if x)])
        lines.append(["Сделка", title or _("по теме письма")])
        files = msg._pmk_name_list() if hasattr(msg, "_pmk_name_list") else []
        lines.append(["Письмо", "привяжу к сделке" + (", файлы (%d) — в сделку" % len(files) if files else "")])
        return self._new_proposal("deal", _("Сделка из письма «%s»") % (msg.subject or "")[:80], lines, payload, warn)

    @api.model
    def _do_deal(self, payload):
        msg = self._letter(payload.get("letter_id"))
        if msg.pmk_lead_id:
            raise UserError(_("Письмо уже в сделке %s.") % msg.pmk_lead_id.display_name)
        Partner = self.env["res.partner"]
        company = Partner.browse(int(payload.get("partner_id") or 0)).exists()
        if not company and payload.get("inn"):
            company = Partner.search([("vat", "=", payload["inn"]), ("is_company", "=", True)], limit=1)
            if not company:
                values, _state = Partner._pmk_dadata_values(Partner._pmk_dadata_find(payload["inn"]))
                values = {k: v for k, v in values.items() if v and k in Partner._fields}
                company = Partner.create(dict(values, is_company=True, vat=payload["inn"],
                                              name=values.get("name") or payload.get("company") or payload["inn"]))
        person = Partner
        if company and payload.get("contact"):
            from odoo.addons.pmk_mail_ui.tools import lead_text
            _sender, address = lead_text.split_sender(msg.email_from)
            person = company.child_ids.filtered(lambda p: address and (p.email or "").lower() == address.lower())[:1]
            if not person:
                person = Partner.create({"name": payload["contact"], "parent_id": company.id, "type": "contact",
                                         "email": address or False, "phone": payload.get("phone") or False})
        overrides = {"name": payload.get("title") or msg.subject}
        if company:
            overrides["partner_id"] = (person or company).id
        if payload.get("phone"):
            overrides["phone"] = payload["phone"]
        if payload.get("contact"):
            overrides["contact_name"] = payload["contact"]
        lead = msg._pmk_create_lead(overrides)
        vals = {"type": "opportunity"}
        if not company and payload.get("company") and not lead.partner_id:
            vals["partner_name"] = payload["company"][:120]
        lead.write(vals)
        if msg.pmk_lead_id != lead:
            msg.pmk_lead_id = lead.id
        lead.message_post(body=_("Сделку завёл ассистент по просьбе %s (карточка подтверждена).") % self.env.user.name,
                          message_type="comment", subtype_xmlid="mail.mt_note")
        return "crm.lead", lead.id, lead.display_name

    # ─── карточка: расчёт «Конструкции» по спецификации ──────────────────
    def _tool_propose_konstr(self, args):
        spec = self._spec(args.get("spec_id")) if args.get("spec_id") else False
        deal = self._deal(args.get("deal_id")) if (args.get("deal_id") and not spec) else False
        att = self._accessible_attachment(args.get("attachment_id"), deal=deal, spec=spec)
        blob = base64.b64decode(att.datas or b"")
        if not blob:
            return {"ошибка": "файл пустой"}
        # Сколько изделий — часто только в заявке («блоки Бб1 30 компл.»), в самой спецификации нет.
        ctx_bits = [(args.get("hint") or "").strip()]
        if spec:
            ctx_bits.append("расчёт: %s" % spec.display_name)
        elif deal:
            ctx_bits.append("сделка: %s" % deal.name)
        hint = "; ".join(x for x in ctx_bits if x)
        data = self._konstr_extract(att.name or "spec", blob, hint)
        if not (data.get("products") or []):
            data = self._konstr_extract(att.name or "spec", blob, hint)   # разовый сбой ответа — ещё раз
        products = [p for p in (data.get("products") or []) if (p.get("name") or "").strip()]
        if not products:
            return {"ошибка": "в файле не нашлось изделий и деталей", "не понял": data.get("unclear") or []}
        lines, shown, total = [], 0, 0
        if spec:
            lines.append(["Куда", "в открытый расчёт %s" % spec.display_name])
        elif deal:
            lines.append(["Куда", "новый расчёт в сделке %s" % deal.display_name])
        else:
            lines.append(["Куда", "новый расчёт КП"])
        for prod in products:
            details = prod.get("details") or prod.get("parts") or []
            prod["details"] = details
            total += len(details)
            lines.append([prod["name"][:60], "%s шт · деталей %d" % (int(prod.get("qty") or 1), len(details))])
            for det in details:
                if shown >= PREVIEW_DETAILS:
                    continue
                shown += 1
                bits = [det.get("name") or "?"]
                if det.get("length_mm"):
                    bits.append("L=%s" % _num(det["length_mm"]))
                bits.append("%s шт" % int(det.get("qty") or 1))
                if det.get("grade"):
                    bits.append(det["grade"])
                lines.append(["  " + (det.get("pos") or "·"), " · ".join(bits)])
        if total > shown:
            lines.append(["", "… ещё %d строк — все попадут в расчёт" % (total - shown)])
        unclear = data.get("unclear") or []
        warn = ("Не понял %d стр.: %s" % (len(unclear), "; ".join(unclear[:3]))) if unclear else ""
        payload = {"deal_id": deal.id if deal else False, "spec_id": spec.id if spec else False,
                   "attachment_id": att.id, "file": att.name, "products": products, "unclear": unclear}
        if spec:
            title = _("Заполнить «Конструкции» в %s по %s: изделий %d, строк %d") % (
                spec.display_name, att.name, len(products), total)
        else:
            title = _("Расчёт «Конструкции» по %s: изделий %d, строк %d") % (att.name, len(products), total)
        return self._new_proposal("konstr", title, lines, payload, warn)

    def _konstr_extract(self, name, blob, hint=""):
        """Файл → {products, unclear, note} отдельным вызовом Claude; расход — в pmk.ai.usage."""
        key = self._param("pmk_ai.api_key")
        if not key:
            raise UserError(_("Не задан ключ API ассистента."))
        blocks, notes = parts.build([(name, blob)])
        if not blocks:
            raise UserError(_("Файл не читается: %s") % ("; ".join(notes) or name))
        ask = "Спецификация из файла «%s» (%s). Разбери её в изделия и детали." % (name, "; ".join(notes))
        if hint:
            ask += ("\nКонтекст: %s. Количество изделий бери отсюда, если в файле его нет." % hint)
        model = self._param("pmk_ai.model") or claude.DEFAULT_MODEL
        payload = {"model": model, "max_tokens": KONSTR_TOKENS,
                   "system": [{"type": "text", "text": KONSTR_SYSTEM}],
                   "tools": [KONSTR_TOOL], "tool_choice": {"type": "auto"},
                   "messages": [{"role": "user", "content": [{"type": "text", "text": ask}] + blocks}]}
        started, data, error = time.time(), {}, ""
        try:
            response, _sec = claude.messages(key, payload, base=self._param("pmk_ai.api_base") or None)
        except claude.ClaudeError as exc:
            response, error = {}, str(exc)
        for block in (response or {}).get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == "konstr":
                data = block.get("input") or {}
        if not data:
            text = "".join(b.get("text", "") for b in (response or {}).get("content") or [] if b.get("type") == "text")
            found = re.search(r"\{.*\}", text, re.S)
            if found:
                try:
                    data = json.loads(found.group(0))
                except ValueError:
                    data = {}
        usage = (response or {}).get("usage") or {}
        self.env["pmk.ai.usage"].sudo().create({
            "user_id": self.env.uid, "question": ("Спецификация: %s" % name)[:200], "model": model, "calls": 1,
            "input_tokens": int(usage.get("input_tokens") or 0), "output_tokens": int(usage.get("output_tokens") or 0),
            "cost": self._cost(usage, model), "seconds": time.time() - started, "ok": bool(data) and not error,
            "answer": (error or json.dumps(data, ensure_ascii=False))[:4000], "screen": "Расчёт по спецификации"})
        if error:
            raise UserError(error)
        return data

    @api.model
    def _do_konstr(self, payload):
        spec_id = payload.get("spec_id")
        deal_id = payload.get("deal_id")
        if spec_id:
            spec = self._spec(spec_id)
            spec.check_access("write")
            action_verb = _("заполнил")
        elif deal_id:
            deal = self._deal(deal_id)
            deal.check_access("write")
            Spec = self.env["pmk.metal.spec"].with_context(**deal._pmk_spec_defaults())
            spec = Spec.create({})
            action_verb = _("создал")
        else:
            file_title = (payload.get("file") or "").rsplit(".", 1)[0][:120]
            vals = {"subject": file_title} if file_title and "subject" in self.env["pmk.metal.spec"]._fields else {}
            spec = self.env["pmk.metal.spec"].create(vals)
            action_verb = _("создал")
        Product = self.env["pmk.metal.spec.product"]
        base_seq = max(spec.product_ids.mapped("sequence") or [0])
        for number, prod in enumerate(payload.get("products") or [], 1):
            product = Product.create({"spec_id": spec.id, "name": (prod.get("name") or _("Изделие %d") % number)[:120],
                                      "qty": max(int(prod.get("qty") or 1), 1), "sequence": base_seq + number * 10})
            rows = []
            for det in prod.get("details") or []:
                name = (det.get("name") or "").strip()
                if not name:
                    continue
                rows.append({"pos": det.get("pos") or "", "name": name,
                             "length_mm": _num(det["length_mm"]) if det.get("length_mm") else "",
                             "qty": str(max(int(det.get("qty") or 1), 1)), "grade": det.get("grade") or ""})
            if rows:
                spec.konstr_insert_rows("p%d" % product.id, rows)
        # Если файл пришёл из чата — прикрепим копию к расчёту, чтобы исходник не потерялся.
        att_id = payload.get("attachment_id")
        if att_id:
            att = self.env["ir.attachment"].sudo().browse(int(att_id)).exists()
            if att and att.res_model == "pmk.ai.request" and att.datas:
                self.env["ir.attachment"].create({
                    "name": att.name, "type": "binary", "datas": att.datas,
                    "res_model": "pmk.metal.spec", "res_id": spec.id,
                })
        note = [_("Расчёт %s %s ассистент по файлу «%s» (карточка подтверждена %s).") % (
            spec.name, action_verb, payload.get("file") or "", self.env.user.name)]
        if payload.get("unclear"):
            note.append(_("Не понял: %s") % "; ".join(payload["unclear"][:10]))
        spec.message_post(body=Markup("<br/>").join(note), message_type="comment", subtype_xmlid="mail.mt_note")
        return "pmk.metal.spec", spec.id, spec.display_name

    # ─── карточка: счёт поставщика (из письма или файла чата) ───────────
    def _tool_propose_supplier_invoice(self, args):
        if "pmk.supplier.invoice" not in self.env:
            return {"ошибка": "модуль счетов поставщиков не установлен"}
        letter_id = args.get("letter_id")
        attachment_id = args.get("attachment_id")
        if not letter_id and not attachment_id:
            return {"ошибка": "нужен letter_id (письмо) или attachment_id (файл из чата)"}
        Inv = self.env["pmk.supplier.invoice"]
        Inv.check_access("create")
        lines, warn = [], ""
        if letter_id:
            msg = self._letter(letter_id)
            existing = Inv.sudo().search([("message_id", "=", msg.id)], limit=1)
            if existing:
                st_label = dict(existing._fields["state"]._description_selection(self.env)).get(existing.state, existing.state)
                if existing.state in ("review", "applied", "running", "queued"):
                    return {
                        "ошибка": "по этому письму уже есть счёт поставщика %s (%s)" % (existing.display_name, st_label),
                        "счёт": {"model": "pmk.supplier.invoice", "id": existing.id, "название": existing.display_name,
                                 "состояние": st_label},
                    }
                warn = "По письму уже есть %s (%s) — перезапущу его распознавание." % (existing.name, st_label)
            files = msg._pmk_name_list() if hasattr(msg, "_pmk_name_list") else []
            if not files:
                return {"ошибка": "в этом письме нет вложений со счётом"}
            lines.append(["Письмо", "«%s»" % (msg.subject or "")[:90]])
            lines.append(["От кого", (msg.email_from or "")[:90]])
            lines.append(["Файлы", ", ".join(files[:5])])
            lines.append(["Действие", "создать счёт поставщика и отправить на распознавание" if not existing
                          else "перезапустить распознавание %s" % existing.name])
            payload = {"letter_id": msg.id}
            title = _("Счёт поставщика по письму «%s»") % (msg.subject or files[0])[:80]
            return self._new_proposal("supplier_invoice", title, lines, payload, warn)
        att = self._accessible_attachment(attachment_id)
        if not att.datas:
            return {"ошибка": "файл пустой"}
        lines.append(["Файл", att.name or "счёт.pdf"])
        lines.append(["Действие", "создать счёт поставщика и отправить на распознавание"])
        payload = {"attachment_id": att.id, "file": att.name or "счёт.pdf"}
        title = _("Счёт поставщика по файлу «%s»") % (att.name or "счёт.pdf")[:80]
        return self._new_proposal("supplier_invoice", title, lines, payload, warn)

    @api.model
    def _do_supplier_invoice(self, payload):
        Inv = self.env["pmk.supplier.invoice"]
        Inv.check_access("create")
        if payload.get("letter_id"):
            msg = self._letter(payload["letter_id"])
            existing = Inv.sudo().search([("message_id", "=", msg.id)], limit=1)
            if existing:
                existing_user = Inv.browse(existing.id)
                existing_user.check_access("write")
                if existing_user.state in ("error", "draft", "skipped"):
                    existing_user.action_recognize()
                return "pmk.supplier.invoice", existing_user.id, existing_user.display_name
            inv = Inv.create({
                "message_id": msg.id,
                "subject": (msg.subject or "")[:250],
                "email_from": (msg.email_from or "")[:250],
                "state": "queued",
            })
            inv.message_post(
                body=_("Счёт поставщика создал ассистент по просьбе %s (карточка подтверждена) — поставлен на распознавание.")
                % self.env.user.name,
                message_type="comment", subtype_xmlid="mail.mt_note",
            )
            return "pmk.supplier.invoice", inv.id, inv.display_name
        att = self._accessible_attachment(payload.get("attachment_id"))
        if not att.datas:
            raise UserError(_("Файл пустой."))
        inv = Inv.create({
            "file": att.datas,
            "file_name": att.name or payload.get("file") or "счёт.pdf",
            "subject": (att.name or payload.get("file") or "")[:250],
            "state": "queued",
        })
        inv.message_post(
            body=_("Счёт поставщика создал ассистент из файла «%s» по просьбе %s — поставлен на распознавание.")
            % (inv.file_name, self.env.user.name),
            message_type="comment", subtype_xmlid="mail.mt_note",
        )
        return "pmk.supplier.invoice", inv.id, inv.display_name

    # ─── карточка: эскизы доборных элементов по фото/чертежу ─────────────
    def _dobor_order(self, order_id):
        order = self.env["pmk.dobor.order"].browse(int(order_id or 0)).exists()
        if not order:
            raise UserError(_("Заказ доборки не найден."))
        order.check_access("write")
        return order

    def _dobor_find_sheet(self, thickness_mm):
        Sheet = self.env["pmk.metal.sheet"].sudo()
        if thickness_mm:
            try:
                t = float(str(thickness_mm).replace(",", "."))
                rec = Sheet.search(
                    [("sheet_type", "=", "Оцинкованный"), ("thickness_mm", ">=", t - 0.03), ("thickness_mm", "<=", t + 0.03)],
                    limit=1,
                )
                if rec:
                    return rec
            except (TypeError, ValueError):
                pass
        return Sheet.search(
            [("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", 0.5)], limit=1
        ) or Sheet.search([("sheet_type", "=", "Оцинкованный")], limit=1)

    def _dobor_find_coating(self, text):
        Coating = self.env["pmk.dobor.coating"].sudo()
        src = (text or "").strip()
        if src:
            m = re.search(r"\b(\d{4})\b", src)
            if m:
                rec = Coating.search([("ral_code", "=", m.group(1))], limit=1)
                if rec:
                    return rec
            if "цинк" in src.lower() or "оц" in src.lower():
                rec = Coating.search([("name", "=ilike", "Цинк")], limit=1)
                if rec:
                    return rec
            rec = Coating.search([("name", "ilike", src)], limit=1)
            if rec:
                return rec
        return Coating.search([("name", "=ilike", "Цинк")], limit=1) or Coating.search([], limit=1)

    def _dobor_extract(self, name, blob, hint=""):
        """Фото/чертёж доборки → {items, questions, unclear, note} через Claude Vision."""
        key = self._param("pmk_ai.api_key")
        if not key:
            raise UserError(_("Не задан ключ API ассистента."))
        blocks, notes = parts.build([(name, blob)])
        if not blocks:
            raise UserError(_("Файл не читается: %s") % ("; ".join(notes) or name))
        ask = "Эскизы доборных элементов из файла «%s» (%s). Разбери каждый элемент в векторный профиль (полки и направления)." % (
            name, "; ".join(notes)
        )
        if hint:
            ask += "\nУточнения от пользователя: %s" % hint
        model = self._param("pmk_ai.model") or claude.DEFAULT_MODEL
        payload = {
            "model": model,
            "max_tokens": DOBOR_TOKENS,
            "system": [{"type": "text", "text": DOBOR_SYSTEM}],
            "tools": [DOBOR_TOOL],
            "tool_choice": {"type": "auto"},
            "messages": [{"role": "user", "content": [{"type": "text", "text": ask}] + blocks}],
        }
        started, data, error = time.time(), {}, ""
        try:
            response, _sec = claude.messages(key, payload, base=self._param("pmk_ai.api_base") or None)
        except claude.ClaudeError as exc:
            response, error = {}, str(exc)
        for block in (response or {}).get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == "dobor":
                data = block.get("input") or {}
        if not data:
            text = "".join(b.get("text", "") for b in (response or {}).get("content") or [] if b.get("type") == "text")
            found = re.search(r"\{.*\}", text, re.S)
            if found:
                try:
                    data = json.loads(found.group(0))
                except ValueError:
                    data = {}
        usage = (response or {}).get("usage") or {}
        self.env["pmk.ai.usage"].sudo().create({
            "user_id": self.env.uid, "question": ("Доборка по фото: %s" % name)[:200], "model": model, "calls": 1,
            "input_tokens": int(usage.get("input_tokens") or 0), "output_tokens": int(usage.get("output_tokens") or 0),
            "cost": self._cost(usage, model), "seconds": time.time() - started, "ok": bool(data) and not error,
            "answer": (error or json.dumps(data, ensure_ascii=False))[:4000], "screen": "Эскизы доборных элементов",
        })
        if error:
            raise UserError(error)
        return data

    def _tool_propose_dobor(self, args):
        dobor_order = self._dobor_order(args.get("dobor_order_id")) if args.get("dobor_order_id") else False
        deal = self._deal(args.get("deal_id")) if (args.get("deal_id") and not dobor_order) else False
        att = self._accessible_attachment(args.get("attachment_id"), deal=deal)
        blob = base64.b64decode(att.datas or b"")
        if not blob:
            return {"ошибка": "файл пустой"}

        hint_bits = []
        if args.get("thickness_mm"):
            hint_bits.append("толщина металла %s мм" % args["thickness_mm"])
        if args.get("coating"):
            hint_bits.append("цвет/покрытие %s" % args["coating"])
        if args.get("plank_length"):
            hint_bits.append("длина планки %s мм" % args["plank_length"])
        if args.get("hint"):
            hint_bits.append(str(args["hint"]).strip())
        hint = "; ".join(hint_bits)

        data = self._dobor_extract(att.name or "dobor.jpg", blob, hint)
        raw_items = [
            it for it in (data.get("items") or [])
            if (it.get("title") or "").strip() and (it.get("segs") or [])
        ]
        questions = data.get("questions") or []
        unclear = data.get("unclear") or []
        if not raw_items:
            return {
                "ошибка": "не удалось распознать эскизы доборных элементов на изображении",
                "вопросы": questions,
                "не понял": unclear,
            }

        def_thick = args.get("thickness_mm")
        def_coat = args.get("coating") or ""
        def_len = args.get("plank_length") or 2500

        clean_items = []
        lines = []
        if dobor_order:
            lines.append(["Куда", "в заказ доборки %s" % dobor_order.display_name])
        elif deal:
            lines.append(["Куда", "новый заказ доборки в сделке %s" % deal.display_name])
        else:
            lines.append(["Куда", "новый заказ доборных элементов"])
        if def_thick or def_coat:
            lines.append(["Металл / цвет", " · ".join(x for x in (
                ("%s мм" % _num(def_thick)) if def_thick else "",
                def_coat,
            ) if x)])

        for idx, it in enumerate(raw_items, start=1):
            segs = []
            for s in it.get("segs") or []:
                try:
                    slen = float(s.get("len") or 0)
                    sdir = float(s.get("dir") or 0)
                except (TypeError, ValueError):
                    continue
                if slen > 0:
                    segs.append({"len": round(slen, 1), "dir": round(sdir, 1)})
            if not segs:
                continue
            hem_l = bool(it.get("hem_left"))
            hem_r = bool(it.get("hem_right"))
            hem_len = float(it.get("hem_len") or 15) if (hem_l or hem_r) else 15.0
            dev = sum(s["len"] for s in segs) + (hem_len if hem_l else 0) + (hem_len if hem_r else 0)
            plen = float(it.get("plank_length") or def_len or 2500)
            qty = max(1, int(it.get("qty") or 1))
            clean_items.append({
                "title": (it.get("title") or ("Доборка %d" % idx))[:120],
                "segs": segs,
                "hem_left": hem_l,
                "hem_right": hem_r,
                "hem_len": hem_len,
                "paint_side": -1 if int(it.get("paint_side") or 1) == -1 else 1,
                "plank_length": plen,
                "qty": qty,
                "thickness_mm": it.get("thickness_mm") or def_thick,
                "coating": it.get("coating") or def_coat,
            })
            flanges_str = "+".join(_num(s["len"]) for s in segs)
            hem_tag = ""
            if hem_l or hem_r:
                hem_tag = " + зав."
            lines.append([
                clean_items[-1]["title"][:45],
                "%s%s = %s мм · L=%s · %d шт" % (flanges_str, hem_tag, _num(dev), _num(plen), qty),
            ])

        warn_bits = []
        if questions:
            warn_bits.append("Уточнить: %s" % "; ".join(questions[:3]))
        if unclear:
            warn_bits.append("Неясно: %s" % "; ".join(unclear[:2]))
        warn = " | ".join(warn_bits)

        payload = {
            "dobor_order_id": dobor_order.id if dobor_order else False,
            "deal_id": deal.id if deal else False,
            "attachment_id": att.id,
            "file": att.name or "dobor.jpg",
            "items": clean_items,
            "questions": questions,
            "unclear": unclear,
        }
        title = _("Эскизы доборных элементов по %s (%d поз.)") % (att.name or "фото", len(clean_items))
        res = self._new_proposal("dobor", title, lines, payload, warn)
        if questions:
            res["вопросы_пользователю"] = questions
        if unclear:
            res["не_понял"] = unclear
        return res

    @api.model
    def _do_dobor(self, payload):
        Order = self.env["pmk.dobor.order"]
        Line = self.env["pmk.dobor.order.line"]

        order = self._dobor_order(payload["dobor_order_id"]) if payload.get("dobor_order_id") else False
        if not order:
            order_vals = {}
            if payload.get("deal_id") and "lead_id" in Order._fields:
                order_vals["lead_id"] = int(payload["deal_id"])
            order = Order.create(order_vals)

        for seq, it in enumerate(payload.get("items") or [], start=1):
            sheet = self._dobor_find_sheet(it.get("thickness_mm"))
            coat = self._dobor_find_coating(it.get("coating"))
            paint_hex = (coat.hex_color if coat and coat.hex_color else "#b9c2cc")
            if paint_hex and not paint_hex.startswith("#"):
                paint_hex = "#" + paint_hex
            snapshot = {
                "start": {"x": 180, "y": 300},
                "segs": it.get("segs") or [],
                "hemLeft": bool(it.get("hem_left")),
                "hemRight": bool(it.get("hem_right")),
                "hemLeftDir": -1,
                "hemRightDir": -1,
                "hemLen": float(it.get("hem_len") or 15),
                "lock": False,
                "paintOn": True,
                "paintSide": -1 if int(it.get("paint_side") or 1) == -1 else 1,
                "paintHex": paint_hex,
            }
            Line.create({
                "order_id": order.id,
                "sequence": seq * 10,
                "title": (it.get("title") or ("Доборка %d" % seq))[:120],
                "sheet_id": sheet.id if sheet else False,
                "coating_id": coat.id if coat else False,
                "plank_length": float(it.get("plank_length") or 2500.0),
                "qty": max(1, int(it.get("qty") or 1)),
                "profile_snapshot_json": json.dumps(snapshot, ensure_ascii=False),
            })

        # Прикрепим исходное фото к заказу доборки, чтобы сверить эскизы с оригиналом
        att_id = payload.get("attachment_id")
        if att_id:
            att = self.env["ir.attachment"].sudo().browse(int(att_id)).exists()
            if att and att.datas:
                self.env["ir.attachment"].create({
                    "name": att.name or "dobor.jpg",
                    "datas": att.datas,
                    "mimetype": att.mimetype,
                    "res_model": "pmk.dobor.order",
                    "res_id": order.id,
                })

        if hasattr(order, "message_post"):
            order.message_post(
                body=_("Эскизы доборных элементов (%d поз.) по файлу «%s» собрал ассистент по просьбе %s.") % (
                    len(payload.get("items") or []), payload.get("file") or "фото", self.env.user.name,
                ),
                message_type="comment", subtype_xmlid="mail.mt_note",
            )
        return "pmk.dobor.order", order.id, order.display_name


def _num(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(value)) if value == int(value) else ("%g" % value).replace(".", ",")
