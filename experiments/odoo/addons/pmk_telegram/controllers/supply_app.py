# -*- coding: utf-8 -*-
"""Telegram Mini App — заявки на снабжение / расходники (каталог из раздела «Расходники» + заявка в Закупки)."""
import base64
import hashlib
import hmac
import html
import json
import logging
import os
import re
from urllib.parse import parse_qsl

from odoo import fields, http
from odoo.http import Response, request, route

from ..models.bot import (
    PARAM_TOKEN,
    SUPPLY_ALLOWED_TG_IDS,
    pmk_supply_card_text,
    pmk_supply_markup,
    pmk_supply_recipient_ids,
    pmk_supply_sign_uid,
)

_logger = logging.getLogger(__name__)

_INDEX_PATH = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "static", "supply", "index.html")
)


def _verify_init_data(init_data, bot_token):
    if not init_data or not bot_token:
        return None
    pairs = parse_qsl(init_data, keep_blank_values=True)
    got_hash = ""
    data_lines = []
    user_raw = None
    for k, v in sorted(pairs, key=lambda kv: kv[0]):
        if k == "hash":
            got_hash = v
            continue
        if k == "user":
            user_raw = v
        data_lines.append(f"{k}={v}")
    if not got_hash:
        return None
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, "\n".join(data_lines).encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, got_hash):
        return None
    if not user_raw:
        return {}
    try:
        return json.loads(user_raw)
    except Exception:
        return {}


def _parse_desc_stats(desc):
    """Извлечь кол-во закупок и среднюю партию из description_purchase."""
    orders_cnt = 1
    avg_qty = 1.0
    unit = ""
    txt = desc or ""
    m_cnt = re.search(r"Закупок[^:]*:\s*(\d+)", txt)
    if m_cnt:
        orders_cnt = int(m_cnt.group(1))
    m_avg = re.search(r"Средняя партия:\s*([\d.,]+)\s*([^\s|]+)?", txt)
    if m_avg:
        try:
            avg_qty = float(m_avg.group(1).replace(",", "."))
        except Exception:
            avg_qty = 1.0
        if m_avg.group(2):
            unit = m_avg.group(2).strip()
    return orders_cnt, avg_qty, unit


class PmkSupplyMiniAppController(http.Controller):

    @route(["/supply", "/supply/"], type="http", auth="public", methods=["GET"], csrf=False, save_session=False)
    def supply_index(self, **_kw):
        if not os.path.isfile(_INDEX_PATH):
            return Response("Mini App index.html not found", status=404)
        with open(_INDEX_PATH, "rb") as fh:
            data = fh.read()
        return Response(
            data,
            status=200,
            headers=[
                ("Content-Type", "text/html; charset=utf-8"),
                ("Cache-Control", "no-store, max-age=0"),
            ],
        )

    @route("/api/supply-catalog", type="http", auth="public", methods=["GET"], csrf=False, save_session=False)
    def supply_catalog(self, **_kw):
        Categ = request.env["product.category"].sudo()
        Tmpl = request.env["product.template"].sudo()
        root = Categ.search([("name", "=", "Расходники"), ("parent_id", "=", False)], limit=1)
        items = []
        if root:
            unsorted_cat = Categ.search([("name", "=", "На разнос"), ("parent_id", "=", root.id)], limit=1)
            dom = [("categ_id", "child_of", root.id), ("active", "=", True)]
            if unsorted_cat:
                dom.append(("categ_id", "!=", unsorted_cat.id))
            tmpls = Tmpl.search(dom)
            for t in tmpls:
                if t.name == "Расходник (свободная позиция)":
                    continue
                orders_cnt, avg_qty, desc_unit = _parse_desc_stats(t.description_purchase)
                if avg_qty <= 1 and t.seller_ids:
                    mq = t.seller_ids[0].min_qty
                    if mq and mq > 1:
                        avg_qty = mq
                raw_uom = desc_unit or (t.uom_id.name if t.uom_id else "шт")
                unit_map = {"Units": "шт", "Unit": "шт", "kg": "кг"}
                unit = unit_map.get(raw_uom, raw_uom)
                price = float(t.standard_price or 0.0)
                if not price and t.seller_ids:
                    price = float(t.seller_ids[0].price or 0.0)
                prod = t.product_variant_id
                items.append({
                    "product_id": prod.id if prod else None,
                    "tmpl_id": t.id,
                    "name": t.name,
                    "category": t.categ_id.name if t.categ_id and t.categ_id.id != root.id else "Инструмент и прочее",
                    "supplier": t.seller_ids[0].partner_id.name if t.seller_ids else "",
                    "unit": unit,
                    "price": round(price, 2),
                    "avg_qty": round(avg_qty, 1),
                    "orders_cnt": orders_cnt,
                    "image_url": f"/api/supply-img/{t.id}" if t.image_128 else "",
                })
            items.sort(key=lambda x: (-x["orders_cnt"], -(x["price"] * x["avg_qty"]), x["name"]))
        return Response(
            json.dumps({"ok": True, "items": items}, ensure_ascii=False),
            status=200,
            headers=[
                ("Content-Type", "application/json; charset=utf-8"),
                ("Cache-Control", "no-store"),
            ],
        )

    @route("/api/supply-img/<int:tmpl_id>", type="http", auth="public", methods=["GET"], csrf=False, save_session=False)
    def supply_img(self, tmpl_id, **_kw):
        tmpl = request.env["product.template"].sudo().browse(tmpl_id).exists()
        if not tmpl or not tmpl.image_256:
            return Response("", status=404)
        raw = base64.b64decode(tmpl.image_256)
        mime = "image/png" if raw[:4] == b"\x89PNG" else ("image/webp" if raw[:4] == b"RIFF" else "image/jpeg")
        return Response(
            raw,
            status=200,
            headers=[
                ("Content-Type", mime),
                ("Cache-Control", "public, max-age=86400"),
            ],
        )

    def _create_purchase_requests(self, seq, body, author_name):
        """Создать заявки на снабжение в Закупки → Заявки на металл (purchase.order, pmk_is_supply=True),
        автоматически разбивая позиции по поставщикам (как в заявках на металл)."""
        created_pos = []
        try:
            PO = request.env["purchase.order"].sudo()
            Partner = request.env["res.partner"].sudo()
            Product = request.env["product.product"].sudo()

            no_supplier = (
                PO._pmk_no_supplier_partner(create=True)
                if hasattr(PO, "_pmk_no_supplier_partner")
                else Partner.search([("name", "ilike", "Поставщик не выбран")], limit=1)
            )
            if not no_supplier:
                no_supplier = Partner.search([("name", "ilike", "Сибинструмент")], limit=1)
            if not no_supplier:
                no_supplier = Partner.create({"name": "Поставщик не выбран", "supplier_rank": 1})

            Categ = request.env["product.category"].sudo()
            root_cat = Categ.search([("name", "=", "Расходники"), ("parent_id", "=", False)], limit=1)
            if not root_cat:
                root_cat = Categ.create({"name": "Расходники"})
            unsorted_cat = Categ.search([("name", "=", "На разнос"), ("parent_id", "=", root_cat.id)], limit=1)
            if not unsorted_cat:
                unsorted_cat = Categ.create({"name": "На разнос", "parent_id": root_cat.id})

            uom_unit = request.env.ref("uom.product_uom_unit", raise_if_not_found=False)
            uom_kg = request.env.ref("uom.product_uom_kgm", raise_if_not_found=False)
            uom_m = request.env.ref("uom.product_uom_meter", raise_if_not_found=False)
            uom_l = request.env.ref("uom.product_uom_litre", raise_if_not_found=False)

            def _pick_uom(u_str):
                u = (u_str or "").strip().lower()
                if u in ("кг", "kg") and uom_kg:
                    return uom_kg
                if u in ("м", "m", "пог.м") and uom_m:
                    return uom_m
                if u in ("л", "l") and uom_l:
                    return uom_l
                return uom_unit

            # Группируем строки по поставщику (сохраняя порядок первого появления)
            by_partner = {}
            partner_order = []
            for it in (body.get("items") or []):
                qty = float(it.get("qty") or 1.0)
                nm = (it.get("name") or "").strip() or "Расходник"
                pid = it.get("product_id")
                prod = Product.browse(int(pid)).exists() if pid else Product.browse()
                if not prod:
                    prod = Product.search([("name", "=", nm)], limit=1)
                if not prod:
                    uom = _pick_uom(it.get("unit"))
                    prod = Product.create({
                        "name": nm,
                        "type": "consu",
                        "purchase_ok": True,
                        "sale_ok": False,
                        "categ_id": unsorted_cat.id,
                        "uom_id": uom.id if uom else False,
                        "description_purchase": f"Добавлено из Telegram-бота ({author_name}). Перенесите в нужную категорию и укажите поставщика.",
                    })

                seller = prod.seller_ids[:1]
                partner = seller.partner_id if seller and seller.partner_id else no_supplier
                price = float(it.get("price") or (seller.price if seller else 0.0) or prod.standard_price or 0.0)

                if partner.id not in by_partner:
                    by_partner[partner.id] = (partner, [])
                    partner_order.append(partner.id)
                by_partner[partner.id][1].append((0, 0, {
                    "product_id": prod.id,
                    "name": nm,
                    "product_qty": qty,
                    "product_uom_id": prod.uom_id.id,
                    "price_unit": price,
                    "date_planned": fields.Datetime.now(),
                }))

            # Собираем в ОДИН документ с заголовками-разделами (line_section) по поставщикам
            order_lines = []
            seq_no = 10
            for pid in partner_order:
                partner, lines = by_partner[pid]
                order_lines.append((0, 0, {
                    "display_type": "line_section",
                    "name": partner.name or "Поставщик не выбран",
                    "product_qty": 0.0,
                    "price_unit": 0.0,
                    "sequence": seq_no,
                }))
                seq_no += 10
                for _c, _i, vals in lines:
                    vals["sequence"] = seq_no
                    seq_no += 10
                    order_lines.append((0, 0, vals))

            main_partner = by_partner[partner_order[0]][0] if len(partner_order) == 1 else no_supplier
            urgency = "urgent" if body.get("urgency") in ("urgent", "soon", "critical") else "normal"
            urg_lbl = " [СРОЧНО]" if urgency == "urgent" else ""
            comment = (body.get("comment") or "").strip()

            po_vals = {
                "partner_id": main_partner.id,
                "origin": f"Снабжение №{seq}{urg_lbl} ({author_name})",
                "order_line": order_lines,
            }
            if "pmk_is_supply" in PO._fields:
                po_vals["pmk_is_supply"] = True
                po_vals["pmk_supply_author"] = author_name
                po_vals["pmk_supply_urgency"] = urgency
            if comment:
                po_vals["note"] = comment
            with request.env.cr.savepoint():
                created_pos.append(PO.create(po_vals))
            return created_pos, [by_partner[pid][0].name for pid in partner_order]
        except Exception:
            _logger.exception("Supply Mini App: failed to create purchase.order for request #%s", seq)
            return created_pos, []

    @route("/api/supply-request", type="http", auth="public", methods=["POST", "OPTIONS"], csrf=False, save_session=False)
    def supply_request(self, **_kw):
        cors_headers = [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Access-Control-Allow-Origin", "*"),
            ("Access-Control-Allow-Headers", "Content-Type"),
            ("Access-Control-Allow-Methods", "POST, OPTIONS"),
        ]
        if request.httprequest.method == "OPTIONS":
            return Response("", status=204, headers=cors_headers)

        try:
            body = json.loads(request.httprequest.get_data() or b"{}")
        except Exception:
            return Response(json.dumps({"ok": False, "error": "Неверный JSON"}), status=400, headers=cors_headers)

        ICP = request.env["ir.config_parameter"].sudo()
        token = ICP.get_param(PARAM_TOKEN) or ""
        init_data = body.get("initData") or ""
        tg_user = _verify_init_data(init_data, token)

        if tg_user is None:
            # ReplyKeyboard WebApp в Telegram отдаёт пустой initData — проверяем HMAC-подпись из URL (u, s).
            url_u = str(body.get("u") or "").strip()
            url_s = str(body.get("s") or "").strip()
            expected_s = pmk_supply_sign_uid(url_u, token)
            if url_u and url_s and expected_s and hmac.compare_digest(expected_s, url_s):
                tg_user = {"id": url_u}

        if tg_user is None:
            return Response(
                json.dumps({"ok": False, "error": "Откройте приложение через Telegram-бота (нажмите /start в боте)"}),
                status=403,
                headers=cors_headers,
            )

        tg_uid = str(tg_user.get("id") or (body.get("user") or {}).get("id") or "").strip()
        odoo_user = request.env["res.users"].sudo().search([
            ("active", "=", True),
            ("pmk_telegram_id", "=", tg_uid),
        ], limit=1) if tg_uid else request.env["res.users"].sudo()

        if not odoo_user and tg_uid not in SUPPLY_ALLOWED_TG_IDS:
            return Response(
                json.dumps({"ok": False, "error": "Ваш Telegram не привязан к ERP. Напишите /start боту."}),
                status=403,
                headers=cors_headers,
            )

        seq = int(ICP.get_param("pmk_telegram.supply_seq") or "0") + 1
        ICP.set_param("pmk_telegram.supply_seq", str(seq))

        author_name = (
            odoo_user.name
            if odoo_user
            else (
                " ".join(p for p in (tg_user.get("first_name"), tg_user.get("last_name")) if p).strip()
                or tg_user.get("username")
                or f"ID {tg_uid}"
            )
        )

        pos, supplier_names = self._create_purchase_requests(seq, body, author_name)
        card_text = pmk_supply_card_text(seq, body, author_name, status="new")
        if pos:
            p0 = pos[0]
            sups = ", ".join(html.escape(s or "", quote=False) for s in supplier_names if s)
            sup_part = f" · {sups}" if sups else ""
            card_text += f"\n📋 В ERP: <b>{p0.name}</b> (Снабжение{sup_part})"
        kb = pmk_supply_markup(seq, status="new")

        bot = request.env["pmk.telegram.bot"].sudo()
        api_ = bot._pmk_api()
        if not api_:
            return Response(json.dumps({"ok": False, "error": "Бот не настроен"}), status=500, headers=cors_headers)

        photo_b64 = (body.get("photo_base64") or "").strip()
        photo_bytes = None
        if photo_b64:
            try:
                raw_b64 = photo_b64.split(",", 1)[-1]
                photo_bytes = base64.b64decode(raw_b64)
            except Exception:
                _logger.exception("Supply Mini App: ошибка декодирования фото, шлём текстом")
                photo_bytes = None

        def _send_card(target_chat_id, text_msg, markup=None):
            res = None
            if photo_bytes:
                try:
                    res = api_.send_photo(
                        target_chat_id,
                        ("supply.jpg", photo_bytes),
                        caption=text_msg[:1024],
                        reply_markup=markup,
                    )
                except Exception:
                    _logger.exception("Supply Mini App: ошибка отправки фото в %s, шлём текстом", target_chat_id)
                    res = None
            if not res:
                res = api_.send(target_chat_id, text_msg, reply_markup=markup)
            return res

        recipient_ids = pmk_supply_recipient_ids(request.env)
        sent_any = False
        for r_cid in recipient_ids:
            try:
                if _send_card(r_cid, card_text, markup=kb):
                    sent_any = True
            except Exception:
                _logger.exception("Supply Mini App: не удалось отправить карточку получателю %s", r_cid)

        try:
            author_cid = int(tg_uid)
        except (TypeError, ValueError):
            author_cid = None

        if author_cid and author_cid not in recipient_ids:
            try:
                confirm_text = f"✅ <b>Заявка #{seq} отправлена в снабжение.</b>\n\n{card_text}"
                if _send_card(author_cid, confirm_text, markup=None):
                    sent_any = True
            except Exception:
                _logger.exception("Supply Mini App: не удалось отправить подтверждение автору %s", author_cid)

        return Response(
            json.dumps({"ok": bool(sent_any), "request_id": seq, "po_name": ", ".join(p.name for p in pos)}, ensure_ascii=False),
            status=200 if sent_any else 502,
            headers=cors_headers,
        )
