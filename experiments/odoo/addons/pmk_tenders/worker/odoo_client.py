# -*- coding: utf-8 -*-
"""Клиент обмена с Odoo (/pmk_tenders/config и /pmk_tenders/ingest)."""
import logging

import requests

_logger = logging.getLogger(__name__)


class OdooTenderClient:
    def __init__(self, base_url, sync_token, timeout=30):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "X-Pmk-Tenders-Token": sync_token,
            "Content-Type": "application/json",
        })

    def get_config(self):
        url = f"{self.base_url}/pmk_tenders/config"
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def ingest_batch(self, items, config_id=None, sync_status=None, sync_log=None):
        url = f"{self.base_url}/pmk_tenders/ingest"
        payload = {"items": items}
        if config_id:
            payload["config_id"] = config_id
        if sync_status:
            payload["sync_status"] = sync_status
        if sync_log is not None:
            payload["sync_log"] = sync_log
        resp = self.session.post(url, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()
