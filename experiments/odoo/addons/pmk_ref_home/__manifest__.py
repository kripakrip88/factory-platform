# -*- coding: utf-8 -*-
{
    "name": "ПМК — Главная справочников",
    "summary": "«Справочники → Главная»: здоровье базы, быстрый поиск и вход во все справочники",
    "description": """
Антон 09.12.2026: объединённая вкладка «Справочники» вместо «Сотрудники» +
главная страница со здоровьем справочников (новые на разбор, без цены,
устаревшие прайсы, контрагенты без ИНН), быстрым поиском и каталогом разделов.

Клиентское действие pmk_ref_home, оформление — общее с главными разделов
(pmk_sales_home, классы o_pmk_home__*). Числа — от имени человека; нет прав на
блок — нет блока.
""",
    "version": "19.0.1.0.0",
    "category": "Tools",
    "author": "ПМК Парк",
    "license": "LGPL-3",
    "depends": ["pmk_sales_home", "pmk_theme", "pmk_calc", "pmk_purchase", "hr"],
    "data": [
        "views/ref_home.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "pmk_ref_home/static/src/ref_home.js",
            "pmk_ref_home/static/src/ref_home.xml",
            "pmk_ref_home/static/src/ref_home.scss",
        ],
    },
    "installable": True,
    "application": False,
}
