# -*- coding: utf-8 -*-
"""HTTP-шлюз для фонового воркера pmk_tenders.

Odoo сам не ходит в сеть и не скачивает файлы ТЗ (правило «доработка не
замедляет систему»). Контейнер tenders-worker сам приходит на два адреса:
  - GET  /pmk_tenders/config — забирает настройки (регионы, законы, мин. сумма,
                               ОКПД 2, ключевые и минус-слова, флаг sync_requested);
  - POST /pmk_tenders/ingest — отдаёт найденные контракты и журнал синхронизации.

Защита — секрет в заголовке X-Pmk-Tenders-Token (системный параметр
pmk_tenders.sync_token в Odoo и переменная PMK_TENDERS_TOKEN у воркера).
"""
import hmac
import json
import logging

from odoo import http
from odoo.http import Response, request, route

from ..models.tender_config import PARAM_SYNC_TOKEN

_logger = logging.getLogger(__name__)

CONFIG_PATH = "/pmk_tenders/config"
INGEST_PATH = "/pmk_tenders/ingest"
MAX_BODY = 4 * 1024 * 1024  # 4 МБ на пакет


class PmkTendersController(http.Controller):

    def _check_token(self):
        token = request.env["ir.config_parameter"].sudo().get_param(PARAM_SYNC_TOKEN) or ""
        got = request.httprequest.headers.get("X-Pmk-Tenders-Token", "")
        return bool(token) and hmac.compare_digest(token, got)

    @route(CONFIG_PATH, type="http", auth="public", methods=["GET"],
           csrf=False, save_session=False)
    def pmk_tenders_config(self, **_kw):
        if not self._check_token():
            return Response("forbidden", status=403)
        data = request.env["pmk.tender.config"].sudo().pmk_export_worker_config()
        return Response(json.dumps(data, ensure_ascii=False), content_type="application/json")

    @route(INGEST_PATH, type="http", auth="public", methods=["POST"],
           csrf=False, save_session=False)
    def pmk_tenders_ingest(self, **_kw):
        if not self._check_token():
            return Response("forbidden", status=403)
        raw = request.httprequest.get_data()
        if len(raw) > MAX_BODY:
            return Response("too large", status=413)
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            return Response("bad json", status=400)
        if not isinstance(payload, dict):
            return Response("bad json", status=400)

        result = request.env["pmk.tender"].sudo().pmk_ingest_batch(payload)
        return Response(json.dumps(result, ensure_ascii=False), content_type="application/json")
