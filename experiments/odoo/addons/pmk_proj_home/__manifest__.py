# -*- coding: utf-8 -*-
{
    "name": "ПМК — Главная проектов",
    "summary": "«Проекты → Главная»: обзор проектов, заказов в работе, доработки и ближайших задач",
    "description": """
Антон 10.12.2026: главная страница раздела «Проекты» вместо штатной
заглушки «Все проекты». Клиентское действие pmk_proj_home, оформление —
общее с главными разделов (pmk_sales_home, классы o_pmk_home__*).
""",
    "version": "19.0.1.0.0",
    "category": "Project",
    "author": "ПМК Парк",
    "license": "LGPL-3",
    "depends": ["pmk_sales_home", "pmk_theme", "pmk_orders", "project", "project_todo"],
    "data": [
        "views/proj_home.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "pmk_proj_home/static/src/proj_home.js",
            "pmk_proj_home/static/src/proj_home.xml",
            "pmk_proj_home/static/src/proj_home.scss",
        ],
    },
    "installable": True,
    "application": False,
}
