# -*- coding: utf-8 -*-
{
    # Мониторинг победителей госзакупок ДФО (44-ФЗ, 223-ФЗ, 615-ПП).
    #
    # ЗАЧЕМ. Ежедневно находить компании, выигравшие контракты по металлоконструкциям,
    # металлоизделиям, кровельным и фасадным работам в 11 регионах ДФО, с проверкой
    # ключевых слов внутри прикреплённой закупочной документации (ТЗ, сметы).
    #
    # КАК УСТРОЕНО. Odoo сам не ходит в сеть и не скачивает файлы (правило «доработка
    # не замедляет систему»). Отдельный контейнер tenders-worker забирает настройки
    # через GET /pmk_tenders/config, обходит API (ГосПлан v2; архитектура готова к
    # переключению на ЕИС getDocsIP), сканирует вложения и пушит найденные контракты
    # через POST /pmk_tenders/ingest с заголовком X-Pmk-Tenders-Token.
    "name": "ПМК: Победители тендеров ДФО",
    "version": "19.0.1.0.0",
    "summary": "Ежедневный мониторинг победителей 44-ФЗ / 223-ФЗ / 615-ПП по ДФО с поиском по ТЗ",
    "category": "Sales/CRM",
    "author": "ПМК Парк",
    "license": "LGPL-3",
    "depends": ["base", "mail", "crm", "pmk_theme"],
    "data": [
        "security/ir.model.access.csv",
        "data/default_config.xml",
        "views/tender_views.xml",
        "views/tender_config_views.xml",
        "views/menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "pmk_tenders/static/src/scss/tenders.scss",
            "pmk_tenders/static/src/js/tender_list_quickbar.js",
            "pmk_tenders/static/src/xml/tender_list_quickbar.xml",
            "pmk_tenders/static/src/js/tender_doc_preview.js",
            "pmk_tenders/static/src/xml/tender_doc_preview.xml",
        ],
    },
    "installable": True,
    "application": False,
}
