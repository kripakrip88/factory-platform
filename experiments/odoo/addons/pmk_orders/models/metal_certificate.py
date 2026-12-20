# -*- coding: utf-8 -*-
"""Справочник «Сертификаты на металл» (pmk.metal.certificate).

Хранит структурированные данные сертификатов качества, распознанных фоновым
парсером pmk-cert-parser (/opt/data/certificates/index.jsonl), для поиска по
марке стали, ГОСТу, размерам, плавке и последующего прикрепления к паспортам
изделий.
"""
import json
import os
import re
from odoo import api, fields, models


_CERT_DIRS = (
    "/opt/data/certificates",
    "/var/lib/odoo/certificates",
    "/stage-data/certificates",
)


def _join_list(val):
    if not val:
        return ""
    if isinstance(val, list):
        return ", ".join(str(x).strip() for x in val if x and str(x).strip())
    return str(val).strip()


def _find_cert_dir():
    for d in _CERT_DIRS:
        if os.path.isfile(os.path.join(d, "index.jsonl")) or os.path.isfile(os.path.join(d, "progress.json")):
            return d
    return None


class PmkMetalCertificate(models.Model):
    _name = "pmk.metal.certificate"
    _description = "Сертификат качества на металл"
    _order = "parsed_at desc, id desc"

    name = fields.Char("Название", required=True, index=True)
    sha = fields.Char("SHA", index=True)
    parse_status = fields.Selection(
        [
            ("ok", "Распознан"),
            ("skip", "Пропущен"),
            ("error", "Ошибка"),
        ],
        string="Статус",
        default="ok",
        required=True,
        index=True,
    )
    doc_type = fields.Char("Тип документа", index=True)
    cert_number = fields.Char("№ сертификата", index=True)
    cert_date = fields.Char("Дата сертификата", index=True)
    cert_date_display = fields.Char("Дата выдачи", compute="_compute_cert_date_display")
    valid_until = fields.Char("Действует до")
    manufacturer = fields.Char("Завод-изготовитель", index=True)
    category = fields.Char("Категория", index=True)
    gost = fields.Char("ГОСТ / ТУ", index=True)
    steel_grade = fields.Char("Марка стали", index=True)
    sizes = fields.Char("Размеры / сортамент")
    heat_numbers = fields.Char("Номера плавок", index=True)
    summary = fields.Text("Описание")
    folder = fields.Char("Папка")
    filename = fields.Char("Файл", index=True)
    rel_path = fields.Char("Путь к файлу", index=True)
    file_size_kb = fields.Integer("Размер, КБ")
    parsed_at = fields.Char("Распознан")
    parse_sec = fields.Float("Время, с", digits=(6, 1))
    error_text = fields.Text("Ошибка / причина пропуска")
    raw_json = fields.Text("Исходный JSON")
    product_tmpl_ids = fields.Many2many(
        "product.template",
        "pmk_cert_product_tmpl_rel",
        "cert_id",
        "product_tmpl_id",
        string="Номенклатура",
    )
    has_file = fields.Boolean("Скан доступен", compute="_compute_file_preview")
    file_preview_html = fields.Html("Предпросмотр скана", compute="_compute_file_preview", sanitize=False)
    scan_meta_json = fields.Text("Метаданные скана", compute="_compute_file_preview")

    _sql_constraints = [
        ("sha_unique", "unique(sha)", "Сертификат с таким SHA уже загружен."),
    ]

    @api.model
    def sync_from_jsonl(self):
        """Читает index.jsonl + progress.json и идемпотентно обновляет записи."""
        cert_dir = _find_cert_dir()
        if not cert_dir:
            return {"error": "Каталог сертификатов не найден в контейнере."}

        progress = {}
        prog_path = os.path.join(cert_dir, "progress.json")
        if os.path.isfile(prog_path):
            try:
                with open(prog_path, "r", encoding="utf-8") as fh:
                    progress = json.load(fh)
            except Exception:
                progress = {}

        idx_path = os.path.join(cert_dir, "index.jsonl")
        if not os.path.isfile(idx_path):
            return {"progress": progress, "created": 0, "updated": 0}

        existing = {
            rec.sha: rec
            for rec in self.sudo().search([("sha", "!=", False)])
        }
        created = 0
        updated = 0
        to_create = []

        with open(idx_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except Exception:
                    continue
                sha = (item.get("sha") or "").strip()
                if not sha:
                    continue
                data = item.get("data") or {}
                err = item.get("error") or ""
                skip_reason = item.get("skip") or item.get("skipped") or ""
                if err:
                    st = "error"
                elif skip_reason or (not data and item.get("status") == "skip"):
                    st = "skip"
                else:
                    st = "ok"

                cert_num = _join_list(data.get("cert_number"))
                cat = _join_list(data.get("category"))
                mfr = _join_list(data.get("manufacturer"))
                fname = item.get("filename") or item.get("rel_path") or sha
                if cert_num and mfr:
                    title = f"№ {cert_num} — {mfr}"
                elif cert_num:
                    title = f"Сертификат № {cert_num} ({fname})"
                else:
                    title = fname

                vals = {
                    "name": title[:250],
                    "sha": sha,
                    "parse_status": st,
                    "doc_type": _join_list(data.get("doc_type"))[:120],
                    "cert_number": cert_num[:250],
                    "cert_date": _join_list(data.get("cert_date"))[:64],
                    "valid_until": _join_list(data.get("valid_until"))[:64],
                    "manufacturer": mfr[:250],
                    "category": cat[:120],
                    "gost": _join_list(data.get("gost"))[:250],
                    "steel_grade": _join_list(data.get("steel_grade"))[:250],
                    "sizes": _join_list(data.get("sizes"))[:500],
                    "heat_numbers": _join_list(data.get("heat_numbers"))[:500],
                    "summary": data.get("summary") or "",
                    "folder": (item.get("folder") or "")[:250],
                    "filename": fname[:250],
                    "rel_path": (item.get("rel_path") or "")[:500],
                    "file_size_kb": int((item.get("size") or 0) // 1024),
                    "parsed_at": (item.get("parsed_at") or "")[:32],
                    "parse_sec": float(item.get("sec") or 0.0),
                    "error_text": str(err or skip_reason or ""),
                    "raw_json": json.dumps(item, ensure_ascii=False, indent=2),
                }
                rec = existing.get(sha)
                if rec is True:
                    continue
                if rec:
                    # Обновляем только если статус/данные изменились
                    if rec.parse_status != st or (not rec.cert_number and cert_num):
                        rec.write(vals)
                        updated += 1
                else:
                    to_create.append(vals)
                    existing[sha] = True  # защита от дублей внутри одного jsonl

        if to_create:
            self.sudo().create(to_create)
            created = len(to_create)

        return {
            "progress": progress,
            "created": created,
            "updated": updated,
            "total_in_db": self.sudo().search_count([]),
        }

    def action_sync_from_disk(self):
        res = self.sync_from_jsonl()
        if res.get("error"):
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": "Сертификаты",
                    "message": res["error"],
                    "type": "warning",
                    "sticky": False,
                },
            }
        prog = res.get("progress") or {}
        if prog:
            status_txt = "Завершён" if prog.get("status") == "done" else "Идёт разбор"
            msg = (
                f"{status_txt}: {prog.get('done', 0)} из {prog.get('total', 0)} "
                f"(распознано: {prog.get('ok', 0)}, пропущено: {prog.get('skip', 0)}, ошибок: {prog.get('err', 0)}). "
                f"Новых в Odoo: {res.get('created', 0)}."
            )
        else:
            msg = f"В базе сертификатов: {res.get('total_in_db', 0)} (добавлено: {res.get('created', 0)})."
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Синхронизация сертификатов",
                "message": msg,
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    @staticmethod
    def _norm_num(s):
        v = str(s or "").replace(",", ".").strip()
        try:
            f = float(v)
            return ("%g" % f)
        except Exception:
            return v

    @api.model
    def match_products(self):
        """Автоматически привязать распознанные сертификаты к позициям номенклатуры (product.template)."""
        # Собираем индекс каталога: (kind, size_key) -> [tmpl_id, ...]
        idx = {}

        def _add(key, tid):
            if tid:
                idx.setdefault(key, set()).add(tid)

        if "pmk.metal.sheet" in self.env:
            for sh in self.env["pmk.metal.sheet"].sudo().search([("product_tmpl_id", "!=", False)]):
                th = self._norm_num(sh.thickness_mm)
                name_l = (sh.display_name or "").lower()
                st_l = (getattr(sh, "sheet_type", "") or "").lower()
                is_cheq = ("рифл" in name_l) or ("ромб" in name_l) or ("чечев" in name_l) or ("cheq" in st_l)
                is_pvl = ("пвл" in name_l) or ("pvl" in st_l)
                if is_pvl:
                    m = re.search(r"\b(\d{3})\b", name_l)
                    if m:
                        _add(("pvl", m.group(1)), sh.product_tmpl_id.id)
                elif is_cheq:
                    _add(("sheet_cheq", th), sh.product_tmpl_id.id)
                else:
                    _add(("sheet", th), sh.product_tmpl_id.id)

        if "pmk.metal.profile" in self.env:
            for pr in self.env["pmk.metal.profile"].sudo().search([("product_tmpl_id", "!=", False)]):
                tid = pr.product_tmpl_id.id
                tname = ((pr.type_id.name if getattr(pr, "type_id", False) else "") or (pr.display_name or "")).lower()
                sz = (getattr(pr, "size_label", "") or pr.display_name or "").lower().replace("×", "x").replace("х", "x").replace(",", ".").replace(" ", "")
                nums = [self._norm_num(n) for n in re.findall(r"\d+(?:\.\d+)?", sz)]
                if "арматур" in tname and nums:
                    _add(("rebar", nums[0]), tid)
                elif "круг" in tname and nums:
                    _add(("round", nums[0]), tid)
                elif "квадрат" in tname and nums:
                    _add(("square", nums[0]), tid)
                elif "угол" in tname and len(nums) >= 2:
                    if len(nums) >= 3:
                        _add(("angle", f"{nums[0]}x{nums[1]}x{nums[2]}"), tid)
                        if nums[0] == nums[1]:
                            _add(("angle", f"{nums[0]}x{nums[2]}"), tid)
                elif "профильн" in tname and len(nums) >= 3:
                    _add(("pipe_rect", f"{nums[0]}x{nums[1]}x{nums[2]}"), tid)
                    _add(("pipe_rect", f"{nums[1]}x{nums[0]}x{nums[2]}"), tid)
                elif "труб" in tname and len(nums) >= 2:
                    _add(("pipe_round", f"{nums[0]}x{nums[1]}"), tid)
                elif "полос" in tname and len(nums) >= 2:
                    _add(("strip", f"{nums[0]}x{nums[1]}"), tid)
                    _add(("strip", f"{nums[1]}x{nums[0]}"), tid)
                elif "швеллер" in tname and nums:
                    _add(("channel", nums[0]), tid)
                elif ("двутавр" in tname or "балка" in tname) and nums:
                    _add(("ibeam", nums[0]), tid)

        certs = self.sudo().search([("parse_status", "=", "ok")])
        matched_certs = 0
        total_links = 0

        for cert in certs:
            text = f"{cert.sizes or ''}\n{cert.summary or ''}"
            cat_l = (cert.category or "").lower()
            found_tids = set()

            # Разбиваем sizes по запятым / точкам с запятой / переносам
            parts = re.split(r"[,;\n]+", text)
            for raw_part in parts:
                p = raw_part.strip().lower().replace("×", "x").replace("х", "x").replace(",", ".")
                if not p:
                    continue

                # Лист (гладкий / ромбический / рифлёный)
                if "лист" in p or ("лист" in cat_l and re.match(r"^\d+(?:\.\d+)?\s*(?:мм|x)", p)):
                    is_cheq = ("рифл" in p) or ("ромб" in p) or ("чечев" in p)
                    m_th = re.search(r"(?:лист(?:\s+\w+){0,2}\s+|толщин[аы]\s+|s\s*=?\s*|^)(\d+(?:\.\d+)?)\s*(?:мм|x|\s)", p)
                    if m_th:
                        th = self._norm_num(m_th.group(1))
                        found_tids |= idx.get(("sheet_cheq" if is_cheq else "sheet", th), set())

                # ПВЛ
                if "пвл" in p or "пвл" in cat_l:
                    m = re.search(r"пвл[\s-]*(\d{3})", p)
                    if m:
                        found_tids |= idx.get(("pvl", m.group(1)), set())

                # Арматура
                if "арматур" in p or "арматур" in cat_l:
                    for m in re.finditer(r"(?:ø|∅|d|ф|диаметр\w*\s*|арматур\w*\s+(?:[аa]\d+[сc]?\s*(?:\([^)]*\))?\s*)?)(\d{1,2})\b", p):
                        found_tids |= idx.get(("rebar", self._norm_num(m.group(1))), set())

                # Уголок
                if "угол" in p or "угол" in cat_l:
                    m3 = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", p)
                    if m3:
                        k = f"{self._norm_num(m3.group(1))}x{self._norm_num(m3.group(2))}x{self._norm_num(m3.group(3))}"
                        found_tids |= idx.get(("angle", k), set())
                    else:
                        m2 = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", p)
                        if m2:
                            k = f"{self._norm_num(m2.group(1))}x{self._norm_num(m2.group(2))}"
                            found_tids |= idx.get(("angle", k), set())

                # Труба профильная
                if "труб" in p or "труб" in cat_l:
                    m3 = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", p)
                    if m3:
                        n1, n2, n3 = self._norm_num(m3.group(1)), self._norm_num(m3.group(2)), self._norm_num(m3.group(3))
                        # Если третье число >= 1000 — это длина трубы (102x3.5x12000), значит труба круглая!
                        if float(n3) >= 1000:
                            found_tids |= idx.get(("pipe_round", f"{n1}x{n2}"), set())
                        else:
                            found_tids |= idx.get(("pipe_rect", f"{n1}x{n2}x{n3}"), set())
                    else:
                        m2 = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", p)
                        if m2:
                            found_tids |= idx.get(("pipe_round", f"{self._norm_num(m2.group(1))}x{self._norm_num(m2.group(2))}"), set())

                # Квадрат / Круг / Полоса / Швеллер / Двутавр
                if "квадрат" in p or "квадрат" in cat_l:
                    m = re.search(r"квадрат\w*\s*(\d+(?:\.\d+)?)", p)
                    if m:
                        found_tids |= idx.get(("square", self._norm_num(m.group(1))), set())
                if "круг" in p or "круг" in cat_l:
                    m = re.search(r"(?:круг\w*|ø|∅|d)\s*(\d+(?:\.\d+)?)", p)
                    if m:
                        found_tids |= idx.get(("round", self._norm_num(m.group(1))), set())
                if "полос" in p or "полос" in cat_l:
                    m2 = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)", p)
                    if m2:
                        found_tids |= idx.get(("strip", f"{self._norm_num(m2.group(1))}x{self._norm_num(m2.group(2))}"), set())
                if "швеллер" in p or "швеллер" in cat_l:
                    m = re.search(r"швеллер\w*\s*(?:№\s*)?(\d+)", p)
                    if m:
                        found_tids |= idx.get(("channel", self._norm_num(m.group(1))), set())
                if "двутавр" in p or "балка" in p or "двутавр" in cat_l:
                    m = re.search(r"(?:двутавр\w*|балка\w*)\s*(?:№\s*)?(\d+)", p)
                    if m:
                        found_tids |= idx.get(("ibeam", self._norm_num(m.group(1))), set())

            if found_tids:
                cert.write({"product_tmpl_ids": [(6, 0, sorted(found_tids))]})
                matched_certs += 1
                total_links += len(found_tids)

        return {"matched_certs": matched_certs, "total_links": total_links, "total_certs": len(certs)}

    def action_match_products(self):
        res = self.match_products()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Привязка сертификатов",
                "message": (
                    f"Сопоставлено {res['matched_certs']} из {res['total_certs']} сертификатов "
                    f"(создано {res['total_links']} связей с номенклатурой)."
                ),
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _compute_cert_date_display(self):
        months = (
            "января", "февраля", "марта", "апреля", "мая", "июня",
            "июля", "августа", "сентября", "октября", "ноября", "декабря",
        )
        for rec in self:
            raw = (rec.cert_date or "").strip()
            m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", raw)
            if m:
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if 1 <= mo <= 12:
                    rec.cert_date_display = f"{d} {months[mo - 1]} {y} г."
                    continue
            rec.cert_date_display = raw

    def _get_raw_file_path(self):
        """Вернуть реальный путь к оригиналу скана сертификата на диске (или None)."""
        self.ensure_one()
        rel = (self.rel_path or "").strip().lstrip("/")
        if not rel:
            return None
        for base in _CERT_DIRS:
            raw_root = os.path.realpath(os.path.join(base, "raw"))
            if not os.path.isdir(raw_root):
                continue
            cand = os.path.realpath(os.path.join(raw_root, rel))
            if cand.startswith(raw_root + os.sep) and os.path.isfile(cand):
                return cand
        return None

    def _compute_file_preview(self):
        for rec in self:
            fpath = rec._get_raw_file_path() if rec.id else None
            rec.has_file = bool(fpath)
            if not fpath:
                rec.file_preview_html = (
                    '<div class="text-muted p-3">'
                    'Оригинал скана не найден на сервере.'
                    '</div>'
                )
                rec.scan_meta_json = json.dumps({"has_file": False}, ensure_ascii=False)
                continue
            url = f"/pmk/certificate/{rec.id}/file"
            ext = os.path.splitext(fpath)[1].lower()
            is_pdf = ext == ".pdf"
            is_img = ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
            pages = 0
            if is_pdf:
                try:
                    import PyPDF2
                    with open(fpath, "rb") as pf:
                        pages = len(PyPDF2.PdfReader(pf).pages)
                except Exception:
                    pages = 0
            size_kb = rec.file_size_kb or max(1, int(os.path.getsize(fpath) // 1024))
            rec.scan_meta_json = json.dumps(
                {
                    "id": rec.id,
                    "has_file": True,
                    "is_pdf": is_pdf,
                    "is_img": is_img,
                    "url": url,
                    "download_url": f"{url}?download=1",
                    "filename": rec.filename or os.path.basename(fpath),
                    "size_kb": size_kb,
                    "pages": pages,
                },
                ensure_ascii=False,
            )
            if is_pdf:
                rec.file_preview_html = (
                    f'<iframe src="{url}#view=FitH" '
                    f'style="width:100%;height:780px;border:1px solid #e4e7ec;border-radius:8px;background:#f8fafc;">'
                    f'</iframe>'
                )
            elif is_img:
                rec.file_preview_html = (
                    f'<div style="text-align:center;background:#f8fafc;padding:12px;'
                    f'border:1px solid #e4e7ec;border-radius:8px;">'
                    f'<img src="{url}" style="max-width:100%;max-height:780px;border-radius:4px;"/>'
                    f'</div>'
                )
            else:
                rec.file_preview_html = (
                    f'<div class="p-3">'
                    f'<a href="{url}?download=1" class="btn btn-primary" target="_blank">Скачать оригинал</a>'
                    f'</div>'
                )

    def action_open_file(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_url",
            "url": f"/pmk/certificate/{self.id}/file",
            "target": "new",
        }

    def action_download_file(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_url",
            "url": f"/pmk/certificate/{self.id}/file?download=1",
            "target": "self",
        }


class ProductTemplateCertificates(models.Model):
    _inherit = "product.template"

    pmk_certificate_ids = fields.Many2many(
        "pmk.metal.certificate",
        "pmk_cert_product_tmpl_rel",
        "product_tmpl_id",
        "cert_id",
        string="Сертификаты",
    )
    pmk_certificate_count = fields.Integer(
        "Сертификатов",
        compute="_compute_pmk_certificate_count",
    )

    def _compute_pmk_certificate_count(self):
        for rec in self:
            rec.pmk_certificate_count = len(rec.pmk_certificate_ids)
