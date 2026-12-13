# -*- coding: utf-8 -*-
"""Фоновый воркер мониторинга победителей тендеров ДФО (44-ФЗ, 223-ФЗ, 615-ПП).

Запуск:
  - В постоянном режиме (в Docker): python3 worker.py
  - Разовый прогон (для теста):      python3 worker.py --once

Переменные окружения:
  ODOO_URL           — внутренний адрес Odoo, например http://odoo:8069
  PMK_TENDERS_TOKEN  — секрет (должен совпадать с ir.config_parameter pmk_tenders.sync_token)
  GOSPLAN_API_KEY    — ключ v2.gosplan.info
  SYNC_HOUR_UTC      — час ежедневного автозапуска по UTC (по умолчанию 19 = 05:00 по Хабаровску)
  VERIFY_EIS_SSL     — "1" (по умолчанию) или "0", если не установлен корневой сертификат Минцифры
"""
import argparse
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone

from checko_client import CheckoClient
from dadata_client import DaDataClient
from doc_scanner import DocumentScanner, find_keywords_in_text
from gosplan_client import GosplanClient
from odoo_client import OdooTenderClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
_logger = logging.getLogger("pmk_tenders.worker")


def _has_excluded_okpd2(codes, exclude_prefixes):
    if not codes or not exclude_prefixes:
        return False
    for code in codes:
        c = str(code).strip()
        for pref in exclude_prefixes:
            if c.startswith(pref):
                return True
    return False


def _has_minus_word(text, minus_words):
    if not text or not minus_words:
        return False
    low = text.lower()
    return any(mw in low for mw in minus_words if mw)


def _build_eis_url(law, reg_num, purchase_number):
    if law == "44" and reg_num:
        return f"https://zakupki.gov.ru/epz/contract/contractCard/common-info.html?reestrNumber={reg_num}"
    if law == "223" and purchase_number:
        return f"https://zakupki.gov.ru/epz/order/notice/notice223/common-info.html?noticeInfoId={purchase_number}"
    if law == "615" and purchase_number:
        return f"https://zakupki.gov.ru/epz/order/notice/ea615/view/common-info.html?regNumber={purchase_number}"
    return ""


def run_sync_cycle(odoo, gosplan, verify_eis_ssl=True):
    cfg = odoo.get_config()
    if not cfg.get("active"):
        _logger.info("Конфигурация pmk.tender.config не активна — пропуск.")
        return

    config_id = cfg.get("config_id")
    regions = cfg.get("regions") or [3, 14, 25, 27, 28, 41, 49, 65, 75, 79, 87]
    laws = cfg.get("laws") or ["44", "223", "615"]
    min_price = float(cfg.get("min_price") or 0.0)
    lookback_days = int(cfg.get("lookback_days") or 3)
    okpd2_include = cfg.get("okpd2_include") or []
    okpd2_exclude = cfg.get("okpd2_exclude") or []
    keywords = cfg.get("keywords") or []
    minus_words = cfg.get("minus_words") or []
    scan_attachments = bool(cfg.get("scan_attachments", True))
    max_attachment_mb = int(cfg.get("max_attachment_mb") or 25)

    since = gosplan.since_date(lookback_days)
    dadata_key = os.environ.get("DADATA_API_KEY") or cfg.get("dadata_api_key") or ""
    dadata = DaDataClient(api_key=dadata_key)
    checko_key = os.environ.get("CHECKO_API_KEY") or cfg.get("checko_api_key") or ""
    checko = CheckoClient(api_key=checko_key)
    scanner = DocumentScanner(max_mb=max_attachment_mb, verify_ssl=verify_eis_ssl)
    log_lines = [
        f"Старт синхронизации: с {since}, регионы={regions}, законы={laws}, мин.сумма={min_price:,.0f} ₽",
    ]
    _logger.info(log_lines[0])

    # Базовые поисковые стемы для первичного отбора по subject (чтобы не выкачивать все контракты региона)
    primary_terms = keywords[:10] if keywords else ["кровл", "фасад", "металлоконструкц"]

    candidates = {}  # (law, reg_num) -> contract dict
    for law in laws:
        for region in regions:
            if law == "615":
                # В 615-ПП предмет в списке контрактов часто пустой — забираем все контракты региона с price_ge
                rows = gosplan.fetch_contracts("615", region, since, min_price=min_price)
                for row in rows:
                    rn = str(row.get("reg_num") or "")
                    if rn:
                        candidates.setdefault((law, rn), row)
            else:
                # 1) Отбор по целевым ОКПД 2
                for code in okpd2_include:
                    rows = gosplan.fetch_contracts(law, region, since, min_price=min_price, classifier=code)
                    for row in rows:
                        rn = str(row.get("reg_num") or "")
                        if rn:
                            candidates.setdefault((law, rn), row)
                # 2) Добор по основным ключевым словам в предмете
                for term in primary_terms:
                    if len(term) < 3:
                        continue
                    rows = gosplan.fetch_contracts(law, region, since, min_price=min_price, subject=term)
                    for row in rows:
                        rn = str(row.get("reg_num") or "")
                        if rn:
                            candidates.setdefault((law, rn), row)

    log_lines.append(f"Собрано уникальных кандидатов до фильтрации: {len(candidates)}")
    _logger.info(log_lines[-1])

    ready_items = []
    skipped_minus = 0
    skipped_okpd = 0

    for (law, reg_num), item in candidates.items():
        codes = item.get("okpd2") or item.get("classifiers") or item.get("subject_codes") or []
        if isinstance(codes, str):
            codes = [codes]

        if _has_excluded_okpd2(codes, okpd2_exclude):
            skipped_okpd += 1
            continue

        subject = str(item.get("subject") or "").strip()
        purchase_number = str(item.get("purchase_number") or "").strip()

        # Для 615-ПП и для проверки вложений подтягиваем связанную закупку
        purchase_detail = None
        if purchase_number and (law == "615" or scan_attachments):
            purchase_detail = gosplan.fetch_purchase_details(law, purchase_number)
            if not subject and isinstance(purchase_detail, dict):
                subject = str(purchase_detail.get("object_info") or "").strip()

        if _has_minus_word(subject, minus_words):
            skipped_minus += 1
            continue

        subj_matched, _ = find_keywords_in_text(subject, keywords)

        # Извлекаем вложения и сканируем ТЗ / сметы
        attachments = gosplan.extract_attachments(purchase_detail) if purchase_detail else []
        doc_scan = {"docs": [], "matched_keywords": [], "snippets": ""}
        if scan_attachments and attachments:
            doc_scan = scanner.scan_attachments(attachments, keywords)

        all_matched = list(dict.fromkeys(subj_matched + doc_scan["matched_keywords"]))

        # Если контракт по 615-ПП и вообще нет совпадений ни в предмете, ни в ТЗ — пропускаем
        if keywords and not all_matched:
            continue

        # Подтягиваем наименование, контакты из ЕИС, Checko.ru и реквизиты из DaData по ИНН
        contract_detail = gosplan.fetch_contract_detail(law, reg_num)
        winner_inn, winner_name = gosplan.extract_winner_info(law, item, contract_detail)
        customer_inn, customer_name = gosplan.extract_customer_info(item, contract_detail)
        eis_phones, eis_emails = gosplan.extract_winner_contacts(contract_detail)
        dd = dadata.find_by_inn(winner_inn) if winner_inn else {}
        ch = checko.find_contacts_by_inn(winner_inn) if winner_inn else {}

        all_phones = list(dict.fromkeys(eis_phones + (ch.get("phones") or []) + (dd.get("winner_phones") or [])))
        all_emails = list(dict.fromkeys(eis_emails + (ch.get("emails") or []) + (dd.get("winner_emails") or [])))
        # Если ни текущий контракт, ни Checko не дали телефон/email — пробуем прошлые контракты 44-ФЗ
        if winner_inn and (not all_phones or not all_emails):
            hist_p, hist_e = gosplan.fetch_supplier_contacts_history(winner_inn)
            all_phones = list(dict.fromkeys(all_phones + hist_p))
            all_emails = list(dict.fromkeys(all_emails + hist_e))

        ready_items.append({
            "law": law,
            "reg_num": reg_num,
            "purchase_number": purchase_number,
            "region_code": str(item.get("region") or "").zfill(2),
            "published_at": item.get("published_at") or "",
            "price": float(item.get("price") or 0.0),
            "subject": subject,
            "okpd2_codes": ", ".join(str(c) for c in codes[:10]),
            "customer_inn": customer_inn,
            "customer_name": customer_name,
            "winner_inn": winner_inn,
            "winner_name": winner_name,
            "winner_kpp": dd.get("winner_kpp") or "",
            "winner_ogrn": dd.get("winner_ogrn") or "",
            "winner_address": dd.get("winner_address") or "",
            "winner_director": dd.get("winner_director") or "",
            "winner_status": dd.get("winner_status") or "",
            "winner_okved": dd.get("winner_okved") or "",
            "winner_phones": ", ".join(all_phones[:5]),
            "winner_emails": ", ".join(all_emails[:5]),
            "winner_website": ch.get("website") or "",
            "dadata_enriched": bool(dd),
            "matched_keywords": ", ".join(all_matched),
            "matched_in_docs": bool(doc_scan["matched_keywords"]),
            "match_snippets": doc_scan["snippets"],
            "eis_url": _build_eis_url(law, reg_num, purchase_number),
            "docs": doc_scan["docs"],
        })

    log_lines.append(
        f"Отфильтровано: okpd_exclude={skipped_okpd}, minus_words={skipped_minus}; "
        f"целевых контрактов к загрузке: {len(ready_items)}"
    )
    _logger.info(log_lines[-1])

    # Отправляем в Odoo пакетами по 50 записей
    total_created = 0
    total_updated = 0
    batch_size = 50
    for i in range(0, max(1, len(ready_items)), batch_size):
        chunk = ready_items[i:i + batch_size]
        is_last = (i + batch_size >= len(ready_items))
        res = odoo.ingest_batch(
            chunk,
            config_id=config_id if is_last else None,
            sync_status="ok" if is_last else None,
            sync_log="\n".join(log_lines) if is_last else None,
        )
        total_created += int(res.get("created", 0))
        total_updated += int(res.get("updated", 0))

    _logger.info("Синхронизация завершена: создано=%d, обновлено=%d", total_created, total_updated)
    enrich_pending_tenders(odoo, gosplan, cfg=cfg, dadata=dadata, checko=checko)


def enrich_pending_tenders(odoo, gosplan, cfg=None, dadata=None, checko=None):
    """Дообогащает уже загруженные тендеры без DaData/Checko (не затронутые окном lookback_days)."""
    cfg = cfg or odoo.get_config()
    pending = cfg.get("pending_enrich") or []
    if not pending:
        return
    dadata = dadata or DaDataClient(api_key=os.environ.get("DADATA_API_KEY") or cfg.get("dadata_api_key") or "")
    checko = checko or CheckoClient(api_key=os.environ.get("CHECKO_API_KEY") or cfg.get("checko_api_key") or "")

    items = []
    for row in pending:
        law = row.get("law") or ""
        reg_num = row.get("reg_num") or ""
        inn = row.get("winner_inn") or ""
        if not law or not reg_num or not inn:
            continue
        dd = dadata.find_by_inn(inn)
        ch = checko.find_contacts_by_inn(inn)
        all_phones = list(dict.fromkeys((ch.get("phones") or []) + (dd.get("winner_phones") or [])))
        all_emails = list(dict.fromkeys((ch.get("emails") or []) + (dd.get("winner_emails") or [])))
        if not all_phones or not all_emails:
            hist_p, hist_e = gosplan.fetch_supplier_contacts_history(inn)
            all_phones = list(dict.fromkeys(all_phones + hist_p))
            all_emails = list(dict.fromkeys(all_emails + hist_e))
        items.append({
            "enrich_only": True,
            "law": law,
            "reg_num": reg_num,
            "winner_inn": inn,
            "winner_kpp": dd.get("winner_kpp") or "",
            "winner_ogrn": dd.get("winner_ogrn") or "",
            "winner_address": dd.get("winner_address") or "",
            "winner_director": dd.get("winner_director") or "",
            "winner_status": dd.get("winner_status") or "",
            "winner_okved": dd.get("winner_okved") or "",
            "winner_phones": ", ".join(all_phones[:5]),
            "winner_emails": ", ".join(all_emails[:5]),
            "winner_website": ch.get("website") or "",
        })
    if items:
        res = odoo.ingest_batch(items)
        _logger.info("Дообогащено старых карточек: %s", res.get("updated", 0))


def main():
    parser = argparse.ArgumentParser(description="Фоновый воркер pmk_tenders")
    parser.add_argument("--once", action="store_true", help="Выполнить один цикл синхронизации и выйти")
    parser.add_argument("--enrich-only", action="store_true", help="Только дообогатить старые карточки без DaData/Checko")
    args = parser.parse_args()

    odoo_url = os.environ.get("ODOO_URL", "http://odoo:8069")
    sync_token = os.environ.get("PMK_TENDERS_TOKEN", "")
    gosplan_key = os.environ.get("GOSPLAN_API_KEY", "")
    # Часовой пояс Хабаровска (UTC+10): запуск по будням (Пн–Пт) в 05:00 ХБР (19:00 UTC)
    sync_hour_local = int(os.environ.get("SYNC_HOUR_LOCAL", "5"))
    tz_khabarovsk = timezone(timedelta(hours=10))
    verify_eis_ssl = os.environ.get("VERIFY_EIS_SSL", "1") != "0"

    if not sync_token or not gosplan_key:
        _logger.error("Не заданы переменные окружения PMK_TENDERS_TOKEN и/или GOSPLAN_API_KEY.")
        sys.exit(1)

    odoo = OdooTenderClient(odoo_url, sync_token)
    gosplan = GosplanClient(gosplan_key)

    if args.enrich_only:
        enrich_pending_tenders(odoo, gosplan)
        return

    if args.once:
        run_sync_cycle(odoo, gosplan, verify_eis_ssl=verify_eis_ssl)
        return

    last_daily_date = None
    _logger.info("Запущен демон pmk_tenders (автозапуск Пн–Пт в %02d:00 по Хабаровску; Сб–Вс пропуск).", sync_hour_local)

    while True:
        try:
            now_local = datetime.now(tz_khabarovsk)
            cfg = odoo.get_config()
            manual_trigger = bool(cfg.get("sync_requested"))
            is_workday = now_local.weekday() < 5  # 0=Пн .. 4=Пт; 5=Сб, 6=Вс пропускаем
            daily_due = (is_workday and now_local.hour == sync_hour_local and last_daily_date != now_local.date())

            if manual_trigger or daily_due:
                if daily_due:
                    last_daily_date = now_local.date()
                run_sync_cycle(odoo, gosplan, verify_eis_ssl=verify_eis_ssl)
        except Exception as exc:
            _logger.exception("Ошибка в цикле воркера: %s", exc)
            try:
                odoo.ingest_batch([], sync_status="error", sync_log=f"Ошибка воркера: {exc}")
            except Exception:
                pass
        time.sleep(60)


if __name__ == "__main__":
    main()
