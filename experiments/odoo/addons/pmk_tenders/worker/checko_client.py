# -*- coding: utf-8 -*-
"""Клиент Checko.ru API v2 — автоподбор телефонов, email и сайта компании по ИНН.

Использует бесплатный/рабочий тариф Checko.ru (/v2/company для ООО и /v2/entrepreneur для ИП).
Кэширует результаты по ИНН в памяти на время цикла синхронизации и ограничивает число запросов
за цикл, чтобы не выбивать дневной лимит.
"""
import logging
import re

import requests

_logger = logging.getLogger(__name__)

CHECKO_COMPANY_URL = "https://api.checko.ru/v2/company"
CHECKO_ENTREPRENEUR_URL = "https://api.checko.ru/v2/entrepreneur"


def _to_list(val):
    if not val:
        return []
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, list):
        return [str(x).strip() for x in val if x and str(x).strip()]
    return []


class CheckoClient:
    def __init__(self, api_key, timeout=15, max_requests_per_run=80):
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self.max_requests = max_requests_per_run
        self._requests_made = 0
        self._cache = {}
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "PMK-Park-ERP/1.0",
        })

    @property
    def enabled(self):
        return bool(self.api_key)

    def find_contacts_by_inn(self, inn):
        """Возвращает словарь {'phones': [...], 'emails': [...], 'website': '...'} или {}."""
        clean_inn = re.sub(r"\D", "", str(inn or ""))
        if not self.enabled or len(clean_inn) not in (10, 12):
            return {}
        if clean_inn in self._cache:
            return self._cache[clean_inn]
        if self._requests_made >= self.max_requests:
            return {}

        url = CHECKO_COMPANY_URL if len(clean_inn) == 10 else CHECKO_ENTREPRENEUR_URL
        self._requests_made += 1
        try:
            resp = self.session.get(
                url,
                params={"key": self.api_key, "inn": clean_inn},
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                _logger.warning("Checko HTTP %s для ИНН %s", resp.status_code, clean_inn)
                self._cache[clean_inn] = {}
                return {}
            payload = resp.json()
        except Exception as exc:
            _logger.warning("Checko ошибка для ИНН %s: %s", clean_inn, exc)
            self._cache[clean_inn] = {}
            return {}

        meta = payload.get("meta") or {}
        if meta.get("status") not in ("ok", None):
            _logger.warning("Checko meta=%s для ИНН %s", meta, clean_inn)
            self._cache[clean_inn] = {}
            return {}

        data = payload.get("data") or {}
        contacts = data.get("Контакты") or {}
        if not isinstance(contacts, dict):
            contacts = {}

        phones = _to_list(contacts.get("Тел"))
        emails = _to_list(contacts.get("Емэйл"))
        websites = _to_list(contacts.get("ВебСайт"))
        website = websites[0] if websites else ""
        if website and not website.startswith(("http://", "https://")):
            website = "https://" + website

        res = {
            "phones": phones[:5],
            "emails": emails[:5],
            "website": website,
        }
        self._cache[clean_inn] = res
        return res
