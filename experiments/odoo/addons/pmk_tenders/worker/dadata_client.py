# -*- coding: utf-8 -*-
"""Клиент DaData (findById/party) для фонового обогащения победителей тендеров по ИНН."""
import logging
import re

import requests

_logger = logging.getLogger(__name__)

DADATA_FIND_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"

STATUS_LABELS = {
    "ACTIVE": "Действующая",
    "LIQUIDATING": "В процессе ликвидации",
    "LIQUIDATED": "Ликвидирована",
    "BANKRUPT": "Банкротство",
    "REORGANIZING": "Реорганизация",
}


class DaDataClient:
    def __init__(self, api_key, timeout=10):
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self._cache = {}
        self.session = requests.Session()
        if self.api_key:
            self.session.headers.update({
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Token {self.api_key}",
            })

    def find_by_inn(self, inn):
        clean = re.sub(r"\D", "", str(inn or ""))
        if not self.api_key or len(clean) not in (10, 12):
            return {}
        if clean in self._cache:
            return self._cache[clean]

        result = {}
        try:
            resp = self.session.post(DADATA_FIND_URL, json={"query": clean}, timeout=self.timeout)
            if resp.status_code == 200:
                suggestions = (resp.json() or {}).get("suggestions") or []
                if suggestions:
                    result = self._parse_party(suggestions[0].get("data") or {})
            else:
                _logger.warning("DaData HTTP %s for INN %s", resp.status_code, clean)
        except requests.RequestException as exc:
            _logger.warning("DaData request failed for INN %s: %s", clean, exc)

        self._cache[clean] = result
        return result

    @staticmethod
    def _parse_party(data):
        if not isinstance(data, dict):
            return {}
        mgmt = data.get("management") or {}
        dir_name = (mgmt.get("name") or "").strip()
        dir_post = (mgmt.get("post") or "").strip()
        director = f"{dir_name} ({dir_post})" if (dir_name and dir_post) else dir_name

        state_code = ((data.get("state") or {}).get("status") or "").upper()
        status_label = STATUS_LABELS.get(state_code, state_code)

        address = ((data.get("address") or {}).get("value") or "").strip()

        phones = []
        for p in (data.get("phones") or []):
            val = p.get("value") if isinstance(p, dict) else (str(p) if p else "")
            if val and val.strip() and val.strip() not in phones:
                phones.append(val.strip())

        emails = []
        for e in (data.get("emails") or []):
            val = e.get("value") if isinstance(e, dict) else (str(e) if e else "")
            if val and val.strip() and val.strip() not in emails:
                emails.append(val.strip())

        return {
            "winner_kpp": (data.get("kpp") or "").strip(),
            "winner_ogrn": (data.get("ogrn") or "").strip(),
            "winner_address": address,
            "winner_director": director,
            "winner_status": status_label,
            "winner_okved": (data.get("okved") or "").strip(),
            "winner_phones": phones,
            "winner_emails": emails,
        }
