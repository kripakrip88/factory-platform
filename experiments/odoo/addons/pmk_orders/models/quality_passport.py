# -*- coding: utf-8 -*-
"""Реестр паспортов качества и документов о качестве (pmk.quality.passport).

Поддерживает две печатные формы по образцам ПМК Парк:
  1. «Документ о качестве стальных строительных конструкций» (ГОСТ 23118-2019; СП 53-101-98)
  2. «Паспорт изделия» (на винтовые сваи / металлоконструкции / закладные)

Умеет автоматически заполняться из Счёта покупателю, его Расчёта (pmk.metal.spec)
и привязанных сертификатов качества (pmk.metal.certificate), а также собирать
единый PDF-пакет (Паспорт + чертежи + сканы сертификатов) и редактируемый DOCX.
"""
from odoo import _, api, fields, models


_MONTHS_RU = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def _fmt_date_ru(dt):
    if not dt:
        return ""
    return f"{dt.day} {_MONTHS_RU[dt.month - 1]} {dt.year} г."


def _fmt_date_dot(dt):
    if not dt:
        return ""
    return dt.strftime("%d.%m.%Y")


class PmkQualityPassport(models.Model):
    _name = "pmk.quality.passport"
    _description = "Паспорт / документ о качестве"
    _order = "issue_date desc, id desc"

    name = fields.Char("Номер паспорта", required=True, copy=False, default="Новый", index=True)
    revision = fields.Integer("Версия", default=1, readonly=True, copy=False)
    revision_label = fields.Char("Редакция", compute="_compute_revision_label")
    doc_form = fields.Selection(
        [
            ("quality_doc", "Документ о качестве (ГОСТ 23118)"),
            ("passport", "Паспорт изделия (ГОСТ Р 2.601)"),
        ],
        string="Форма документа",
        default="quality_doc",
        required=True,
    )
    state = fields.Selection(
        [
            ("draft", "Черновик"),
            ("issued", "Выдан"),
        ],
        string="Статус",
        default="draft",
        required=True,
        index=True,
    )

    sale_order_id = fields.Many2one("sale.order", string="Счёт покупателю", index=True, ondelete="set null")
    org_id = fields.Many2one("pmk.org", string="Организация-изготовитель", index=True)
    partner_id = fields.Many2one("res.partner", string="Заказчик", index=True)
    object_name = fields.Char("Наименование объекта")

    issue_date = fields.Date("Дата выдачи / отгрузки", default=fields.Date.context_today, required=True, index=True)
    issue_date_display = fields.Char("Дата", compute="_compute_issue_date_display")
    date_start = fields.Date("Дата начала изготовления")
    date_end = fields.Date("Дата окончания изготовления")
    batch_number = fields.Char("Порядковый номер партии")

    product_title = fields.Char("Наименование изделий / конструкций")
    quality_grade = fields.Char("Марка качества", default="—")
    weight_one_kg = fields.Float("Масса 1 изделия, кг", digits=(12, 2))
    weight_total_kg = fields.Float("Общая масса партии, кг", digits=(12, 2))

    factory_address = fields.Char(
        "Адрес завода-изготовителя",
        default="ул. Строительная, дом 24, помещение I (1,28-30), г. Хабаровск, Хабаровский край, Россия, 680001",
    )
    kmd_info = fields.Char("Организация КМД", default="—")
    km_kmd_cipher = fields.Char("Шифр чертежей КМ / КМД", default="—")
    construction_group = fields.Char("Группа конструкций (ГОСТ 23118)", default="—")
    normative_docs = fields.Char("Нормативные документы", default="ГОСТ 23118-2019; СП 70.13330.2012")
    steel_grades_text = fields.Text("Марки стали и ГОСТы проката")
    fasteners_text = fields.Char("Болты, шайбы, гайки")
    welding_info = fields.Char(
        "Сварочные материалы",
        default="Сварочная проволока Св-08Г2С ГОСТ 2246-70; газ защитный CO2 / Ar+CO2",
    )
    weld_control_info = fields.Char(
        "Вид и объём контроля сварных швов",
        default="Визуально-измерительный контроль (ВИК) — 100%",
    )
    coating_info = fields.Char("Антикоррозийная защита / ЛКП", default="—")
    coating_thickness_um = fields.Char("Толщина ЛКП, мкм", default="—")
    otk_conclusion = fields.Text(
        "Заключение ОТК",
        default=(
            "Изготовленные стальные конструкции соответствуют требованиям проектной документации, "
            "ГОСТ 23118-2019, СП 70.13330.2012 и признаны годными к эксплуатации."
        ),
    )

    signer_position = fields.Char("Должность подписанта", default="Индивидуальный предприниматель")
    signer_name = fields.Char("ФИО подписанта")
    include_stamp = fields.Boolean("Ставить печать (если загружена)", default=True)

    line_ids = fields.One2many("pmk.quality.passport.line", "passport_id", string="Позиции паспорта")
    certificate_ids = fields.Many2many(
        "pmk.metal.certificate",
        "pmk_passport_cert_rel",
        "passport_id",
        "cert_id",
        string="Сертификаты качества на металл",
    )
    attachment_ids = fields.Many2many(
        "ir.attachment",
        "pmk_passport_attachment_rel",
        "passport_id",
        "attachment_id",
        string="Чертежи и приложения (PDF / фото)",
    )
    version_ids = fields.One2many("pmk.quality.passport.version", "passport_id", string="Архив версий")
    version_count = fields.Integer("Версий", compute="_compute_counts")
    cert_count = fields.Integer("Сертификатов", compute="_compute_counts")

    @api.depends("revision")
    def _compute_revision_label(self):
        for rec in self:
            rec.revision_label = f"ред. {rec.revision}" if (rec.revision or 1) > 1 else "ред. 1"

    @api.depends("issue_date")
    def _compute_issue_date_display(self):
        for rec in self:
            rec.issue_date_display = _fmt_date_dot(rec.issue_date)

    @api.depends("certificate_ids", "version_ids")
    def _compute_counts(self):
        for rec in self:
            rec.cert_count = len(rec.certificate_ids)
            rec.version_count = len(rec.version_ids)

    @api.model
    def _next_batch_number(self, sale_order_id, exclude_id=None):
        """Порядковый номер партии по счёту/заказу: 1 для первой отгрузки, 2 для второй и т.д."""
        if not sale_order_id:
            return "1"
        dom = [("sale_order_id", "=", sale_order_id)]
        if exclude_id:
            dom.append(("id", "!=", exclude_id))
        cnt = self.sudo().search_count(dom)
        return str(cnt + 1)

    @api.model
    def _order_production_dates(self, order):
        """Подтянуть дату запуска в производство и дату перехода в «Заказ готов» из Заказов в работе."""
        if not order:
            return (False, False)
        Task = self.env["project.task"].sudo()
        task = Task.search([
            ("pmk_sale_order_id", "=", order.id),
            ("pmk_is_order", "=", True),
        ], order="id desc", limit=1)

        d_start = False
        d_end = False
        if task:
            d_start = getattr(task, "pmk_prod_start_date", False) or False
            d_end = getattr(task, "pmk_ready_date", False) or False

            # Если спец-поля ещё пустые — поищем фактические переходы этапов в истории (mail.tracking.value)
            if not d_start or not d_end:
                try:
                    self.env.cr.execute("""
                        SELECT mm.date, LOWER(COALESCE(tv.new_value_char, ''))
                        FROM mail_tracking_value tv
                        JOIN mail_message mm ON mm.id = tv.mail_message_id
                        JOIN ir_model_fields f ON f.id = tv.field_id
                        WHERE mm.model = 'project.task'
                          AND mm.res_id = %s
                          AND f.name = 'stage_id'
                        ORDER BY mm.date ASC
                    """, (task.id,))
                    for dt_val, stage_txt in self.env.cr.fetchall():
                        if not dt_val:
                            continue
                        if not d_start and ("производств" in stage_txt or "в работе" in stage_txt):
                            d_start = fields.Date.to_date(dt_val)
                        if not d_end and ("готов" in stage_txt):
                            d_end = fields.Date.to_date(dt_val)
                except Exception:
                    pass

            if not d_start and getattr(task, "pmk_date_start", False):
                d_start = task.pmk_date_start
            if not d_end and task.stage_id and (
                task.stage_id.pmk_order_stage in ("ready", "shipped")
                or "готов" in (task.stage_id.name or "").lower()
            ):
                d_end = fields.Date.to_date(task.date_last_stage_update or task.write_date)

        if not d_start and order.date_order:
            d_start = fields.Date.to_date(order.date_order)
        return (d_start, d_end)

    @api.model_create_multi
    def create(self, vals_list):
        seq = self.env["ir.sequence"]
        for vals in vals_list:
            if not vals.get("name") or vals.get("name") == "Новый":
                vals["name"] = seq.next_by_code("pmk.quality.passport") or "ПС-0001"
            if not vals.get("batch_number"):
                vals["batch_number"] = self._next_batch_number(vals.get("sale_order_id"))
            if vals.get("sale_order_id") and (not vals.get("date_start") or not vals.get("date_end")):
                order = self.env["sale.order"].sudo().browse(vals["sale_order_id"]).exists()
                d_start, d_end = self._order_production_dates(order)
                if d_start and not vals.get("date_start"):
                    vals["date_start"] = d_start
                if d_end and not vals.get("date_end"):
                    vals["date_end"] = d_end
        return super().create(vals_list)

    @api.onchange("org_id")
    def _onchange_org_id(self):
        if self.org_id:
            if self.org_id.signer_position:
                self.signer_position = self.org_id.signer_position
            if self.org_id.signer_name:
                self.signer_name = self.org_id.signer_name

    @api.onchange("sale_order_id")
    def _onchange_sale_order_id(self):
        if self.sale_order_id:
            if not self.partner_id:
                self.partner_id = self.sale_order_id.partner_id
            if hasattr(self.sale_order_id, "pmk_org_id") and self.sale_order_id.pmk_org_id and not self.org_id:
                self.org_id = self.sale_order_id.pmk_org_id
                self._onchange_org_id()
            if hasattr(self.sale_order_id, "pmk_ms_object") and self.sale_order_id.pmk_ms_object and not self.object_name:
                self.object_name = self.sale_order_id.pmk_ms_object
            d_start, d_end = self._order_production_dates(self.sale_order_id)
            if d_start and not self.date_start:
                self.date_start = d_start
            if d_end and not self.date_end:
                self.date_end = d_end
            self.batch_number = self._next_batch_number(
                self.sale_order_id.id,
                exclude_id=self._origin.id if self._origin else None,
            )

    def _archive_current_version(self, note=""):
        """Сохранить снимок текущей редакции паспорта (JSON + замороженный PDF) в архив версий."""
        import base64
        import json
        import re
        from ..controllers.quality_passport import _build_pdf_bytes

        Version = self.env["pmk.quality.passport.version"].sudo()
        Attachment = self.env["ir.attachment"].sudo()
        for rec in self:
            existing = Version.search([
                ("passport_id", "=", rec.id),
                ("revision", "=", rec.revision or 1),
            ], limit=1)
            if existing:
                continue
            snap = {
                "name": rec.name,
                "revision": rec.revision or 1,
                "doc_form": rec.doc_form,
                "issue_date": str(rec.issue_date or ""),
                "partner": rec.partner_id.name if rec.partner_id else "",
                "object_name": rec.object_name or "",
                "product_title": rec.product_title or "",
                "weight_one_kg": rec.weight_one_kg,
                "weight_total_kg": rec.weight_total_kg,
                "steel_grades_text": rec.steel_grades_text or "",
                "lines": [
                    {
                        "kind": l.line_kind,
                        "name": l.name,
                        "qty": l.qty,
                        "uom": l.uom_name,
                        "weight_one_kg": l.weight_one_kg,
                        "weight_total_kg": l.weight_total_kg,
                        "steel_grade": l.steel_grade or "",
                        "gost": l.gost or "",
                        "cert_status": l.cert_status,
                        "cert_info": l.cert_info or "",
                    }
                    for l in rec.line_ids
                ],
                "certificates": [
                    {"id": c.id, "number": c.cert_number or "", "grade": c.steel_grade or ""}
                    for c in rec.certificate_ids
                ],
            }
            att_id = False
            try:
                pdf_bytes = _build_pdf_bytes(rec, bundle=False)
                safe_num = re.sub(r'[\\/:*?"<>|]+', "_", rec.name or str(rec.id))
                att = Attachment.create({
                    "name": f"Паспорт_{safe_num}_ред{rec.revision or 1}.pdf",
                    "type": "binary",
                    "datas": base64.b64encode(pdf_bytes).decode("ascii"),
                    "mimetype": "application/pdf",
                    "res_model": "pmk.quality.passport",
                    "res_id": rec.id,
                })
                att_id = att.id
            except Exception:
                att_id = False

            Version.create({
                "passport_id": rec.id,
                "revision": rec.revision or 1,
                "doc_form": rec.doc_form,
                "issued_at": fields.Datetime.now(),
                "issued_by_id": self.env.uid,
                "note": note or f"Зафиксирована ред. {rec.revision or 1}",
                "snapshot_json": json.dumps(snap, ensure_ascii=False, indent=2),
                "pdf_attachment_id": att_id,
            })

    def write(self, vals):
        # Если паспорт в статусе «Выдан» и в нём меняют строки / сертификаты / реквизиты —
        # фиксируем старую версию в архив, переводим в Черновик и поднимаем номер версии!
        tracked_fields = {
            "line_ids", "certificate_ids", "attachment_ids",
            "partner_id", "org_id", "object_name", "product_title",
            "weight_one_kg", "weight_total_kg", "steel_grades_text",
            "normative_docs", "km_kmd_cipher", "kmd_info", "construction_group",
            "welding_info", "weld_control_info", "coating_info", "coating_thickness_um",
            "fasteners_text", "otk_conclusion",
        }
        if (
            not self.env.context.get("pmk_skip_versioning")
            and "state" not in vals
            and (tracked_fields & set(vals.keys()))
        ):
            issued_recs = self.filtered(lambda r: r.state == "issued")
            if issued_recs:
                for rec in issued_recs:
                    rec._archive_current_version(note=f"Архив ред. {rec.revision} перед правкой")
                    next_rev = (rec.revision or 1) + 1
                    new_vals = dict(vals, state="draft", revision=next_rev)
                    super(PmkQualityPassport, rec.with_context(pmk_skip_versioning=True)).write(new_vals)
                other_recs = self - issued_recs
                if other_recs:
                    super(PmkQualityPassport, other_recs).write(vals)
                return True

        res = super().write(vals)
        if vals.get("state") == "issued" and not self.env.context.get("pmk_skip_versioning"):
            self._archive_current_version(note="Выдан документ")
        return res

    def action_mark_issued(self):
        for rec in self:
            rec.write({"state": "issued"})

    def action_mark_draft(self):
        for rec in self:
            if rec.state == "issued":
                rec._archive_current_version(note=f"Архив ред. {rec.revision} при возврате в черновик")
                rec.with_context(pmk_skip_versioning=True).write({
                    "state": "draft",
                    "revision": (rec.revision or 1) + 1,
                })
            else:
                rec.with_context(pmk_skip_versioning=True).write({"state": "draft"})

    @api.model
    def _find_material_tmpl(self, raw_name):
        """Найти product.template для строки состава расчёта (Лист 6, Арматура d8, Уголок 50x5...)."""
        import re
        nm = (raw_name or "").strip()
        if not nm:
            return self.env["product.template"]
        low = nm.lower().replace("×", "x").replace("х", "x").replace(",", ".")
        # 1. Лист (гладкий / рифлёный / ПВЛ)
        m_sh = re.match(r"^лист\s+(?:гладкий\s+|г/к\s+|х/к\s+)?(\d+(?:\.\d+)?)\b", low)
        if m_sh and "pmk.metal.sheet" in self.env:
            th = float(m_sh.group(1))
            sh = self.env["pmk.metal.sheet"].sudo().search([
                ("thickness_mm", "=", th),
                ("product_tmpl_id", "!=", False),
            ], limit=1)
            if sh:
                return sh.product_tmpl_id
        # 2. Профиль (Арматура d8, Уголок 50x5, Труба 60x40x3...)
        if "pmk.metal.profile" in self.env:
            pr = self.env["pmk.metal.profile"].sudo().search([
                ("display_name", "ilike", nm),
                ("product_tmpl_id", "!=", False),
            ], limit=1)
            if pr:
                return pr.product_tmpl_id
        # 3. Прямой поиск по product.template
        return self.env["product.template"].sudo().search([("name", "ilike", nm)], limit=1)

    def action_fill_from_order(self):
        """Автозаполнение паспорта из Счёта, его Расчёта (с развёрнутым составом) и сертификатов."""
        uom_ru = {"Units": "шт", "Unit": "шт", "m": "м", "kg": "кг", "t": "т", "m²": "м²"}
        for rec in self.with_context(lang="ru_RU"):
            order = rec.sale_order_id.with_context(lang="ru_RU")
            if not order:
                continue
            vals = {}
            if order.partner_id:
                vals["partner_id"] = order.partner_id.id
            org = getattr(order, "pmk_org_id", False)
            if org:
                vals["org_id"] = org.id
                if org.signer_position:
                    vals["signer_position"] = org.signer_position
                if org.signer_name:
                    vals["signer_name"] = org.signer_name
            obj = getattr(order, "pmk_ms_object", "") or ""
            if obj:
                vals["object_name"] = obj
            d_start, d_end = self._order_production_dates(order)
            if d_start and not rec.date_start:
                vals["date_start"] = d_start
            if d_end and not rec.date_end:
                vals["date_end"] = d_end
            if not rec.batch_number:
                vals["batch_number"] = self._next_batch_number(order.id, exclude_id=rec.id)

            spec = getattr(order, "pmk_spec_id", False)
            lines_cmds = [(5, 0, 0)]
            titles = []
            steel_lines = []
            fastener_names = []
            cert_ids = set()
            total_w = 0.0
            first_one_w = 0.0
            seq_i = 10

            # Предпочитаем развёрнутый состав из единого расчёта (изделия + материалы с сертификатами)
            unified = None
            if spec and hasattr(spec, "pmk_calc_unified_rows"):
                try:
                    unified = spec.sudo().pmk_calc_unified_rows()
                except Exception:
                    unified = None

            if unified and unified.get("rows"):
                total_w = float(unified.get("weight_kg") or 0.0)
                built_rows = []
                cur_prod_idx = None
                for r in unified["rows"]:
                    kind = r.get("kind")
                    nm = (r.get("name") or "").strip()
                    if kind == "product":
                        if not nm:
                            continue
                        qty = float(r.get("product_qty") or r.get("qty") or 1.0)
                        w_tot = float(r.get("weight_total") or 0.0)
                        w_one = float(r.get("weight_one") or (round(w_tot / qty, 3) if qty else 0.0))
                        if not first_one_w and w_one:
                            first_one_w = w_one
                        qty_str = ("%g" % qty).replace(".", ",")
                        titles.append(f"{nm} — {qty_str} шт")
                        cur_prod_idx = len(built_rows)
                        built_rows.append({
                            "sequence": seq_i,
                            "line_kind": "product",
                            "name": nm,
                            "qty": qty,
                            "uom_name": "шт",
                            "weight_one_kg": round(w_one, 2),
                            "weight_total_kg": round(w_tot, 2),
                            "cert_status": "none",
                            "_mat_statuses": [],
                        })
                        seq_i += 10
                    elif kind == "detail" and nm:
                        qty_tot = float(r.get("qty_total") or r.get("qty") or 1.0)
                        w_tot = float(r.get("weight_total") or 0.0)
                        w_one = float(r.get("weight_1") or (round(w_tot / qty_tot, 3) if qty_tot else 0.0))
                        dim_parts = []
                        if r.get("width"):
                            dim_parts.append(f"{'%g' % float(r['width'])}")
                        if r.get("length_mm"):
                            dim_parts.append(f"{'%g' % float(r['length_mm'])}")
                        dim_str = f" ({'×'.join(dim_parts)} мм)" if dim_parts else ""
                        tmpl = self._find_material_tmpl(nm)
                        certs = tmpl.pmk_certificate_ids.filtered(lambda c: c.parse_status == "ok") if tmpl else self.env["pmk.metal.certificate"]
                        if certs:
                            cert_ids.update(certs.ids)
                            c_nums = ", ".join(c.cert_number for c in certs[:3] if c.cert_number)
                            c_status = "ok"
                            c_info = f"№ {c_nums}" if c_nums else f"{len(certs)} шт."
                            grade_txt = (r.get("grade") or "").strip() or (certs[0].steel_grade or "")
                            gost_txt = certs[0].gost or ""
                            for c in certs:
                                if c.steel_grade:
                                    entry = f"{c.steel_grade} ({c.gost})" if c.gost else c.steel_grade
                                    if entry not in steel_lines:
                                        steel_lines.append(entry)
                        else:
                            c_status = "missing"
                            c_info = ""
                            grade_txt = (r.get("grade") or "").strip()
                            gost_txt = ""
                            if grade_txt and grade_txt not in steel_lines:
                                steel_lines.append(grade_txt)

                        built_rows.append({
                            "sequence": seq_i,
                            "line_kind": "material",
                            "name": f"↳ {nm}{dim_str}",
                            "product_tmpl_id": tmpl.id if tmpl else False,
                            "qty": qty_tot,
                            "uom_name": "шт",
                            "weight_one_kg": round(w_one, 3),
                            "weight_total_kg": round(w_tot, 2),
                            "steel_grade": grade_txt,
                            "gost": gost_txt,
                            "has_cert": bool(certs),
                            "cert_status": c_status,
                            "cert_info": c_info,
                        })
                        if cur_prod_idx is not None:
                            built_rows[cur_prod_idx]["_mat_statuses"].append(c_status)
                        seq_i += 10

                for br in built_rows:
                    mats = br.pop("_mat_statuses", None)
                    if mats:
                        br["has_cert"] = all(s == "ok" for s in mats)
                        br["cert_status"] = "ok" if br["has_cert"] else "missing"
                        ok_cnt = sum(1 for s in mats if s == "ok")
                        br["cert_info"] = f"{ok_cnt}/{len(mats)} поз."
                    lines_cmds.append((0, 0, br))
            else:
                # Фолбэк: строки самого Счёта (если расчёт ещё не заведён)
                for ol in order.order_line:
                    if ol.display_type:
                        continue
                    nm = (ol.name or (ol.product_id.display_name if ol.product_id else "") or "").strip()
                    if not nm:
                        continue
                    nm_first = nm.splitlines()[0].strip()
                    qty = ol.product_uom_qty or 1.0
                    raw_uom = ol.product_uom_id.name if hasattr(ol, "product_uom_id") and ol.product_uom_id else "шт"
                    uom = uom_ru.get(raw_uom, raw_uom)
                    w_one = float(getattr(ol, "pmk_weight_1_kg", 0.0) or getattr(ol, "pmk_weight_unit", 0.0) or 0.0)
                    w_tot = round(w_one * qty, 2) if w_one else float(getattr(ol, "pmk_weight_total", 0.0) or 0.0)
                    total_w += w_tot
                    if not first_one_w and w_one:
                        first_one_w = w_one
                    qty_str = ("%g" % qty).replace(".", ",")
                    titles.append(f"{nm_first} — {qty_str} {uom}")
                    lines_cmds.append((0, 0, {
                        "sequence": seq_i,
                        "line_kind": "product",
                        "name": nm_first,
                        "qty": qty,
                        "uom_name": uom,
                        "weight_one_kg": w_one,
                        "weight_total_kg": w_tot,
                        "cert_status": "none",
                    }))
                    seq_i += 10

            if not total_w and getattr(order, "pmk_ms_weight", 0.0):
                total_w = float(order.pmk_ms_weight)

            if titles:
                vals["product_title"] = "; ".join(titles[:4]) + (" и др." if len(titles) > 4 else "")
            vals["line_ids"] = lines_cmds
            if first_one_w:
                vals["weight_one_kg"] = round(first_one_w, 2)
            if total_w:
                vals["weight_total_kg"] = round(total_w, 2)
            if steel_lines:
                vals["steel_grades_text"] = "; ".join(steel_lines[:10])
            if fastener_names:
                vals["fasteners_text"] = ", ".join(fastener_names[:6])
            if cert_ids:
                vals["certificate_ids"] = [(6, 0, sorted(cert_ids))]
            rec.write(vals)

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Паспорт заполнен",
                "message": "Данные, развёрнутый состав и статусы сертификатов подтянуты из расчёта.",
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _auto_issue_on_print(self):
        """Статус «Выдан» ставится автоматически при печати документа."""
        for rec in self:
            if rec.state != "issued":
                rec.write({"state": "issued"})

    def action_print_form(self, doc_form="quality_doc", fmt="pdf"):
        """Печать выбранной формы (ДОК / Паспорт) в нужном формате + автовыдача."""
        self.ensure_one()
        form_val = doc_form if doc_form in ("quality_doc", "passport") else (self.doc_form or "quality_doc")
        if self.doc_form != form_val:
            self.with_context(pmk_skip_versioning=True).write({"doc_form": form_val})
        self._auto_issue_on_print()
        if fmt == "docx":
            return {
                "type": "ir.actions.act_url",
                "url": f"/pmk_orders/passport/{self.id}/docx?form={form_val}",
                "target": "self",
            }
        bundle_q = "&bundle=1" if fmt == "pdf_bundle" else ""
        return {
            "type": "ir.actions.act_url",
            "url": f"/pmk_orders/passport/{self.id}/pdf?form={form_val}{bundle_q}",
            "target": "new",
        }

    def action_download_pdf(self):
        self.ensure_one()
        self._auto_issue_on_print()
        return {
            "type": "ir.actions.act_url",
            "url": f"/pmk_orders/passport/{self.id}/pdf",
            "target": "new",
        }

    def action_download_pdf_bundle(self):
        self.ensure_one()
        self._auto_issue_on_print()
        return {
            "type": "ir.actions.act_url",
            "url": f"/pmk_orders/passport/{self.id}/pdf?bundle=1",
            "target": "new",
        }

    def action_download_docx(self):
        self.ensure_one()
        self._auto_issue_on_print()
        return {
            "type": "ir.actions.act_url",
            "url": f"/pmk_orders/passport/{self.id}/docx",
            "target": "self",
        }


class PmkQualityPassportLine(models.Model):
    _name = "pmk.quality.passport.line"
    _description = "Позиция и состав паспорта качества"
    _order = "sequence, id"

    passport_id = fields.Many2one("pmk.quality.passport", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    line_kind = fields.Selection(
        [("product", "Изделие"), ("material", "Состав")],
        string="Тип",
        default="product",
        required=True,
    )
    product_tmpl_id = fields.Many2one("product.template", string="Номенклатура")
    name = fields.Char("Наименование изделия / состава", required=True)
    qty = fields.Float("Кол-во", default=1.0, digits=(12, 2))
    uom_name = fields.Char("Ед.", default="шт")
    weight_one_kg = fields.Float("Вес 1 шт, кг", digits=(12, 3))
    weight_total_kg = fields.Float("Вес всего, кг", digits=(12, 2))
    steel_grade = fields.Char("Марка стали")
    gost = fields.Char("ГОСТ / ТУ")
    has_cert = fields.Boolean("Есть сертификат")
    cert_status = fields.Selection(
        [("none", ""), ("ok", "Есть"), ("missing", "Нет")],
        string="Сертификат",
        default="none",
    )
    cert_info = fields.Char("№ сертификата")

    def _bump_issued_parent(self):
        if self.env.context.get("pmk_skip_versioning"):
            return
        issued_parents = self.mapped("passport_id").filtered(lambda p: p.state == "issued")
        for p in issued_parents:
            p._archive_current_version(note=f"Архив ред. {p.revision} перед правкой строк")
            p.with_context(pmk_skip_versioning=True).write({
                "state": "draft",
                "revision": (p.revision or 1) + 1,
            })

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get("pmk_skip_versioning"):
            pids = {v.get("passport_id") for v in vals_list if v.get("passport_id")}
            if pids:
                parents = self.env["pmk.quality.passport"].browse(list(pids)).filtered(lambda p: p.state == "issued")
                for p in parents:
                    p._archive_current_version(note=f"Архив ред. {p.revision} перед добавлением строки")
                    p.with_context(pmk_skip_versioning=True).write({
                        "state": "draft",
                        "revision": (p.revision or 1) + 1,
                    })
        return super().create(vals_list)

    def write(self, vals):
        self._bump_issued_parent()
        return super().write(vals)

    def unlink(self):
        self._bump_issued_parent()
        return super().unlink()


class PmkQualityPassportVersion(models.Model):
    _name = "pmk.quality.passport.version"
    _description = "Архивная версия паспорта качества"
    _order = "revision desc, id desc"

    passport_id = fields.Many2one("pmk.quality.passport", required=True, ondelete="cascade", index=True)
    revision = fields.Integer("Версия", required=True, readonly=True)
    doc_form = fields.Selection(
        [
            ("quality_doc", "Документ о качестве (ГОСТ 23118-2019)"),
            ("passport", "Паспорт изделия (ГОСТ Р 2.601-2019)"),
        ],
        string="Форма документа",
        readonly=True,
    )
    issued_at = fields.Datetime("Зафиксировано", readonly=True)
    issued_by_id = fields.Many2one("res.users", string="Автор", readonly=True)
    note = fields.Char("Примечание", readonly=True)
    snapshot_json = fields.Text("Снимок JSON", readonly=True)
    pdf_attachment_id = fields.Many2one("ir.attachment", string="PDF-снимок", readonly=True)

    def action_download_version_pdf(self):
        self.ensure_one()
        if not self.pdf_attachment_id:
            return False
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{self.pdf_attachment_id.id}?download=false",
            "target": "new",
        }


class SaleOrderQualityPassport(models.Model):
    _inherit = "sale.order"

    pmk_passport_ids = fields.One2many("pmk.quality.passport", "sale_order_id", string="Паспорта качества")
    pmk_passport_count = fields.Integer("Паспортов", compute="_compute_pmk_passport_count")

    def _compute_pmk_passport_count(self):
        for rec in self:
            rec.pmk_passport_count = len(rec.pmk_passport_ids)

    def pmk_doc_menu(self):
        menu = super().pmk_doc_menu()
        menu.setdefault("create", []).append({
            "key": "passport",
            "label": _("Паспорт качества"),
            "icon": "fa-certificate",
            "method": "action_pmk_create_passport",
        })
        return menu

    def action_pmk_create_passport(self):
        self.ensure_one()
        Passport = self.env["pmk.quality.passport"]
        passport = Passport.create({
            "sale_order_id": self.id,
            "partner_id": self.partner_id.id if self.partner_id else False,
            "org_id": self.pmk_org_id.id if hasattr(self, "pmk_org_id") and self.pmk_org_id else False,
        })
        passport.action_fill_from_order()
        return {
            "type": "ir.actions.act_window",
            "name": _("Паспорт качества"),
            "res_model": "pmk.quality.passport",
            "res_id": passport.id,
            "views": [[False, "form"]],
            "target": "current",
        }
