# -*- coding: utf-8 -*-
"""Категории изделий в расчёте (12.10.2026): включили — черновик калькулятора, выключили — удалён."""
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestSpecCategories(TransactionCase):

    def test_toggle_creates_and_removes_drafts(self):
        partner = self.env["res.partner"].create({"name": "Клиент категорий"})
        spec = self.env["pmk.metal.spec"].create({"partner_id": partner.id, "cat_dobor": True,
                                                  "note": "Ангар"})
        self.assertTrue(spec.cat_metal, "металлоизделия — по умолчанию")
        self.assertEqual(len(spec.dobor_order_ids), 1)
        dobor = spec.dobor_order_ids
        self.assertEqual((dobor.partner_id, dobor.customer, dobor.spec_id), (partner, "Ангар", spec))
        self.assertFalse(spec.vent_order_ids)

        spec.cat_vent = True
        self.assertEqual(len(spec.vent_order_ids), 1)
        self.assertEqual(spec.vent_order_ids.partner_id, partner)

        other = self.env["res.partner"].create({"name": "Другой клиент"})
        spec.partner_id = other
        self.assertEqual(dobor.partner_id, other, "клиент расчёта — клиент его калькуляторов")

        spec.cat_dobor = False
        self.assertFalse(dobor.exists(), "выключили — пустой черновик удалён")
        spec.cat_dobor = True
        self.assertEqual(len(spec.dobor_order_ids), 1, "включили снова — новый черновик, не два")

    def test_toggle_off_keeps_filled_document(self):
        """Случайно выключили категорию — позиции не пропадают (Антон 12.10)."""
        spec = self.env["pmk.metal.spec"].create({"cat_vent": True})
        ral = self.env.ref("pmk_calc.coating_ral8017")
        vent = spec.vent_order_ids
        vent.write({"line_ids": [(0, 0, {"width": 500, "length": 1000, "qty": 2, "coating_id": ral.id})]})
        spec.cat_vent = False
        self.assertTrue(vent.exists(), "документ с позициями не удаляется")
        self.assertEqual(vent.spec_id, spec, "и остаётся привязанным к расчёту")
        self.assertFalse(spec._pmk_buy_rows(), "но в металл выключенная категория не входит")
        spec.cat_vent = True
        self.assertEqual(spec.vent_order_ids, vent, "включили — вернулся тот же документ")
        self.assertEqual(len(vent.line_ids), 1)

    def test_child_lines_and_open(self):
        spec = self.env["pmk.metal.spec"].create({"cat_vent": True})
        ral = self.env.ref("pmk_calc.coating_ral8017")
        spec.vent_order_ids.write({"line_ids": [(0, 0, {"width": 500, "length": 1000, "qty": 2,
                                                        "coating_id": ral.id, "price_unit": 1500})]})
        self.assertEqual(len(spec.vent_line_ids), 1)
        self.assertEqual(spec.vent_line_ids.price_total, 3000)
        self.assertEqual(spec.vent_order_ids.amount_total, 3000)
        action = spec.action_open_vent()
        self.assertEqual((action["res_model"], action["res_id"]), ("pmk.vent.hood.order", spec.vent_order_ids.id))
        self.assertFalse(spec.action_open_dobor(), "доборки нет — нечего открыть")

    def test_metal_tab_dobor_rows(self):
        """«Металл»: раскрой доборки расчёта — строкой «что купить»."""
        import json
        from odoo import Command
        spec = self.env["pmk.metal.spec"].create({"cat_dobor": True, "cat_metal": False})
        sheet = self.env["pmk.metal.sheet"].create({"sheet_type": "Оцинкованный", "thickness_mm": 0.7,
                                                    "gost": "ГОСТ 14918-2020 (тест металла)", "mass_per_sqm": 5.5})
        coat = self.env["pmk.dobor.coating"].create({"name": "RAL 9999 (тест металла)", "ral_code": "9999"})
        spec.dobor_order_ids.write({"line_ids": [Command.create({
            "title": "Планка", "coating_id": coat.id, "sheet_id": sheet.id, "plank_length": 2500.0, "qty": 10,
            "profile_snapshot_json": json.dumps({"start": {"x": 0, "y": 0},
                                                 "segs": [{"len": 150, "dir": 0}, {"len": 100, "dir": 90}]})})]})
        rows = spec._pmk_buy_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], spec.dobor_order_ids.name)
        self.assertIn("1250 × 2500", rows[0]["amount"])
        self.assertGreater(rows[0]["kg"], 0)
        html = str(spec.metal_total_html)
        self.assertIn("RAL 9999 (тест металла)", html)
        self.assertIn("Итого", html)

    def test_archive_documents(self):
        """Демо-данные — в архив (Антон 12.10): расчёт, доборка и зонты архивируются и
        возвращаются; в поиске — фильтр «Архив»."""
        spec = self.env["pmk.metal.spec"].create({"cat_dobor": True, "cat_vent": True})
        for rec in (spec, spec.dobor_order_ids, spec.vent_order_ids):
            rec.action_archive()
            self.assertFalse(rec.active)
            self.assertFalse(rec.search([("id", "=", rec.id)]), "архив не виден в списке")
            rec.action_unarchive()
            self.assertTrue(rec.active)
        for xmlid in ("pmk_calc.view_metal_spec_search", "pmk_calc.view_dobor_order_search",
                      "pmk_calc.view_vent_hood_order_search"):
            self.assertIn('name="pmk_archived"', self.env.ref(xmlid).arch)

    def test_move_products_to_calculators(self):
        """Изделия → доборка / вентзонты переключателем и кнопкой, и обратно (13.10.2026)."""
        from odoo.addons.pmk_calc.models import spec_move as sm
        self.assertEqual(sm.parse_length("Отлив оконный RAL 8017, L=2000"), 2000)
        self.assertEqual(sm.parse_length("Колпак шириной 300 мм 0,45мм цинк"), 0, "ширина — не длина")
        self.assertEqual(sm.parse_size("Зонт вш 500х1000"), (500, 1000))
        self.assertEqual(sm.parse_size("Зонт 850мм x 1000мм (шахта: 550мм x700мм) 0,65мм цинк"), (550, 700))
        self.assertEqual(sm.move_hint("Планка угла наружного"), "dobor")
        self.assertEqual(sm.move_hint("Зонт вш 500х1000"), "vent")
        spec = self.env["pmk.metal.spec"].create({"product_ids": [
            (0, 0, {"name": "Отлив оконный RAL 8017, L=2000", "qty": 12}),
            (0, 0, {"name": "Зонт вш 500х1000, 0,65мм RAL 8017", "qty": 11}),
            (0, 0, {"name": "Закладная деталь Зд3", "qty": 40})]})
        dobor_p, vent_p, keep = spec.product_ids.sorted("id")
        self.assertEqual((dobor_p.pmk_move_hint, vent_p.pmk_move_hint, keep.pmk_move_hint), ("dobor", "vent", False))
        dobor_p.pmk_pick = True
        self.assertEqual(spec.pmk_pick_count, 1)
        spec.action_pmk_pick_to_dobor()
        self.assertTrue(spec.cat_dobor)
        line = spec.dobor_order_ids.line_ids
        self.assertEqual((line.title, line.plank_length, line.qty, line.coating_id.ral_code),
                         ("Отлив оконный RAL 8017, L=2000", 2000.0, 12, "8017"))
        self.assertNotIn(dobor_p.exists(), spec.product_ids)
        vent_p.pmk_pick = True
        spec.action_pmk_pick_to_vent()
        hood = spec.vent_order_ids.line_ids
        self.assertEqual((hood.width, hood.length, hood.qty, hood.coating_id.ral_code), (500, 1000, 11, "8017"))
        self.assertEqual(spec.product_ids, keep)
        hood.action_pmk_back_to_metal()
        self.assertEqual(len(spec.product_ids), 2)
        self.assertFalse(spec.vent_order_ids.line_ids)

    def test_copy_keeps_calculators(self):
        """Копия расчёта (и технический расчёт) — с копиями доборки и зонтов, не пустыми."""
        spec = self.env["pmk.metal.spec"].create({"cat_dobor": True})
        spec.dobor_order_ids.write({"line_ids": [(0, 0, {"title": "Капельник", "plank_length": 2500, "qty": 6})]})
        copy = spec.copy()
        self.assertEqual(len(copy.dobor_order_ids), 1)
        self.assertNotEqual(copy.dobor_order_ids, spec.dobor_order_ids)
        self.assertEqual(copy.dobor_order_ids.line_ids.title, "Капельник")

    def test_preview_invoice_hoods(self):
        Spec = self.env["pmk.metal.spec"]
        zinc = self.env["pmk.metal.sheet"].search([
            ("sheet_type", "=", "Оцинкованный"), ("thickness_mm", "=", 0.55),
        ], limit=1)
        if not zinc:
            self.env["pmk.metal.sheet"].create({"sheet_type": "Оцинкованный", "thickness_mm": 0.55})
        spec = Spec.create({"product_ids": [
            (0, 0, {"name": "Зонт 1650мм x 750мм (шахта: 1350мм x450мм) 0,55мм RAL8017", "qty": 2}),
        ]})
        product = spec.product_ids
        preview = spec.pmk_vent_move_preview("metal", product.ids)
        row = preview[0]
        self.assertEqual((row["width"], row["length"], row["thickness"], row["qty"]), (450, 1350, 0.55, 2))
        self.assertFalse(spec.vent_order_ids)
        product.qty = 3
        with self.assertRaisesRegex(Exception, "Позиции изменились"):
            spec.pmk_bulk("metal", "move", "vent", product.ids, preview)
        self.assertTrue(product.exists())
        spec.pmk_bulk("metal", "move", "vent", product.ids, spec.pmk_vent_move_preview("metal", product.ids))
        hood = spec.vent_order_ids.line_ids
        self.assertEqual((hood.width, hood.length, hood.thickness, hood.qty, hood.coating_id.ral_code),
                         (450, 1350, 0.55, 3, "8017"))
        self.assertEqual(hood.pmk_source_name, "Зонт 1650мм x 750мм (шахта: 1350мм x450мм) 0,55мм RAL8017")

    def test_preview_ambiguous_hood_keeps_source(self):
        spec = self.env["pmk.metal.spec"].create({"product_ids": [
            (0, 0, {"name": "Зонт 1650×750 / 1350×450 мм, RAL8017", "qty": 1}),
        ]})
        product = spec.product_ids
        preview = spec.pmk_vent_move_preview("metal", product.ids)
        self.assertIn("размер шахты", preview[0]["error"])
        self.assertEqual(preview[0]["candidates"], ["1650 × 750", "1350 × 450"])
        with self.assertRaisesRegex(Exception, "размер шахты"):
            spec.pmk_bulk("metal", "move", "vent", product.ids, preview)
        self.assertTrue(product.exists())
        self.assertFalse(spec.vent_order_ids)
        edits = {str(product.id): {"shaft": "1350 × 450", "thickness": "0,65", "coating": "RAL 8017"}}
        checked = spec.pmk_vent_move_preview("metal", product.ids, edits)
        self.assertNotIn("error", checked[0])
        self.assertEqual((checked[0]["width"], checked[0]["length"], checked[0]["thickness"]),
                         (450, 1350, 0.65))
        checked[0]["thickness_input"] = "0,55"
        with self.assertRaisesRegex(Exception, "Позиции изменились"):
            spec.pmk_bulk("metal", "move", "vent", product.ids, checked)
        checked = spec.pmk_vent_move_preview("metal", product.ids, edits)
        spec.pmk_bulk("metal", "move", "vent", product.ids, checked)
        hood = spec.vent_order_ids.line_ids
        self.assertEqual((hood.width, hood.length, hood.thickness, hood.pmk_source_name),
                         (450, 1350, 0.65, "Зонт 1650×750 / 1350×450 мм, RAL8017"))
        hood.action_pmk_back_to_metal()
        self.assertIn("Зонт 1650×750 / 1350×450 мм, RAL8017", spec.product_ids.mapped("name"))

    def test_pick_all_and_copy(self):
        """«Выбрать всё» / «Снять выбор»; «Копировать» изделие с деталями (13.10.2026)."""
        spec = self.env["pmk.metal.spec"].create({"product_ids": [
            (0, 0, {"name": "Отлив оконный L=2000", "qty": 2, "sequence": 10}),
            (0, 0, {"name": "Капельник L=2500", "qty": 1, "sequence": 20}),
            (0, 0, {"name": "Полоса 40х3000х4", "qty": 8, "sequence": 30})]})
        spec.action_pmk_pick_all()
        self.assertEqual(spec.pmk_pick_count, spec.pmk_product_count)
        spec.action_pmk_pick_none()
        self.assertEqual(spec.pmk_pick_count, 0)
        spec.product_ids.filtered(lambda p: p.pmk_move_hint == "dobor").write({"pmk_pick": True})
        spec.action_pmk_pick_to_dobor()
        self.assertEqual(spec.product_ids.mapped("name"), ["Полоса 40х3000х4"])
        self.assertEqual(len(spec.dobor_order_ids.line_ids), 2)
        strip = spec.product_ids
        strip.action_pmk_copy()
        self.assertEqual(len(spec.product_ids), 2)
        self.assertEqual(set(spec.product_ids.mapped("name")), {"Полоса 40х3000х4"})

    def test_bulk_everywhere(self):
        """Отмеченные строки любого списка: перенести в любой калькулятор, копировать, удалить."""
        spec = self.env["pmk.metal.spec"].create({"cat_dobor": True, "product_ids": [
            (0, 0, {"name": "Закладная Зд3", "qty": 4})]})
        dobor = spec.dobor_order_ids
        dobor.write({"line_ids": [(0, 0, {"title": "Зонт шахта 500х700 0,65мм RAL 8017", "plank_length": 2000, "qty": 2}),
                                  (0, 0, {"title": "Капельник", "plank_length": 2500, "qty": 6})]})
        zont, drip = dobor.line_ids.sorted("id")
        spec.pmk_bulk("dobor", "move", "vent", [zont.id])
        hood = spec.vent_order_ids.line_ids
        self.assertEqual((hood.width, hood.length, hood.qty), (500, 700, 2))
        spec.pmk_bulk("dobor", "copy", ids=[drip.id])
        self.assertEqual(len(dobor.line_ids), 2)
        spec.pmk_bulk("vent", "move", "metal", hood.ids)
        self.assertIn("Зонт 500×700", " ".join(spec.product_ids.mapped("name")))
        spec.pmk_bulk("dobor", "delete", ids=dobor.line_ids.ids)
        self.assertFalse(dobor.line_ids)
        with self.assertRaises(Exception):
            spec.pmk_bulk("metal", "move", "metal", spec.product_ids.ids)


@tagged("post_install", "-at_install")
class TestRowGripMove(TransactionCase):
    """№312: перетаскивание строки доборки во вкладке расчёта (ручка ⠿)."""

    def test_move_to(self):
        order = self.env["pmk.dobor.order"].create({})
        Line = self.env["pmk.dobor.order.line"]
        a, b, c = (Line.create({"order_id": order.id, "title": t, "sequence": s, "plank_length": 1000})
                   for t, s in (("А", 10), ("Б", 20), ("В", 30)))
        c.action_pmk_move_to(a.id, False)
        self.assertEqual(order.line_ids.sorted("sequence").mapped("title"), ["В", "А", "Б"])
        c.action_pmk_move_to(b.id, True)
        self.assertEqual(order.line_ids.sorted("sequence").mapped("title"), ["А", "Б", "В"])
