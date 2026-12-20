# -*- coding: utf-8 -*-
{
    "name": "ПМК: Единое окно мессенджеров (Telegram / WhatsApp)",
    "version": "19.0.1.0.0",
    "summary": "Объединённая переписка рабочих номеров Telegram и WhatsApp внутри ERP + создание сделки с чертежами в 1 клик",
    "category": "Sales/CRM",
    "author": "ПМК Парк",
    "license": "LGPL-3",
    "depends": ["base", "mail", "crm", "sale_crm", "hr", "pmk_theme", "mail_client"],
    "data": [
        "security/groups.xml",
        "security/ir.model.access.csv",
        "security/ir_rule.xml",
        "data/cron.xml",
        "data/access_roles.xml",
        "views/chat_views.xml",
        "views/mail_matrix_views.xml",
        "views/employee_access_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "pmk_chats/static/src/scss/chats_hub.scss",
            "pmk_chats/static/src/scss/employee_access.scss",
            "pmk_chats/static/src/xml/chats_hub.xml",
            "pmk_chats/static/src/js/chats_hub.js",
        ],
    },
    "installable": True,
    "application": False,
    "auto_install": False,
}
