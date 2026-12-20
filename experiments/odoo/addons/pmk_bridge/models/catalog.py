# -*- coding: utf-8 -*-
"""Каталог материалов — найти позицию справочника глазами (Антон 26.10.2026).

«Если менеджер или инженер делает расчёт, но не может попасть в нужную номенклатуру —
может вызвать каталог справочника и там найти вручную?» Окно (static/src/js/catalog_dialog.js):
слева разделы (прокат по видам, лист по видам, метизы по видам), сверху поиск и фильтры
(класс и покрытие у метизов, «только с ценой»), в таблице — масса, цена из прайса и
поставщик. «Выбрать» ставит позицию туда, откуда открыли: Бутик, «Конструкции», заявка на
металл, состав фундаментного болта. «Нет в справочнике — завести» — та же короткая форма
«на разнос», что в расчёте (шаг З-10).

Ключ позиции — «profile:ID» / «sheet:ID» / «fastener:ID», как у подсказок Бутика.
"""
import re

from odoo import api, fields, models

LIMIT = 80
FASTENER_TYPES = [("bolt", "Болт"), ("nut", "Гайка"), ("washer", "Шайба"), ("screw", "Саморез"),
                  ("anchor", "Анкер"), ("other", "Прочее")]
UNIT = {"profile": "м", "sheet": "м²", "fastener": "шт"}
WORDS = [("fastener", "bolt", r"болт"), ("fastener", "nut", r"гайк"), ("fastener", "washer", r"шайб"),
         ("fastener", "screw", r"саморез"), ("fastener", "anchor", r"анкер"), ("sheet", None, r"\bлист|\bпвл\b")]


# Значок раздела (static/src/catalog/catalog_dialog.xml, t-name «pmk_bridge.CatalogIcon»).
ICONS = [("двутавр", "ibeam"), ("швеллер", "channel"), ("уголок", "angle"), ("арматур", "rebar"),
         ("квадрат", "squarebar"), ("шестигран", "hexbar"), ("круг", "roundbar"),
         ("профильн", "rtube"), ("труба", "pipe"), ("полос", "strip"),
         ("рифл", "sheet_ribbed"), ("просеч", "sheet_mesh"), ("лист", "sheet"),
         ("водосточ", "gutter"), ("добор", "dobor"), ("забор", "fence"), ("огражд", "fence"),
         ("закладн", "embedded"), ("зонт", "hood"), ("сваи", "pile"), ("безопасност", "ebk"),
         ("эбк", "ebk"), ("лакокрас", "paint"), ("покрыт", "paint"), ("услуг", "service"),
         ("service", "service"), ("фундамент", "bolt"), ("металлоконстр", "ibeam")]


def _icon(name):
    low = (name or "").lower()
    return next((icon for word, icon in ICONS if word in low), "other")


def _sizes(label):
    """«М20×60» → (20.0, 60.0); для сортировки и фильтра диаметра."""
    return tuple(float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", label or ""))


def _num(value):
    return ("%g" % round(value, 3)).replace(".", ",") if value else ""


class MetalCatalog(models.AbstractModel):
    _name = "pmk.metal.catalog"
    _description = "Каталог материалов"

    # ─── разделы ─────────────────────────────────────────────────────────
    @api.model
    def catalog_tree(self, sections=None, include_other=False):
        """[{key, label, kinds: [{key, label, count}]}] — только разделы из sections (None — все)."""
        out = []
        if not sections or "profile" in sections:
            Profile = self.env["pmk.metal.profile"]
            counts = dict((g[0].id, g[1]) for g in Profile._read_group([], ["type_id"], ["__count"]) if g[0])
            kinds = [{"key": t.id, "label": t.name, "count": counts.get(t.id, 0), "icon": _icon(t.name)}
                     for t in self.env["pmk.metal.profile.type"].search([]) if counts.get(t.id)]
            out.append({"key": "profile", "label": "Прокат", "kinds": kinds})
        if not sections or "sheet" in sections:
            groups = self.env["pmk.metal.sheet"]._read_group([], ["sheet_type"], ["__count"])
            out.append({"key": "sheet", "label": "Лист",
                        "kinds": [{"key": k, "label": k, "count": n, "icon": _icon("лист " + k)}
                                  for k, n in sorted(groups) if k]})
        if not sections or "fastener" in sections:
            Fastener = self.env["pmk.metal.fastener"]
            counts = dict(Fastener._read_group([], ["fastener_type"], ["__count"]))
            diam = {}
            for row in Fastener.search_read([], ["fastener_type", "size_label"]):
                nums = _sizes(row["size_label"])
                if nums:
                    diam.setdefault(row["fastener_type"], set()).add(nums[0])
            out.append({"key": "fastener", "label": "Метизы",
                        "kinds": [{"key": k, "label": label, "count": counts.get(k, 0), "icon": k,
                                   "diameters": ["%g" % d for d in sorted(diam.get(k, ()))]}
                                  for k, label in FASTENER_TYPES if counts.get(k)]})
        if include_other and (not sections or "products" in sections or "other" in sections):
            linked_ids = self._linked_metal_tmpl_ids()
            domain = [("active", "=", True)]
            if linked_ids:
                domain.append(("id", "not in", linked_ids))
            groups = self.env["product.template"]._read_group(domain, ["categ_id"], ["__count"])
            prod_root = self.env["product.category"].search(
                [("name", "in", ("Изделия", "Изделия и услуги")), ("parent_id", "=", False)], limit=1
            )
            by_prod = {}
            by_other = {}
            for categ, cnt in groups:
                if not categ or not cnt:
                    continue
                # Определяем, лежит ли категория под корнем «Изделия»
                chain = []
                cur = categ
                while cur:
                    chain.append(cur)
                    cur = cur.parent_id
                chain.reverse()
                top = chain[0]
                if top.name in ("Металлопрокат", "Лист", "Метизы"):
                    continue
                if prod_root and top.id == prod_root.id:
                    # Берём непосредственную подкатегорию «Изделий» (Водосточные системы, Доборные элементы…)
                    sub = chain[1] if len(chain) >= 2 else top
                    entry = by_prod.setdefault(
                        sub.id, {"key": sub.id, "label": sub.name, "count": 0, "icon": _icon(sub.name)}
                    )
                    entry["count"] += cnt
                else:
                    # Прочее: Лакокрасочные покрытия, Услуги и т. д.
                    sub = chain[1] if (top.name in ("All", "Все", "Goods", "Saleable") and len(chain) >= 2) else top
                    if sub.name in ("All", "Все", "Goods", "Saleable"):
                        continue
                    entry = by_other.setdefault(
                        sub.id, {"key": sub.id, "label": sub.name, "count": 0, "icon": _icon(sub.name)}
                    )
                    entry["count"] += cnt
            prod_kinds = sorted(by_prod.values(), key=lambda x: (-x["count"], x["label"]))
            if prod_kinds and (not sections or "products" in sections):
                out.append({"key": "products", "label": "Изделия", "kinds": prod_kinds})
            other_kinds = sorted(by_other.values(), key=lambda x: (-x["count"], x["label"]))
            if other_kinds and (not sections or "other" in sections):
                out.append({"key": "other", "label": "Покрытия и услуги", "kinds": other_kinds})
        return out

    def _linked_metal_tmpl_ids(self):
        ids = set()
        for model_name in ("pmk.metal.profile", "pmk.metal.sheet", "pmk.metal.fastener"):
            if model_name in self.env:
                recs = self.env[model_name].search_read([("product_tmpl_id", "!=", False)], ["product_tmpl_id"])
                for r in recs:
                    if r.get("product_tmpl_id"):
                        ids.add(r["product_tmpl_id"][0])
        return list(ids)

    @api.model
    def catalog_guess(self, text, sections=None):
        """С чего открыть окно: раздел и вид по тексту строки («болт 20х60» → Метизы · Болт, поиск
        «20х60»)."""
        low = (text or "").lower()
        for section, kind, rx in WORDS:
            if (not sections or section in sections) and re.search(rx, low):
                query = re.sub(rx + r"\w*\.?", " ", low).strip()
                if section == "sheet":
                    found = self.env["pmk.metal.sheet"].name_search(text, limit=1)
                    kind = self.env["pmk.metal.sheet"].browse(found[0][0]).sheet_type if found else None
                return {"section": section, "kind": kind, "query": query}
        if text and (not sections or "profile" in sections):
            found = self.env["pmk.metal.profile"].name_search(text, limit=1)
            if found:
                return {"section": "profile", "kind": self.env["pmk.metal.profile"].browse(found[0][0]).type_id.id,
                        "query": text}
        first = (sections or ["profile"])[0]
        return {"section": first, "kind": None, "query": text or ""}

    # ─── выборка ─────────────────────────────────────────────────────────
    @api.model
    def catalog_search(self, section, kind=None, query="", strength_class="", coating="", priced=False,
                       diameter="", include_other=False, subtype=""):
        """Позиции раздела: {rows: [...], more: bool}."""
        query = (query or "").strip()
        if section == "all":
            # «Везде»: поиск сразу по прокату, листу, метизам (и изделиям/прочему, если включено).
            if not query:
                return {"rows": [], "more": False}
            rows = []
            secs = ("profile", "sheet", "fastener", "products", "other") if include_other else ("profile", "sheet", "fastener")
            for sec in secs:
                rows += self.catalog_search(sec, None, query, "", "", priced, "", include_other, "")["rows"]
            return {"rows": rows[:LIMIT], "more": len(rows) > LIMIT}
        if section in ("products", "other"):
            Tmpl = self.env["product.template"]
            linked_ids = self._linked_metal_tmpl_ids()
            domain = [("active", "=", True)]
            if linked_ids:
                domain.append(("id", "not in", linked_ids))
            prod_root = self.env["product.category"].search(
                [("name", "in", ("Изделия", "Изделия и услуги")), ("parent_id", "=", False)], limit=1
            )
            if kind:
                domain.append(("categ_id", "child_of", int(kind)))
            elif section == "products" and prod_root:
                domain.append(("categ_id", "child_of", prod_root.id))
            elif section == "other" and prod_root:
                domain += ["!", ("categ_id", "child_of", prod_root.id)]
                metal_roots = self.env["product.category"].search(
                    [("name", "in", ("Металлопрокат", "Лист", "Метизы")), ("parent_id", "=", False)]
                )
                for mr in metal_roots:
                    domain += ["!", ("categ_id", "child_of", mr.id)]
            if section == "products" and subtype == "typical":
                domain.append(("categ_id.name", "=", "Типовые"))
            elif section == "products" and subtype == "custom":
                domain.append(("categ_id.name", "=", "Индивидуальные"))
            if query:
                domain += ["|", ("name", "ilike", query), ("default_code", "ilike", query)]
            recs = Tmpl.search(domain, order="name", limit=LIMIT * 2)
            today = fields.Date.context_today(self)
            rows = []
            for rec in recs:
                row = self._catalog_other_row(rec, today)
                if priced and not row["price"]:
                    continue
                rows.append(row)
                if len(rows) >= LIMIT:
                    break
            self._attach_cert_info(rows)
            return {"rows": rows, "more": len(rows) >= LIMIT}
        if section == "profile":
            Model = self.env["pmk.metal.profile"]
            domain = [("type_id", "=", int(kind))] if kind else []
            recs = (Model.browse([r for r, _n in Model.name_search(query, domain=domain, limit=LIMIT * 3)])
                    if query else Model.search(domain, limit=LIMIT * 3))
            # Натуральная числовая сортировка (d5.5 → d6 → d8 → d10 → d12 вместо d10 перед d6)
            def _nat_key(rec):
                txt = (rec.display_name or "").replace(",", ".")
                parts = [
                    (0, float(t)) if re.fullmatch(r"\d+(?:\.\d+)?", t) else (1, t.lower())
                    for t in re.split(r"(\d+(?:\.\d+)?)", txt) if t
                ]
                return (rec.type_id.name or "", parts)
            recs = recs.sorted(key=_nat_key)
        elif section == "sheet":
            Model = self.env["pmk.metal.sheet"]
            domain = [("sheet_type", "=", kind)] if kind else []
            recs = (Model.browse([r for r, _n in Model.name_search(query, domain=domain, limit=LIMIT * 3)])
                    if query else Model.search(domain, order="sheet_type, thickness_mm", limit=LIMIT * 3))
        else:
            Model = self.env["pmk.metal.fastener"]
            domain = [("fastener_type", "=", kind)] if kind else []
            if strength_class:
                domain.append(("strength_class", "=", strength_class))
            if coating:
                domain.append(("coating", "=", coating))
            if diameter:
                # «М20» и «М20×60» — диаметр до знака «×» (саморез «5.5×19» — тоже).
                domain += ["|", ("size_label", "=", "М%s" % diameter), "|",
                           ("size_label", "=like", "М%s×%%" % diameter), ("size_label", "=like", "%s×%%" % diameter)]
            recs = Model.search(domain).sorted(lambda f: (f.fastener_type, _sizes(f.size_label), f.gost or "",
                                                          f.full_thread, float(f.strength_class or 0), f.coating or "", f.id))
            words = [w for w in re.split(r"\s+", re.sub(r"(\d)\s*[xх×*]\s*(\d)", r"\1×\2", query.lower())) if w]
            words = [re.sub(r"^[мm](?=\d)", "", w) for w in words]
            if words:
                recs = recs.filtered(lambda f: all(
                    w in ("%s %s" % (f.name or "", f.gost or "")).lower() for w in words))
        today = fields.Date.context_today(self)
        rows = []
        for rec in recs:
            row = self._catalog_row(section, rec, today)
            if priced and not row["price"]:
                continue
            rows.append(row)
            if len(rows) >= LIMIT:
                break
        self._attach_cert_info(rows)
        return {"rows": rows, "more": len(rows) >= LIMIT}

    def _attach_cert_info(self, rows):
        """Одним SQL-запросом добавляет к строкам каталога cert_count и список марок cert_grades."""
        tids = [r["product_tmpl_id"] for r in rows if r.get("product_tmpl_id")]
        if not tids or "pmk.metal.certificate" not in self.env:
            for r in rows:
                r.setdefault("cert_count", 0)
                r.setdefault("cert_grades", "")
            return
        self.env.cr.execute(
            """
            SELECT rel.product_tmpl_id, count(DISTINCT c.id),
                   string_agg(DISTINCT nullif(trim(c.steel_grade), ''), ', ')
            FROM pmk_cert_product_tmpl_rel rel
            JOIN pmk_metal_certificate c ON c.id = rel.cert_id
            WHERE rel.product_tmpl_id = ANY(%s)
              AND c.parse_status = 'ok'
            GROUP BY rel.product_tmpl_id
            """,
            (list(set(tids)),),
        )
        by_tid = {tid: (cnt, grades or "") for tid, cnt, grades in self.env.cr.fetchall()}
        for r in rows:
            tid = r.get("product_tmpl_id")
            cnt, grades = by_tid.get(tid, (0, ""))
            r["cert_count"] = cnt
            r["cert_grades"] = grades

    @api.model
    def catalog_item_certs(self, tmpl_id):
        """Список привязанных сертификатов для раскрытой позиции каталога."""
        if not tmpl_id or "pmk.metal.certificate" not in self.env:
            return []
        tmpl = self.env["product.template"].sudo().browse(int(tmpl_id))
        if not tmpl.exists() or not hasattr(tmpl, "pmk_certificate_ids"):
            return []
        certs = tmpl.pmk_certificate_ids.filtered(lambda c: c.parse_status == "ok")
        return [
            {
                "id": c.id,
                "cert_number": c.cert_number or c.filename or f"#{c.id}",
                "cert_date": c.cert_date or "",
                "steel_grade": c.steel_grade or "",
                "manufacturer": c.manufacturer or "",
            }
            for c in certs[:20]
        ]

    def _catalog_row(self, section, rec, today):
        tmpl = getattr(rec, "product_tmpl_id", False)
        seller = tmpl._pmk_find_seller(today) if tmpl else False
        if section == "profile":
            mass_val = rec.mass_per_meter or 0.0
            mass = "%s кг/м" % _num(mass_val)
        elif section == "sheet":
            mass_val = rec.mass_per_sqm or 0.0
            mass = "%s кг/м²" % _num(mass_val)
        else:
            mass_val = rec.weight_kg or 0.0
            mass = "%s кг" % _num(mass_val)
        price = seller.price_discounted if seller else 0.0
        price_per_ton = round(price / mass_val * 1000.0) if (price > 0 and mass_val > 0) else 0
        return {
            "key": "%s:%d" % (section, rec.id),
            "product_tmpl_id": tmpl.id if tmpl else False,
            "name": rec.display_name,
            "gost": rec.gost or "",
            "mass": mass,
            "price": round(price, 2),
            "price_per_ton": price_per_ton,
            "unit": UNIT[section],
            "supplier": seller.partner_id.name if seller else "",
            "date": fields.Date.to_string(seller.date_start) if seller and seller.date_start else "",
            "pending": bool(getattr(rec, "pmk_pending", False)),
            "strength_class": getattr(rec, "strength_class", "") or "",
            "coating": dict(rec._fields["coating"].selection).get(rec.coating, "") if section == "fastener" else "",
        }

    @api.model
    def catalog_price_details(self, tmpl_id):
        """Раскрытие строки каталога: актуальные цены поставщиков по форматам/размерам."""
        if not tmpl_id:
            return []
        tmpl = self.env["product.template"].browse(int(tmpl_id))
        if not tmpl.exists():
            return []
        sellers = self.env["product.supplierinfo"].search(
            [("product_tmpl_id", "=", tmpl.id), ("price", ">", 0)],
            order="date_start desc, id desc",
        )
        # Определяем массу базовой единицы для расчёта цены за тонну (₽/т)
        sheet_rec = self.env["pmk.metal.sheet"].search([("product_tmpl_id", "=", tmpl.id)], limit=1)
        prof_rec = self.env["pmk.metal.profile"].search([("product_tmpl_id", "=", tmpl.id)], limit=1) if not sheet_rec else False
        mps = float(sheet_rec.mass_per_sqm or 0.0) if sheet_rec else 0.0
        if not mps and sheet_rec and sheet_rec.thickness_mm:
            mps = float(sheet_rec.thickness_mm) * 7.85
        mpm = float(prof_rec.mass_per_meter or 0.0) if prof_rec else 0.0
        unit_weight = float(tmpl.weight or 0.0)

        # Для каждой тройки (формат/ед., марка стали, поставщик) оставляем самую свежую цену
        seen = set()
        raw = []
        for s in sellers:
            uom_name = s.product_uom_id.name if s.product_uom_id else (tmpl.uom_id.name if tmpl.uom_id else "шт")
            grade_name = s.pmk_grade_id.name if getattr(s, "pmk_grade_id", False) else ""
            key = (uom_name, grade_name, s.partner_id.id)
            if key in seen:
                continue
            seen.add(key)
            price_base = getattr(s, "price_discounted", 0.0) or 0.0
            price_raw = s.price or 0.0
            # Если формат листа вида «Лист 1500×3000»:
            # s.price хранится за лист, а s.price_discounted уже пересчитан в базовую единицу (₽/м²).
            m_sheet = re.search(r"(\d{3,4})\s*[xх×*]\s*(\d{3,4})", uom_name or "")
            area_sqm = 0.0
            label = uom_name
            if m_sheet:
                w_mm, l_mm = int(m_sheet.group(1)), int(m_sheet.group(2))
                area_sqm = (w_mm / 1000.0) * (l_mm / 1000.0)
                label = f"{w_mm}×{l_mm} мм"
                price_per_sqm = round(price_base, 2) if price_base > 0 else round(price_raw / area_sqm, 2)
                price_display = round(price_per_sqm * area_sqm, 2) if price_base > 0 else round(price_raw, 2)
            else:
                price_per_sqm = 0.0
                price_display = round(price_base or price_raw, 2)
            price_per_ton = 0
            uom_low = (uom_name or "").lower()
            if m_sheet and price_per_sqm > 0 and mps > 0:
                price_per_ton = int(round(price_per_sqm / mps * 1000.0))
            elif "м²" in uom_low or "м2" in uom_low:
                if mps > 0 and price_display > 0:
                    price_per_ton = int(round(price_display / mps * 1000.0))
            elif ("т" == uom_low.strip() or "тонн" in uom_low):
                price_per_ton = int(round(price_display))
            elif ("кг" in uom_low) and price_display > 0:
                price_per_ton = int(round(price_display * 1000.0))
            elif mpm > 0 and price_display > 0:
                price_per_ton = int(round(price_display / mpm * 1000.0))
            elif unit_weight > 0 and price_display > 0:
                price_per_ton = int(round(price_display / unit_weight * 1000.0))
            raw.append({
                "id": s.id,
                "format": label,
                "grade": grade_name,
                "uom": uom_name,
                "price": price_display,
                "price_per_sqm": price_per_sqm,
                "price_per_ton": price_per_ton,
                "supplier": s.partner_id.name or "",
                "date": fields.Date.to_string(s.date_start) if s.date_start else "",
                "area": area_sqm,
            })
        # Определяем лучшую (минимальную) цену в каждой связке (формат, марка)
        min_by_key = {}
        for r in raw:
            bkey = (r["format"], r["grade"])
            if bkey not in min_by_key or r["price"] < min_by_key[bkey]:
                min_by_key[bkey] = r["price"]
        for r in raw:
            bkey = (r["format"], r["grade"])
            r["is_best"] = (r["price"] == min_by_key.get(bkey))

        # Сортируем по формату, а внутри формата — строго по дате от свежих к старым (и цене)
        def _date_desc_key(d):
            if not d:
                return 0
            try:
                return -int(d.replace("-", "")[:8])
            except Exception:
                return 0

        raw.sort(key=lambda r: (r["area"] or 999999, r["format"], _date_desc_key(r["date"]), r["grade"] or "яяя", r["price"]))
        return raw

    def _catalog_other_row(self, tmpl, today):
        seller = tmpl._pmk_find_seller(today) if hasattr(tmpl, "_pmk_find_seller") else False
        price = seller.price_discounted if seller else (tmpl.standard_price or tmpl.list_price or 0.0)
        mass_val = tmpl.weight or 0.0
        unit = tmpl.uom_id.name if tmpl.uom_id else "шт"
        price_per_ton = round(price / mass_val * 1000.0) if (price > 0 and mass_val > 0) else 0
        return {
            "key": "other:%d" % tmpl.id,
            "product_tmpl_id": tmpl.id,
            "name": tmpl.name,
            "gost": tmpl.categ_id.name if tmpl.categ_id else "",
            "mass": ("%s кг" % _num(mass_val)) if mass_val else "—",
            "price": round(price, 2),
            "price_per_ton": price_per_ton,
            "unit": unit,
            "supplier": seller.partner_id.name if seller else "",
            "date": fields.Date.to_string(seller.date_start) if seller and seller.date_start else "",
            "pending": False,
            "strength_class": "",
            "coating": "",
        }
