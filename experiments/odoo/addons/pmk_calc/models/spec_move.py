# -*- coding: utf-8 -*-
"""Изделия «Металлоизделий» — в доборку или вентзонты расчёта (Антон 13.10.2026).

В расчёте по счёту из МоегоСклада доборки и зонты приходят строками изделий.
Инженер отмечает строки переключателем «Перенести» и жмёт «В доборки» / «В
вентзонты»: строка уходит в калькулятор этого расчёта (категория включается,
черновик заводится) с названием, количеством и ценой клиента. Из названия
берутся длина планки («L=2000», «2000 мм»), размер шахты («500х1000») и цвет
(«RAL 8017»). Чего нет в названии — подставляется и пишется в историю расчёта.
Обратно — «Вернуть в металлоизделия» на строке доборки или зонта.

Перетаскивание мышкой не делали: вкладки калькуляторов скрыты, пока открыта
«Металлоизделия», и тащить пришлось бы на заголовок вкладки.
"""
import re

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.pmk_calc.tools import dobor_cut as C

DOBOR_RX = r"отлив|планк|добор|капельн|карни[зц]|колпак|отбойн|сандрик|кон[её]к|ендов|нащельник|откос|парапет|примыкан|желоб|жёлоб|фартук"
VENT_RX = r"зонт|\bвш\b|дефлектор"
RAL_RX = re.compile(r"ral\s*-?\s*(\d{4})", re.I)
# «500х1000», «550мм x700мм»; у зонта из МоегоСклада — «Зонт 850мм x 1000мм (шахта: 550мм
# x700мм)»: в калькуляторе размер — шахты, его и берём, если он назван.
SIZE_PATTERN = r"(?<![\d.,])(\d{2,5})\s*(?:мм|mm)?\s*[хx×*]\s*(\d{2,5})(?!\d)\s*(?:мм|mm)?"
SIZE_RX = re.compile(SIZE_PATTERN, re.I)
SHAFT_MARK = r"\b(?:шахт[а-яё]*|вш)\b"
SHAFT_RX = re.compile(SHAFT_MARK + r"\s*:?\s*" + SIZE_PATTERN, re.I)
VENT_THICK_RX = re.compile(r"(?<![\d.,])(\d[.,]\d{1,2})\s*(?:мм|mm)?(?![\d.,])", re.I)
LEN_RX = re.compile(r"(?:\bl\s*=?\s*|длин\w*\s*)(\d{3,4})|(\d{3,4})\s*мм", re.I)


def move_hint(name):
    low = (name or "").lower()
    if re.search(VENT_RX, low):
        return "vent"
    if re.search(DOBOR_RX, low):
        return "dobor"
    return False


def parse_ral(name):
    m = RAL_RX.search(name or "")
    return m.group(1) if m else False


def parse_size(name):
    text = name or ""
    matches = list(SHAFT_RX.finditer(text))
    if not matches and not re.search(SHAFT_MARK, text, re.I):
        matches = list(SIZE_RX.finditer(text))
    return tuple(map(int, matches[0].groups())) if len(matches) == 1 else (0, 0)


def parse_length(name):
    text = name or ""
    for m in LEN_RX.finditer(text):
        # «Колпак шириной 300 мм» — 300 это ширина, не длина планки.
        if re.search(r"ширин\w*\s*$", text[:m.start()].lower()):
            continue
        value = int(m.group(1) or m.group(2))
        if value >= 200:
            return value
    return 0


class MetalSpecProductMove(models.Model):
    _inherit = "pmk.metal.spec.product"

    pmk_pick = fields.Boolean("Перенести", copy=False,
                              help="Отметить, чтобы перенести изделие в доборку или вентзонты расчёта.")
    pmk_move_hint = fields.Selection([("dobor", "→ доборка"), ("vent", "→ вентзонт")],
                                     "Подсказка", compute="_compute_pmk_move_hint")

    @api.depends("name")
    def _compute_pmk_move_hint(self):
        for product in self:
            product.pmk_move_hint = move_hint(product.name)

    def action_pmk_copy(self):
        """«Копировать» (значок в строке, Антон 13.10.2026): копия изделия со всеми
        деталями — сразу под исходной."""
        for product in self:
            after = product.spec_id.product_ids.filtered(lambda p, s=product: p.sequence > s.sequence)
            for other in after:
                other.sequence += 1
            product.copy({"spec_id": product.spec_id.id, "sequence": product.sequence + 1})
        return True

    def _pmk_price(self):
        """Цена клиенту за шт — поле моста (pmk_bridge), если он стоит."""
        self.ensure_one()
        return self["price_customer_unit"] if "price_customer_unit" in self._fields else 0.0


class MetalSpecMove(models.Model):
    _inherit = "pmk.metal.spec"

    pmk_pick_count = fields.Integer("Отмечено изделий", compute="_compute_pmk_pick_count")
    pmk_hint_count = fields.Integer("С подсказкой", compute="_compute_pmk_pick_count")
    pmk_product_count = fields.Integer("Изделий в списке", compute="_compute_pmk_pick_count")

    @api.depends("product_ids.pmk_pick", "product_ids.name")
    def _compute_pmk_pick_count(self):
        for spec in self:
            spec.pmk_pick_count = len(spec.product_ids.filtered("pmk_pick"))
            spec.pmk_hint_count = len(spec.product_ids.filtered("pmk_move_hint"))
            spec.pmk_product_count = len(spec.product_ids)

    def _pmk_picked(self):
        self.ensure_one()
        picked = self.product_ids.filtered("pmk_pick")
        if not picked:
            raise UserError("Отметьте изделия переключателем «Перенести».")
        return picked

    def _pmk_coating(self, name, notes):
        Coating = self.env["pmk.dobor.coating"]
        ral = parse_ral(name)
        coating = ral and Coating.search([("ral_code", "=", ral)], limit=1)
        if not coating and re.search(r"цинк|оцинк", (name or "").lower()):
            coating = Coating.search([("ral_code", "in", (False, "")), ("name", "ilike", "цинк")], limit=1)
        if not coating:
            coating = Coating.search([("ral_code", "=", "8017")], limit=1) or Coating.search([], limit=1)
            notes.append("%s — цвет %s (в названии не найден, проверьте)" % (name, coating.name))
        return coating

    def _pmk_vent_values(self, item, notes, *, require_coating=False):
        """Один разбор для быстрого ввода, предпросмотра и переноса."""
        name = item["name"]
        width, length = item.get("width"), item.get("shaft_length")
        if not width or not length:
            width, length = parse_size(name)
        if not width or not length:
            raise UserError(_("нет однозначного размера шахты — укажите, например, «шахта: 500×1000 мм»"))
        if not SHAFT_RX.search(name) and not item.get("width"):
            notes.append(_("Проверьте размер шахты: в названии она не подписана."))

        # Убираем обе пары размеров, чтобы длину не принять за номер RAL.
        rest = SIZE_RX.sub(" ", name).lower().replace("ё", "е")
        thickness_text = item.get("thickness_override")
        if thickness_text is not None and not re.fullmatch(r"\d[.,]\d{1,2}", str(thickness_text).strip()):
            raise UserError(_("Укажите толщину листа в мм, например 0,65."))
        thickness = VENT_THICK_RX.search(thickness_text if thickness_text is not None else rest)
        if thickness:
            thick = float(thickness.group(1).replace(",", "."))
            if thickness_text is None:
                rest = rest[:thickness.start()] + " " + rest[thickness.end():]
            Sheet = self.env["pmk.metal.sheet"]
            limits = [
                ("thickness_mm", ">=", thick - 0.001), ("thickness_mm", "<=", thick + 0.001),
            ]
            sheet = Sheet.search([("sheet_type", "=", "Оцинкованный"), *limits], limit=1)
            if not sheet:
                sheet = Sheet.search([("sheet_type", "=", "Окрашенный"), *limits], limit=1)
            if not sheet:
                raise UserError(_("лист толщиной %s мм не найден в справочнике", thickness.group(1)))
        else:
            Hood = self.env["pmk.vent.hood"]
            sheet = self.env["pmk.metal.sheet"].browse(Hood._default_sheet())
            if not sheet:
                raise UserError(_("не найден лист стандартной толщины 0,65 мм"))
            notes.append(_("Толщина не указана, выбран стандартный лист 0,65 мм."))
        coating = item.get("coating")
        if not coating and hasattr(self, "_pmk_entry_coating"):
            coating, _unused = self._pmk_entry_coating(rest)
        if not coating:
            if require_coating:
                raise UserError(_("нет цвета — допишите, например, «8017» или «цинк»"))
            coating = self._pmk_coating(name, notes)
        if not coating:
            raise UserError(_("выберите покрытие"))
        return {
            "width": min(width, length), "length": max(width, length), "qty": item["qty"],
            "price_unit": item["price"], "coating_id": coating.id,
            "sheet_id": sheet._pmk_for_coating(coating).id,
        }

    def _pmk_vent_preview_row(self, record, item, source, edit):
        """Подсказки разбора и проверенные значения для одного изделия."""
        name = item["name"]
        pairs = ["%s × %s" % match.groups() for match in SIZE_RX.finditer(name)]
        shaft = edit.get("shaft") if edit else None
        if shaft is None:
            parsed = (item.get("width"), item.get("shaft_length"))
            if not all(parsed):
                parsed = parse_size(name)
            shaft = "%s × %s" % parsed if all(parsed) else ""
        thickness = edit.get("thickness") if edit else None
        if thickness is None:
            rest = SIZE_RX.sub(" ", name)
            found = VENT_THICK_RX.search(rest)
            thickness = found.group(1) if found else ""
            if not thickness and source == "vent" and record.sheet_id:
                thickness = str(record.sheet_id.thickness_mm).replace(".", ",")
        coating = edit.get("coating") if edit else None
        if coating is None:
            coating = ("RAL %s" % parse_ral(name)) if parse_ral(name) else (
                "цинк" if re.search(r"цинк|оцинк", name, re.I) else "")
            if not coating and item.get("coating"):
                coating = item["coating"].name
            if not coating and hasattr(self, "_pmk_entry_coating"):
                try:
                    detected, _unused = self._pmk_entry_coating(name.lower())
                except UserError:
                    detected = False
                coating = detected.name if detected else ""
        row = {"id": record.id, "name": name, "qty": item["qty"], "price": item["price"],
               "shaft_input": shaft, "thickness_input": thickness, "coating_input": coating,
               "candidates": pairs}
        notes = []
        try:
            if source == "metal" and record.line_ids:
                raise UserError(_("У изделия уже есть детали — перенос невозможен."))
            if source == "dobor" and record.developed_width:
                raise UserError(_("У доборки уже нарисован профиль — перенос невозможен."))
            match = SIZE_RX.fullmatch(str(shaft).strip())
            if not match:
                raise UserError(_("Выберите размер шахты или введите его в мм."))
            if not thickness:
                raise UserError(_("Укажите толщину листа по счёту или чертежу."))
            if not coating:
                raise UserError(_("Укажите покрытие: RAL 8017 или цинк."))
            coating_rec = False
            ral = parse_ral(coating)
            Coating = self.env["pmk.dobor.coating"]
            if ral:
                coating_rec = Coating.search([("ral_code", "=", ral)], limit=1)
            elif re.fullmatch(r"\s*(?:цинк|оцинк\w*)\s*", coating, re.I):
                coating_rec = Coating.search([("ral_code", "in", (False, "")),
                                               ("name", "ilike", "цинк")], limit=1)
            elif hasattr(self, "_pmk_entry_coating"):
                coating_rec, _unused = self._pmk_entry_coating(coating.lower())
            if not coating_rec:
                raise UserError(_("Покрытие не найдено. Укажите RAL из справочника или цинк."))
            checked = {**item, "width": int(match.group(1)), "shaft_length": int(match.group(2)),
                       "thickness_override": str(thickness).strip(), "coating": coating_rec}
            vals = self._pmk_vent_values(checked, notes, require_coating=True)
        except UserError as error:
            row["error"] = str(error)
        else:
            sheet = self.env["pmk.metal.sheet"].browse(vals["sheet_id"])
            coating_rec = self.env["pmk.dobor.coating"].browse(vals["coating_id"])
            row.update(vals, thickness=sheet.thickness_mm, coating=coating_rec.name, notes=notes)
        return row

    def pmk_vent_move_preview(self, source, ids, edits=None):
        """Данные для подтверждения. Не создаёт заказ и не меняет счёт."""
        self.ensure_one()
        self.check_access("write")
        if source not in ("metal", "dobor"):
            raise UserError(_("Выберите позиции для переноса в вентзонты."))
        lines = self._pmk_lines(source)
        records = lines.browse(ids or []) & lines
        if not records or set(records.ids) != set(ids):
            raise UserError(_("Список позиций изменился. Обновите расчёт."))
        records.check_access("read")
        edits = edits or {}
        result = []
        for record, item in zip(records, self._pmk_items(source, records)):
            result.append(self._pmk_vent_preview_row(record, item, source, edits.get(str(record.id))))
        return result

    def _pmk_log_move(self, what, picked_names, notes):
        body = Markup("Перенесено в %s: %s.") % (what, ", ".join(picked_names))
        if notes:
            body += Markup("<br/>") + Markup("<br/>").join(escape(n) for n in notes)
        self.message_post(body=body, message_type="comment", subtype_xmlid="mail.mt_note")

    def action_pmk_pick_to_dobor(self):
        self.ensure_one()
        return self._pmk_move_dobor(self._pmk_picked())

    def action_pmk_pick_to_vent(self):
        self.ensure_one()
        return self._pmk_move_vent(self._pmk_picked())

    def action_pmk_pick_all(self):
        """«Выбрать всё» (Антон 13.10.2026): отметить все изделия «Перенести»."""
        self.product_ids.write({"pmk_pick": True})
        return True

    def action_pmk_pick_none(self):
        self.product_ids.write({"pmk_pick": False})
        return True

    # ------------------------------------------------------------ общее: строки списков
    # Список позиций расчёта: (поле строк, модель). Новый калькулятор — строка здесь,
    # ветки в _pmk_items / _pmk_put и пункт в меню «Перенести в» (static/src/js/pick_bar.js).
    PMK_SOURCES = {
        "metal": ("Конструкции", "pmk.metal.spec.product"),
        "dobor": ("Доборные элементы", "pmk.dobor.order.line"),
        "vent": ("Вентзонты", "pmk.vent.hood"),
    }

    def _pmk_lines(self, source):
        self.ensure_one()
        if source == "metal":
            return self.product_ids
        if source == "dobor":
            return self.dobor_order_ids.line_ids
        if source == "vent":
            return self.vent_order_ids.line_ids
        raise UserError("Неизвестный список: %s" % source)

    def _pmk_items(self, source, recs):
        """Строки списка → описания позиций для другого калькулятора."""
        items = []
        for rec in recs:
            if source == "metal":
                items.append({"name": rec.name, "qty": rec.qty or 1, "price": rec._pmk_price()})
            elif source == "dobor":
                items.append({"name": rec.title or rec.display_name, "qty": rec.qty or 1,
                              "price": rec.price_unit, "length": rec.plank_length,
                              "coating": rec.coating_id})
            else:
                name = rec.pmk_source_name or "Зонт %s×%s, %s" % (
                    rec.width or "?", rec.length or "?", rec.coating_id.name or "")
                items.append({"name": name.strip(", "), "qty": rec.qty or 1, "price": rec.price_unit,
                              "width": rec.width, "shaft_length": rec.length, "coating": rec.coating_id})
        return items

    def _pmk_put(self, target, items, notes, vent_rows=None):
        """Позиции — в калькулятор target этого расчёта (категория включается сама)."""
        self.ensure_one()
        if target == "metal":
            vals = []
            for it in items:
                v = {"name": it["name"][:250], "qty": it["qty"]}
                if "price_customer_unit" in self.env["pmk.metal.spec.product"]._fields:
                    v["price_customer_unit"] = it["price"]
                vals.append((0, 0, v))
            self.write({"product_ids": vals, "cat_metal": True})
            return "металлоизделия"
        if target == "dobor":
            if not self.cat_dobor:
                self.cat_dobor = True
            order = self.dobor_order_ids[:1]
            lines = []
            for it in items:
                length = it.get("length") or parse_length(it["name"])
                if not length:
                    length = C.MAX_LEN
                    notes.append("%s — длина не найдена, поставлено %d мм" % (it["name"], length))
                elif length > C.MAX_LEN:
                    notes.append("%s — длина %d больше %d (гильотина и гибка), поставлено %d" % (
                        it["name"], length, C.MAX_LEN, C.MAX_LEN))
                    length = C.MAX_LEN
                coating = it.get("coating") or (self._pmk_coating(it["name"], []) if (
                    parse_ral(it["name"]) or re.search(r"цинк", it["name"].lower())) else False)
                lines.append((0, 0, {"title": it["name"][:250], "plank_length": float(length),
                                     "qty": it["qty"], "price_unit": it["price"],
                                     "coating_id": coating.id if coating else False}))
            order.write({"line_ids": lines})
            notes.append("Профиль доборки — нарисовать в калькуляторе %s." % order.name)
            return "доборку %s" % order.name
        if target == "vent":
            lines = []
            for index, item in enumerate(items):
                row_notes = []
                vals = ({key: vent_rows[index][key] for key in
                         ("width", "length", "qty", "price_unit", "coating_id", "sheet_id")}
                        if vent_rows is not None else self._pmk_vent_values(item, row_notes))
                if "pmk_entry_text" in self.env["pmk.vent.hood"]._fields:
                    vals["pmk_entry_text"] = item["name"][:250]
                vals["pmk_source_name"] = item["name"][:250]
                lines.append((0, 0, vals))
                notes.extend("%s — %s" % (item["name"], note) for note in row_notes)
            if not self.cat_vent:
                self.cat_vent = True
            order = self.vent_order_ids[:1]
            order.write({"line_ids": lines})
            return "вентзонты %s" % order.name
        raise UserError("Неизвестный калькулятор: %s" % target)

    def pmk_bulk(self, source, action, target=None, ids=None, vent_preview=None):
        """Действие над отмеченными строками списка source (действия в заголовке колонки галочек, pick_bar.js):
        move (в target), copy, delete. ids — отмеченные строки; нет — по pmk_pick."""
        self.ensure_one()
        lines = self._pmk_lines(source)
        recs = lines.browse(ids or []) & lines if ids is not None else lines.filtered("pmk_pick")
        if not recs:
            raise UserError("Отметьте строки галочкой.")
        if action == "delete":
            recs.unlink()
        elif action == "copy":
            for rec in recs.sorted(lambda r: (r.sequence, r.id)):
                rec.action_pmk_copy()
        elif action == "move":
            if target == source or target not in self.PMK_SOURCES:
                raise UserError("Куда переносить?")
            if target == "vent":
                edits = ({str(row["id"]): {"shaft": row.get("shaft_input", ""),
                                          "thickness": row.get("thickness_input", ""),
                                          "coating": row.get("coating_input", "")}
                         for row in vent_preview} if vent_preview is not None else None)
                preview = self.pmk_vent_move_preview(source, recs.ids if ids is None else ids, edits)
                if vent_preview is not None and preview != vent_preview:
                    raise UserError(_("Позиции изменились. Откройте предпросмотр заново."))
                for row in preview:
                    if row.get("error"):
                        raise UserError("%s — %s" % (row["name"], row["error"]))
            notes = []
            names = [it["name"] for it in self._pmk_items(source, recs)]
            what = self._pmk_put(target, self._pmk_items(source, recs), notes,
                                 vent_rows=preview if target == "vent" else None)
            recs.unlink()
            self._pmk_log_move(what, names, notes)
        else:
            raise UserError("Неизвестное действие: %s" % action)
        self._pmk_lines(source).filtered("pmk_pick").write({"pmk_pick": False})
        return True

    def _pmk_move_dobor(self, picked):
        return self.pmk_bulk("metal", "move", "dobor", picked.ids)

    def _pmk_move_vent(self, picked):
        return self.pmk_bulk("metal", "move", "vent", picked.ids)


class LinePickCopy(models.AbstractModel):
    """Галочка «отмечено» и «Копировать» у строки доборки и зонта (13.10.2026)."""
    _name = "pmk.line.pick.mixin"
    _description = "Отметка и копирование строки калькулятора"

    pmk_pick = fields.Boolean("Отмечено", copy=False)

    def action_pmk_copy(self):
        """Копия строки — сразу под исходной, в том же калькуляторе."""
        for line in self:
            after = line.order_id.line_ids.filtered(lambda l, s=line: l.sequence > s.sequence)
            for other in after:
                other.sequence += 1
            line.copy({"order_id": line.order_id.id, "sequence": line.sequence + 1})
        return True

    def action_pmk_delete(self):
        self.unlink()
        return True

    def action_pmk_move_to(self, target_id, below=False):
        """№312 (Антон 23.10.2026): перетаскивание во вкладках доборки и зонтов расчёта (список только
        для чтения — ручка js/row_grip.js): строка встаёт над/под target_id своего калькулятора."""
        line = self[:1]
        if not line:
            return True
        lines = [l for l in line.order_id.line_ids.sorted(lambda l: (l.sequence, l.id)) if l != line]
        target = next((l for l in lines if l.id == target_id), None)
        if target is None:
            return True
        lines.insert(lines.index(target) + (1 if below else 0), line)
        for number, other in enumerate(lines, 1):
            if other.sequence != number * 10:
                other.sequence = number * 10
        return True

    # Стрелки ↑↓ (были на копии 23.10.2026 до ручки ⠿): методы оставлены, чтобы обновление базы,
    # где в сохранённой разметке ещё есть эти кнопки, проходило проверку видов.
    def _pmk_neighbor(self, step):
        line = self[:1]
        lines = line.order_id.line_ids.sorted(lambda l: (l.sequence, l.id)).ids if line else []
        j = lines.index(line.id) + step if line else -1
        return lines[j] if 0 <= j < len(lines) else False

    def action_pmk_move_up(self):
        other = self._pmk_neighbor(-1)
        return self.action_pmk_move_to(other, False) if other else True

    def action_pmk_move_down(self):
        other = self._pmk_neighbor(1)
        return self.action_pmk_move_to(other, True) if other else True


class DoborLineBack(models.Model):
    _name = "pmk.dobor.order.line"
    _inherit = ["pmk.dobor.order.line", "pmk.line.pick.mixin"]

    def action_pmk_back_to_metal(self):
        """Строка доборки — обратно изделием в «Конструкции» своего расчёта."""
        for line in self:
            spec = line.order_id.spec_id
            if not spec:
                raise UserError("Доборка не привязана к расчёту — возвращать некуда.")
            vals = {"name": line.title or line.display_name, "qty": line.qty or 1}
            if "price_customer_unit" in self.env["pmk.metal.spec.product"]._fields:
                vals["price_customer_unit"] = line.price_unit
            spec.write({"product_ids": [(0, 0, vals)], "cat_metal": True})
            line.unlink()
        return True


class VentLineBack(models.Model):
    _name = "pmk.vent.hood"
    _inherit = ["pmk.vent.hood", "pmk.line.pick.mixin"]

    def action_pmk_back_to_metal(self):
        for line in self:
            spec = line.order_id.spec_id
            if not spec:
                raise UserError("Заказ вентзонтов не привязан к расчёту — возвращать некуда.")
            name = line.pmk_source_name or "Зонт %s×%s, %s" % (
                line.width or "?", line.length or "?", line.coating_id.name or "")
            vals = {"name": name.strip(", "), "qty": line.qty or 1}
            if "price_customer_unit" in self.env["pmk.metal.spec.product"]._fields:
                vals["price_customer_unit"] = line.price_unit
            spec.write({"product_ids": [(0, 0, vals)], "cat_metal": True})
            line.unlink()
        return True
