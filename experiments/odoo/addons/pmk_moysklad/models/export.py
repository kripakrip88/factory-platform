# -*- coding: utf-8 -*-
"""Счёт Odoo → МойСклад (этап 6 плана «сделка → счёт», решения Антона 22.10.2026).

  • когда — сразу при создании счёта (номер «01233» сразу занят и в МС);
  • статус в МС — «Из Odoo» (завёл Антон), отмена в Odoo — «Не актуальна»;
  • строки — товары МС: товар с тем же названием есть — берём его, нет — создаём в группе
    «Из Odoo» (группа — системный параметр pmk_moysklad.odoo_folder_id, создана через API);
  • контрагент — по id МС, иначе по ИНН, иначе создаём;
  • организация — та же, что в счёте Odoo; НДС — по режиму организации на дату счёта, «в цене».

Главный для такого счёта — Odoo: синхронизация МС → Odoo берёт у него только статус, сумму и
отгрузки (moysklad.py, _upsert_invoice), строки не переписывает. Правка счёта в Odoo (строки,
клиент, организация, дата, отмена) ставит его в очередь заново — выгрузка обновляет документ МС.

Сеть — только в фоне (правило «доработка не тормозит систему»): создание и правка счёта лишь
ставят отметку «ждёт выгрузки», крон раз в 2 минуты отправляет очередь.

Режим — системный параметр pmk_moysklad.export_mode:
  off  — ничего (по умолчанию: включает Антон);
  dry  — «вхолостую»: всё читаем из МС (товары, контрагента, статус), что отправили бы — в ленту
         счёта, в МС НЕ пишем (копия odoo_stage);
  live — пишем в МС.
"""
import gzip
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.pmk_org.tools import regime as rg

from .moysklad import API, ms_id

_logger = logging.getLogger(__name__)

MODE_PARAM = "pmk_moysklad.export_mode"
# С какого момента счета уходят в МС (Антон 22.10.2026: «счета, которые сейчас есть в Odoo, —
# тест, переносим только свежесозданные»). Ставится сам при первом прогоне в режиме live.
SINCE_PARAM = "pmk_moysklad.export_since"
FOLDER_PARAM = "pmk_moysklad.odoo_folder_id"
STATE_ODOO = "Из Odoo"
STATE_CANCEL = "Не актуальна"
BATCH = 20
# Поля счёта, правка которых меняет документ МС.
EXPORT_FIELDS = {"order_line", "partner_id", "pmk_org_id", "date_order", "state", "name", "note"}
# Единица строки Odoo → единица МС (по названию в справочнике МС).
UOM_MS = {"units": "шт", "единицы": "шт", "шт": "шт", "kg": "кг", "кг": "кг", "t": "т", "т": "т",
          "m": "м", "м": "м", "m²": "м2", "м²": "м2", "m2": "м2", "м2": "м2"}
EXPORT_STATES = [("pending", "Ждёт выгрузки"), ("done", "Выгружен"), ("dry", "Вхолостую"),
                 ("error", "Ошибка выгрузки"), ("skip", "Не выгружается: создан до включения")]
# Подпапки категорий внутри корневой группы товаров «Из Odoo» в МоёмСкладе (2026-12-12)
MS_SUBFOLDERS = {
    "vent": "Зонты вентиляционные",
    "dobor": "Доборные элементы",
    "plate": "Пластины (лазерная резка)",
    "fence3d": "3D-забор",
    "ebk": "Элементы безопасности кровли (ЭБК)",
    "gutter": "Водосточная система",
    "bolt": "Фундаментные болты",
    "zk": "Закладные детали МН",
    "kolodec": "Изделия колодцев (ТПР)",
    "service": "Услуги",
    "metal": "Прочее",
}


class MsWriteError(Exception):
    pass


def meta(kind, mid, path=None):
    return {"meta": {"href": API + (path or "entity/%s/%s" % (kind, mid)), "type": kind,
                     "mediaType": "application/json"}}


class SaleOrderMsExport(models.Model):
    _inherit = "sale.order"

    pmk_ms_from_odoo = fields.Boolean("Сделан в Odoo", copy=False, readonly=True,
                                      help="Счёт создан в Odoo и выгружается в МойСклад: главный — Odoo.")
    pmk_ms_export_state = fields.Selection(EXPORT_STATES, "Выгрузка в МойСклад", copy=False, readonly=True,
                                           index=True)
    pmk_ms_export_note = fields.Char("Выгрузка: подробности", copy=False, readonly=True)
    pmk_ms_export_at = fields.Datetime("Выгружен", copy=False, readonly=True)

    # ─── Очередь ────────────────────────────────────────────────────────
    def _pmk_ms_exportable(self):
        """Счёт, сделанный в Odoo: не пришёл из МС и не прежняя редакция."""
        self.ensure_one()
        return (self.pmk_ms_from_odoo or not self.pmk_ms_id) and not self.pmk_is_revision

    def _pmk_ms_queue(self):
        for order in self.sudo():
            if order._pmk_ms_exportable() and order.pmk_ms_export_state not in ("pending", "skip"):
                super(SaleOrderMsExport, order).write({"pmk_ms_from_odoo": True, "pmk_ms_export_state": "pending"})

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders.filtered(lambda o: not o.pmk_ms_id)._pmk_ms_queue()
        return orders

    def write(self, vals):
        res = super().write(vals)
        if EXPORT_FIELDS & set(vals) and not self.env.context.get("pmk_ms_sync"):
            self.filtered("pmk_ms_from_odoo")._pmk_ms_queue()
        return res

    # ─── Ручная отправка по кнопке «Отправить в МойСклад» (2026-12-12) ──
    def action_pmk_send_to_moysklad(self):
        """Отправить собранный счёт в МойСклад (или обновить уже выгруженный).

        Чтобы нумерация МоегоСклада никогда не сбивалась:
          • при первой отправке (POST) поле `name` НЕ передаётся — МойСклад сам
            выдаёт следующий свободный сквозной номер и возвращает его в ответе;
          • полученный номер тут же прописывается в `sale.order.name` в Odoo;
          • при повторной отправке (PUT) обновляются строки/цены/клиент, номер прежний.
        На нейтрализованной тестовой копии (odoo_stage) запись в МС жёстко заблокирована.
        """
        self.ensure_one()
        if self.pmk_is_revision:
            raise UserError(_("Нельзя отправлять в МойСклад архивную редакцию счёта."))
        if self.state == "cancel":
            raise UserError(_("Нельзя отправлять в МойСклад отменённый счёт."))
        if self.pmk_ms_id and not self.pmk_ms_from_odoo:
            raise UserError(_("Этот счёт уже пришёл из МоегоСклада — повторная выгрузка не требуется."))

        lines = self.order_line.filtered(lambda l: not l.display_type)
        if not lines:
            raise UserError(_("В счёте нет позиций — добавьте изделия перед отправкой в МойСклад."))
        if not self.partner_id:
            raise UserError(_("Укажите контрагента перед отправкой в МойСклад."))
        if not self.pmk_org_id:
            raise UserError(_("Укажите организацию перед отправкой в МойСклад."))

        Param = self.env["ir.config_parameter"].sudo()
        is_neutralized = Param.get_param("database.is_neutralized") in ("True", "true", "1")
        mode = Param.get_param(MODE_PARAM) or "off"
        token = Param.get_param("pmk_moysklad.token")
        live = (mode == "live") and not is_neutralized

        # Отмечаем счёт как созданный в Odoo, чтобы синхронизация МС → Odoo не перетёрла его строки.
        if not self.pmk_ms_from_odoo:
            super(SaleOrderMsExport, self.sudo()).write({"pmk_ms_from_odoo": True})

        if not live:
            zero_cnt = len(lines.filtered(lambda l: not (l.price_unit or 0.0)))
            warn_zero = f" (внимание: {zero_cnt} поз. с ценой 0)" if zero_cnt else ""
            action_lbl = "обновили бы" if self.pmk_ms_id else "создали бы с автономером МС"
            reason = "тестовая копия" if is_neutralized else "режим выгрузки не live"
            msg = (
                f"Вхолостую ({reason}, в боевой МойСклад не записано): {action_lbl}, "
                f"{len(lines)} поз. на {self.amount_total:,.2f} ₽{warn_zero}."
            ).replace(",", " ")
            self.sudo().message_post(body=msg)
            super(SaleOrderMsExport, self.sudo()).write({
                "pmk_ms_export_state": "dry",
                "pmk_ms_export_note": msg[:250],
            })
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Проверка отправки в МойСклад (вхолостую)"),
                    "message": msg,
                    "type": "info",
                    "sticky": False,
                    "next": {"type": "ir.actions.act_window_close"},
                },
            }

        if not token:
            raise UserError(_("Не задан токен API МоегоСклада (pmk_moysklad.token)."))

        ms = self.env["pmk.moysklad"].sudo()
        cache = {}
        was_created = not bool(self.pmk_ms_id)
        try:
            self.sudo()._pmk_ms_export_one(ms, "live", cache, auto_number=True)
        except MsWriteError as exc:
            super(SaleOrderMsExport, self.sudo()).write({
                "pmk_ms_export_state": "error",
                "pmk_ms_export_note": str(exc)[:250],
            })
            raise UserError(_("Не удалось отправить счёт в МойСклад: %s") % exc) from exc

        title = _("Счёт № %s создан в МоёмСкладе") % self.name if was_created else _("Счёт № %s обновлён в МоёмСкладе") % self.name
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": title,
                "message": self.pmk_ms_export_note or "",
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    # ─── Крон ───────────────────────────────────────────────────────────
    @api.model
    def _cron_ms_export(self):
        mode = self.env["ir.config_parameter"].sudo().get_param(MODE_PARAM) or "off"
        if mode not in ("dry", "live"):
            return
        if mode == "live":
            Param = self.env["ir.config_parameter"].sudo()
            since = Param.get_param(SINCE_PARAM)
            if not since:
                since = fields.Datetime.to_string(fields.Datetime.now())
                Param.set_param(SINCE_PARAM, since)
            old = self.sudo().search([("pmk_ms_export_state", "=", "pending"), ("create_date", "<", since)])
            if old:
                super(SaleOrderMsExport, old).write({
                    "pmk_ms_export_state": "skip",
                    "pmk_ms_export_note": "создан до включения выгрузки (%s) — в МС не переносим" % since[:16]})
        orders = self.sudo().search([("pmk_ms_export_state", "=", "pending")], limit=BATCH, order="id")
        if not orders:
            return
        ms = self.env["pmk.moysklad"].sudo()
        cache = {}
        for order in orders:
            try:
                with self.env.cr.savepoint():
                    order._pmk_ms_export_one(ms, mode, cache)
            except Exception as exc:  # noqa: BLE001 — один счёт не останавливает очередь
                _logger.warning("pmk_moysklad: выгрузка %s не вышла: %s", order.name, exc)
                super(SaleOrderMsExport, order).write({
                    "pmk_ms_export_state": "error", "pmk_ms_export_note": str(exc)[:250]})
            ms._ms_commit()

    def _pmk_ms_export_one(self, ms, mode, cache, auto_number=False):
        self.ensure_one()
        dry = mode != "live"
        notes = []
        body = self._pmk_ms_payload(ms, dry, cache, notes, auto_number=auto_number)
        if dry:
            text = "Вхолостую (в МС не записано): %s %s «%s», %s строк(и) на %.2f ₽%s" % (
                "обновили бы" if self.pmk_ms_id else "создали бы", "счёт",
                body.get("name") or "(автономер МС)",
                len(body.get("positions", [])), self.amount_total, ("; " + "; ".join(notes)) if notes else "")
            self.message_post(body=text)
            super(SaleOrderMsExport, self).write({"pmk_ms_export_state": "dry", "pmk_ms_export_note": text[:250]})
            return
        if self.pmk_ms_id:
            ms._ms_write("PUT", "entity/invoiceout/%s" % self.pmk_ms_id, body)
            what = "обновлён"
        else:
            row = ms._ms_write("POST", "entity/invoiceout", body)
            upd = {"pmk_ms_id": row["id"], "pmk_ms_updated": row.get("updated")}
            ms_name = (row.get("name") or "").strip()
            if auto_number and ms_name and ms_name != self.name:
                old_name = self.name
                upd["name"] = ms_name
                notes.insert(0, "присвоен номер МС %s (был %s)" % (ms_name, old_name))
            super(SaleOrderMsExport, self.with_context(pmk_ms_sync=True)).write(upd)
            what = "создан"
        if body.get("state"):
            super(SaleOrderMsExport, self).write({"pmk_ms_state": STATE_CANCEL if self.state == "cancel"
                                                  else STATE_ODOO})
        note = "Счёт %s в МоёмСкладе%s" % (what, ("; " + "; ".join(notes)) if notes else "")
        self.message_post(body=note)
        super(SaleOrderMsExport, self).write({"pmk_ms_export_state": "done", "pmk_ms_export_note": note[:250],
                                              "pmk_ms_export_at": fields.Datetime.now()})

    def _pmk_ms_push_state(self, state_name):
        """Установить статус счёта в МоёмСкладе (Оплачен / Предоплата получена / Постоплата).
        Выполняется безопасно: ошибки сети/МС не мешают сохранить оплату в Odoo.
        На нейтрализованной тестовой копии (odoo_stage) в боевой МС не пишем."""
        self.ensure_one()
        if not self.pmk_ms_id or not state_name:
            return False
        if self.pmk_ms_state == state_name:
            return True
        if self.env["ir.config_parameter"].sudo().get_param("database.is_neutralized"):
            super(SaleOrderMsExport, self.sudo().with_context(pmk_ms_sync=True)).write({"pmk_ms_state": state_name})
            return True
        try:
            ms = self.env["pmk.moysklad"].sudo()
            cache = {}
            st = ms._ms_invoice_state(state_name, cache)
            if not st:
                return False
            ms._ms_write("PUT", "entity/invoiceout/%s" % self.pmk_ms_id, {"state": st})
            super(SaleOrderMsExport, self.sudo().with_context(pmk_ms_sync=True)).write({"pmk_ms_state": state_name})
            return True
        except Exception:
            _logger.warning(
                "МойСклад: не удалось выставить статус '%s' у счёта %s (%s)",
                state_name, self.name, self.pmk_ms_id, exc_info=True,
            )
            return False

    # ─── Документ МС ────────────────────────────────────────────────────
    def _pmk_ms_payload(self, ms, dry, cache, notes, auto_number=False):
        self.ensure_one()
        org = self.pmk_org_id
        if not org or not org.pmk_ms_id:
            raise MsWriteError("у организации счёта нет связи с МоимСкладом")
        # Статус: при создании — «Из Odoo», отмена — «Не актуальна», вернули из отмены — снова
        # «Из Odoo». Иначе не трогаем: «Оплачен» и прочие ставит Владимир в МС.
        want = None
        if self.state == "cancel":
            want = STATE_CANCEL if self.pmk_ms_state != STATE_CANCEL or not self.pmk_ms_id else None
        elif not self.pmk_ms_id or self.pmk_ms_state == STATE_CANCEL:
            want = STATE_ODOO
        state = ms._ms_invoice_state(want, cache) if want else None
        agent = self._pmk_ms_agent(ms, dry, cache, notes)
        day = (self.date_order or fields.Datetime.now())
        regime = org._pmk_regime_at(day.date())
        rate = int(rg.RATES[regime.regime]) if regime else 0
        positions = []
        long_names = []
        for line in self.order_line.filtered(lambda l: not l.display_type).sorted("sequence"):
            name = (line.name or "").strip() or "Позиция"
            if len(name) > 255:
                long_names.append(name)
            icon_key = getattr(line, "pmk_line_icon_key", None) or "metal"
            subfolder = MS_SUBFOLDERS.get(icon_key, "Прочее")
            product = ms._ms_product(
                name[:255], self._pmk_ms_uom(line), dry, cache, notes, subfolder=subfolder,
            )
            pos = {"quantity": line.product_uom_qty, "price": round(line.price_unit * 100),
                   "discount": line.discount or 0, "vat": rate, "vatEnabled": bool(rate),
                   "assortment": product}
            positions.append(pos)
        description = "Счёт из Odoo" + (" · сделка %s" % self.opportunity_id.display_name
                                        if self.opportunity_id else "")
        if self.note:
            description += "\n" + str(self.note)
        if long_names:
            description += "\nПолные названия строк: " + "; ".join(long_names)
        body = {
            "moment": (day + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S"),  # МС — московское
            "organization": meta("organization", org.pmk_ms_id),
            "agent": agent,
            "vatEnabled": bool(rate),
            "vatIncluded": True,
            "description": description[:4000],
            "positions": positions,
        }
        # При первой отправке с автонумерацией МС поле `name` не передаём —
        # МойСклад сам выдаст следующий свободный номер без конфликтов.
        if self.pmk_ms_id or not auto_number:
            body["name"] = self.name
        if state:
            body["state"] = state
        return body

    def _pmk_ms_uom(self, line):
        name = (line.product_uom_id.name or "").strip().lower()
        return UOM_MS.get(name, "шт")

    def _pmk_ms_agent(self, ms, dry, cache, notes):
        partner = self.partner_id.commercial_partner_id
        if partner.pmk_ms_id:
            return meta("counterparty", partner.pmk_ms_id)
        inn = (partner.vat or "").strip()
        if inn:
            rows = ms._ms_get("entity/counterparty", {"filter": "inn=%s" % inn, "limit": 1}).get("rows", [])
            if rows:
                if not dry:
                    self._pmk_ms_link_partner(partner, rows[0]["id"])
                return meta("counterparty", rows[0]["id"])
        elif ";" not in (partner.name or ""):
            # Без ИНН — только точное название; не нашли — не заводим: в МС был бы дубль без ИНН
            # (в Odoo бывают старые карточки-двойники без ИНН — ГЕО-ИНВЕСТ на копии, 22.10.2026).
            rows = ms._ms_get("entity/counterparty", {"filter": "name=%s" % partner.name, "limit": 1}).get("rows", [])
            if rows:
                if not dry:
                    self._pmk_ms_link_partner(partner, rows[0]["id"])
                return meta("counterparty", rows[0]["id"])
        if not inn:
            raise MsWriteError("у клиента «%s» нет ИНН, а в МоёмСкладе такого нет — выберите в счёте "
                               "карточку клиента с ИНН или впишите ИНН" % partner.display_name)
        notes.append("контрагент «%s» новый — заведён в МС" % partner.display_name if not dry
                     else "контрагента «%s» в МС нет — завели бы" % partner.display_name)
        if dry:
            return meta("counterparty", "dry-new")
        body = {"name": partner.name, "inn": inn,
                "companyType": "legal" if len(inn) == 10 else (
                    "entrepreneur" if (partner.name or "").upper().startswith("ИП") else "individual")}
        row = ms._ms_write("POST", "entity/counterparty", body)
        self._pmk_ms_link_partner(partner, row["id"])
        return meta("counterparty", row["id"])

    def _pmk_ms_link_partner(self, partner, mid):
        """Карточке — id МС, если он не занят другой карточкой (двойники в Odoo бывают)."""
        Partner = self.env["res.partner"].sudo().with_context(active_test=False)
        if not Partner.search_count([("pmk_ms_id", "=", mid), ("id", "!=", partner.id)], limit=1):
            partner.sudo().pmk_ms_id = mid


class PmkMoyskladWrite(models.AbstractModel):
    _inherit = "pmk.moysklad"

    @api.model
    def _ms_write(self, method, path, body):
        """POST/PUT в МойСклад. Только из выгрузки счетов (режим live)."""
        token = self.env["ir.config_parameter"].sudo().get_param("pmk_moysklad.token")
        if not token:
            raise MsWriteError("нет токена МоегоСклада")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        for attempt in range(5):
            req = urllib.request.Request(API + path, data=data, method=method, headers={
                "Authorization": "Bearer " + token, "Accept-Encoding": "gzip",
                "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                if e.code == 429 or e.code >= 500:
                    time.sleep(2 + attempt * 3)
                    continue
                detail = e.read()[:400].decode("utf-8", "replace")
                try:
                    detail = "; ".join(x.get("error", "") for x in json.loads(detail).get("errors", []))
                except ValueError:
                    pass
                raise MsWriteError("МойСклад ответил %s: %s" % (e.code, detail)) from e
        raise MsWriteError("МойСклад не отвечает")

    @api.model
    def _ms_invoice_state(self, name, cache):
        states = cache.get("states")
        if states is None:
            data = self._ms_get("entity/invoiceout/metadata")
            states = cache["states"] = {s["name"]: s["id"] for s in data.get("states", [])}
        if name not in states:
            raise MsWriteError("в МоёмСкладе нет статуса счёта «%s»" % name)
        return meta("state", states[name], "entity/invoiceout/metadata/states/%s" % states[name])

    @api.model
    def _ms_uom(self, name, cache):
        uoms = cache.setdefault("uoms", {})
        if name not in uoms:
            rows = self._ms_get("entity/uom", {"filter": "name=%s" % name, "limit": 1}).get("rows", [])
            uoms[name] = rows[0]["id"] if rows else False
        return uoms[name]

    @api.model
    def _ms_odoo_folder(self, dry, cache):
        """ID группы товаров «Из Odoo» в МС: из параметра, иначе ищем/создаём автоматически."""
        if cache.get("odoo_folder"):
            return cache["odoo_folder"]
        Param = self.env["ir.config_parameter"].sudo()
        folder = Param.get_param(FOLDER_PARAM)
        if not folder:
            rows = self._ms_get("entity/productfolder", {"filter": "name=%s" % STATE_ODOO, "limit": 1}).get("rows", [])
            if rows:
                folder = rows[0]["id"]
                if not dry:
                    Param.set_param(FOLDER_PARAM, folder)
            elif dry:
                folder = "dry-folder"
            else:
                row = self._ms_write("POST", "entity/productfolder", {"name": STATE_ODOO})
                folder = row["id"]
                Param.set_param(FOLDER_PARAM, folder)
        cache["odoo_folder"] = folder
        return folder

    @api.model
    def _ms_odoo_subfolder(self, subfolder_name, dry, cache):
        """ID подпапки категории внутри «Из Odoo»: ищем по имени + родителю или создаём."""
        root_id = self._ms_odoo_folder(dry, cache)
        if not subfolder_name:
            return root_id
        subs = cache.setdefault("odoo_subfolders", {})
        if subfolder_name in subs:
            return subs[subfolder_name]
        rows = self._ms_get(
            "entity/productfolder", {"filter": "name=%s" % subfolder_name, "limit": 20},
        ).get("rows", [])
        for r in rows:
            parent_href = ((r.get("productFolder") or {}).get("meta") or {}).get("href") or ""
            if parent_href.rstrip("/").endswith("/" + str(root_id)):
                subs[subfolder_name] = r["id"]
                return r["id"]
        if dry:
            subs[subfolder_name] = "dry-sub"
            return subs[subfolder_name]
        row = self._ms_write("POST", "entity/productfolder", {
            "name": subfolder_name,
            "productFolder": meta("productfolder", root_id),
        })
        subs[subfolder_name] = row["id"]
        return row["id"]

    @api.model
    def _ms_product(self, name, uom, dry, cache, notes, subfolder=None):
        """Товар МС по точному названию; нет — создаём в группе «Из Odoo / <Категория>»."""
        products = cache.setdefault("products", {})
        if name in products:
            return products[name]
        rows = []
        if ";" not in name:  # «;» — разделитель условий фильтра МС: такие названия не ищем
            rows = self._ms_get("entity/product", {"filter": "name=%s" % name, "limit": 1}).get("rows", [])
        if rows:
            products[name] = meta("product", rows[0]["id"])
            return products[name]
        folder = self._ms_odoo_subfolder(subfolder, dry, cache) if subfolder else self._ms_odoo_folder(dry, cache)
        folder_lbl = "%s / %s" % (STATE_ODOO, subfolder) if subfolder else STATE_ODOO
        if dry:
            notes.append("новый товар «%s» — завели бы в группе «%s»" % (name[:60], folder_lbl))
            products[name] = meta("product", "dry-new")
            return products[name]
        body = {"name": name, "productFolder": meta("productfolder", folder)}
        uom_id = self._ms_uom(uom, cache)
        if uom_id:
            body["uom"] = meta("uom", uom_id)
        row = self._ms_write("POST", "entity/product", body)
        notes.append("новый товар «%s» (%s)" % (name[:60], folder_lbl))
        products[name] = meta("product", row["id"])
        return products[name]


class SaleOrderLineMsExport(models.Model):
    _inherit = "sale.order.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.order_id.filtered("pmk_ms_from_odoo")._pmk_ms_queue()
        return lines

    def write(self, vals):
        res = super().write(vals)
        if {"name", "product_uom_qty", "price_unit", "discount", "product_uom_id", "sequence"} & set(vals):
            self.order_id.filtered("pmk_ms_from_odoo")._pmk_ms_queue()
        return res

    def unlink(self):
        orders = self.order_id.filtered("pmk_ms_from_odoo")
        res = super().unlink()
        orders.exists()._pmk_ms_queue()
        return res
