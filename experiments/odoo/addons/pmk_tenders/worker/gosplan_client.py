# -*- coding: utf-8 -*-
"""Клиент для ГосПлан REST API v2 (44-ФЗ, 223-ФЗ, 615-ПП)."""
import logging
import re
import time
from datetime import datetime, timedelta, timezone

import requests

_logger = logging.getLogger(__name__)

BASE_URL = "https://v2.gosplan.info"


class GosplanClient:
    def __init__(self, api_key, base_url=BASE_URL, pause_sec=0.18, timeout=25):
        self.base_url = base_url.rstrip("/")
        self.pause_sec = pause_sec
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "apikey": api_key,
            "User-Agent": "PMK-Tenders-Worker/1.0",
        })

    def _get(self, path, params=None):
        url = f"{self.base_url}{path}"
        for attempt in range(4):
            try:
                time.sleep(self.pause_sec)
                resp = self.session.get(url, params=params, timeout=self.timeout)
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code == 429:
                    wait = 2.0 * (attempt + 1)
                    _logger.warning("GosPlan 429 on %s, sleep %.1fs", path, wait)
                    time.sleep(wait)
                    continue
                if resp.status_code == 404:
                    return None
                _logger.warning("GosPlan HTTP %s on %s: %s", resp.status_code, path, resp.text[:200])
                if resp.status_code >= 500:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return None
            except requests.RequestException as exc:
                _logger.warning("GosPlan network error (%s) on %s, attempt %d", exc, path, attempt + 1)
                time.sleep(1.0 * (attempt + 1))
        return None

    def fetch_contracts(self, law, region, published_after, min_price=0.0,
                        subject=None, classifier=None, limit=100, max_pages=5):
        """Загружает контракты по одному региону (ограничение API: не более 1 региона в запросе)."""
        endpoint = {
            "44": "/fz44/contracts",
            "223": "/fz223/contracts",
            "615": "/pprf615/contracts",
        }[law]

        results = []
        for page in range(max_pages):
            params = [
                ("region", int(region)),
                ("published_after", published_after),
                ("limit", limit),
                ("skip", page * limit),
            ]
            if min_price and min_price > 0:
                params.append(("price_ge", min_price))
            if subject and law in ("44", "223"):
                params.append(("subject", subject))
            if classifier and law in ("44", "223"):
                params.append(("classifier", classifier))

            batch = self._get(endpoint, params=params)
            if not isinstance(batch, list) or not batch:
                break
            results.extend(batch)
            if len(batch) < limit:
                break
        return results

    def fetch_purchase_details(self, law, purchase_number):
        if not purchase_number:
            return None
        if law == "44":
            return self._get(f"/fz44/purchases/{purchase_number}/notification")
        if law == "223":
            return self._get(f"/fz223/purchases/{purchase_number}")
        if law == "615":
            return self._get(f"/pprf615/purchases/{purchase_number}")
        return None

    def fetch_contract_detail(self, law, reg_num):
        if not reg_num:
            return None
        if law == "44":
            return self._get(f"/fz44/contracts/{reg_num}/contract")
        if law == "223":
            return self._get(f"/fz223/contracts/{reg_num}/contract")
        if law == "615":
            return self._get(f"/pprf615/contracts/{reg_num}")
        return None

    @staticmethod
    def extract_attachments(obj):
        """Рекурсивно извлекает пары (file_name, url) на filestore zakupki.gov.ru из JSON ЕИС."""
        found = {}

        def walk(node):
            if isinstance(node, dict):
                url = node.get("url") or node.get("fileUrl") or node.get("href")
                name = node.get("fileName") or node.get("file_name") or node.get("docDescription") or ""
                if isinstance(url, str) and "zakupki.gov.ru" in url and "filestore" in url:
                    if url not in found:
                        found[url] = str(name).strip() or "Документ"
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(obj)
        return [{"file_name": name, "file_url": url} for url, name in found.items()]

    @staticmethod
    def extract_winner_info(law, contract_item, contract_detail=None):
        """Извлекает ИНН и наименование победителя из карточки контракта и его детализации."""
        inn = ""
        name = ""

        if law == "615":
            inn = str(contract_item.get("contractor") or "")
        else:
            suppliers = contract_item.get("suppliers") or []
            if isinstance(suppliers, list) and suppliers:
                inn = str(suppliers[0] or "")
            elif isinstance(suppliers, str):
                inn = suppliers

        clean_target_inn = re.sub(r"\D", "", inn)

        def _extract_entity_name_and_inn(node):
            """Рекурсивно ищет имя (shortName/fullName/ФИО ИП) и ИНН внутри ветки поставщика."""
            if isinstance(node, dict):
                node_inn = re.sub(r"\D", "", str(node.get("inn") or node.get("INN") or ""))
                cand = (
                    node.get("shortName")
                    or node.get("fullName")
                    or node.get("organizationName")
                    or node.get("name")
                )
                if isinstance(cand, str) and len(cand.strip()) > 2:
                    if not clean_target_inn or not node_inn or node_inn == clean_target_inn:
                        return node_inn, cand.strip()
                # ИП / физическое лицо (lastName + firstName + middleName)
                last_n = node.get("lastName")
                first_n = node.get("firstName")
                mid_n = node.get("middleName") or ""
                if isinstance(last_n, str) and isinstance(first_n, str) and last_n.strip():
                    fio = " ".join(p.strip() for p in (last_n, first_n, mid_n) if isinstance(p, str) and p.strip())
                    if not clean_target_inn or not node_inn or node_inn == clean_target_inn:
                        return node_inn, f"ИП {fio}"
                for v in node.values():
                    found_inn, found_name = _extract_entity_name_and_inn(v)
                    if found_name:
                        return found_inn or node_inn, found_name
            elif isinstance(node, list):
                for item in node:
                    found_inn, found_name = _extract_entity_name_and_inn(item)
                    if found_name:
                        return found_inn, found_name
            return "", ""

        def _find_supplier_branch(node):
            """Находит ветку suppliersInfo/supplierInfo/contractorInfo на любой глубине (включая source и docs)."""
            if isinstance(node, dict):
                for k, v in node.items():
                    kl = k.lower()
                    if any(w in kl for w in ("supplier", "contractor", "participant")):
                        found_inn, found_name = _extract_entity_name_and_inn(v)
                        if found_name:
                            return found_inn, found_name
                for k, v in node.items():
                    if k in ("attachments", "scanDocuments", "products", "purchaseObjectsInfo"):
                        continue
                    found_inn, found_name = _find_supplier_branch(v)
                    if found_name:
                        return found_inn, found_name
            elif isinstance(node, list):
                for item in node:
                    found_inn, found_name = _find_supplier_branch(item)
                    if found_name:
                        return found_inn, found_name
            return "", ""

        if isinstance(contract_detail, dict):
            found_inn, found_name = _find_supplier_branch(contract_detail)
            if found_name:
                name = found_name
            if not clean_target_inn and found_inn:
                clean_target_inn = found_inn

        return clean_target_inn, name

    @staticmethod
    def extract_winner_contacts(contract_detail):
        """Вытаскивает контактные телефоны и email поставщика/подрядчика из JSON контракта ЕИС."""
        phones = []
        emails = []
        if not isinstance(contract_detail, dict):
            return phones, emails

        def _collect_contacts(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    kl = k.lower()
                    if isinstance(v, str) and v.strip():
                        val = v.strip()
                        if ("phone" in kl or "tel" in kl) and any(ch.isdigit() for ch in val):
                            if val not in phones:
                                phones.append(val)
                        elif "email" in kl or "e-mail" in kl or "mail" in kl:
                            if "@" in val and val not in emails:
                                emails.append(val)
                    else:
                        _collect_contacts(v)
            elif isinstance(node, list):
                for item in node:
                    _collect_contacts(item)

        def _walk_supplier(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    kl = k.lower()
                    if any(w in kl for w in ("supplier", "contractor", "participant")):
                        _collect_contacts(v)
                    elif k not in ("attachments", "scanDocuments", "products", "purchaseObjectsInfo", "customer", "customerInfo", "placer"):
                        _walk_supplier(v)
            elif isinstance(node, list):
                for item in node:
                    _walk_supplier(item)

        _walk_supplier(contract_detail)
        return phones[:5], emails[:5]

    def fetch_supplier_contacts_history(self, supplier_inn):
        """Добирает телефон и email победителя из его прошлых контрактов по 44-ФЗ (с кэшем по ИНН)."""
        clean_inn = re.sub(r"\D", "", str(supplier_inn or ""))
        if not clean_inn:
            return [], []
        if not hasattr(self, "_supplier_contacts_cache"):
            self._supplier_contacts_cache = {}
        if clean_inn in self._supplier_contacts_cache:
            return self._supplier_contacts_cache[clean_inn]

        phones, emails = [], []
        try:
            rows = self._get("/fz44/contracts", params={"supplier": clean_inn, "limit": 3})
            if isinstance(rows, list):
                for row in rows[:3]:
                    rn = str(row.get("reg_num") or "").strip()
                    if not rn:
                        continue
                    detail = self.fetch_contract_detail("44", rn)
                    p_list, e_list = self.extract_winner_contacts(detail)
                    for p in p_list:
                        if p not in phones:
                            phones.append(p)
                    for e in e_list:
                        if e not in emails:
                            emails.append(e)
                    if phones and emails:
                        break
        except Exception as exc:
            _logger.debug("История контактов 44-ФЗ для ИНН %s: %s", clean_inn, exc)

        res = (phones[:5], emails[:5])
        self._supplier_contacts_cache[clean_inn] = res
        return res

    @staticmethod
    def extract_customer_info(contract_item, detail=None):
        inn = re.sub(r"\D", "", str(contract_item.get("customer") or ""))
        name = ""

        def _find_customer(node):
            if isinstance(node, dict):
                for key in ("customer", "customerInfo"):
                    cust = node.get(key)
                    if isinstance(cust, dict):
                        info = cust.get("mainInfo") if isinstance(cust.get("mainInfo"), dict) else cust
                        cand = info.get("shortName") or info.get("fullName") or ""
                        if isinstance(cand, str) and cand.strip():
                            return cand.strip()
                for k, v in node.items():
                    if k in ("attachments", "scanDocuments", "products", "purchaseObjectsInfo", "suppliersInfo"):
                        continue
                    res = _find_customer(v)
                    if res:
                        return res
            elif isinstance(node, list):
                for item in node[:3]:
                    res = _find_customer(item)
                    if res:
                        return res
            return ""

        if isinstance(detail, dict):
            name = _find_customer(detail)
        return inn, str(name).strip()

    @staticmethod
    def since_date(lookback_days):
        dt = datetime.now(timezone.utc) - timedelta(days=max(1, int(lookback_days)))
        return dt.strftime("%Y-%m-%d")
