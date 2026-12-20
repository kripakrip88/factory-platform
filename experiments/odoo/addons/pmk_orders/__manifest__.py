# -*- coding: utf-8 -*-
{
    # Счёт покупателю из расчёта и планировщик «Заказы в работе» (разбор UX,
    # шаг З-2, 08.10.2026; карточка 2 проекта «Заказ от заявки до цеха»).
    #
    # РЕШЕНИЯ АНТОНА 07–08.10.2026: КП и счёт для завода — один документ.
    # (Как счёт появляется и становится отправленным — переделано шагом З-9,
    # см. ниже; остальное в силе.)
    # Сделка в «КП отправлено» → из её расчёта сам выставляется «Счёт
    # покупателю» (штатный заказ клиента, sale.order): изделия расчёта
    # отдельными строками, цены клиенту, организация-продавец и налог по её
    # режиму. Расчёт поменяли и снова отправили — не новый счёт, а новая
    # РЕДАКЦИЯ того же («СЧ-00001 ред. 2»), прежняя хранится только для
    # чтения. «Выиграно» (предоплата или гарантийное письмо) — счёт
    # подтверждается и появляется строка планировщика «Заказы в работе» в
    # «Очереди» (таблица Excel Антона на штатных Проектах). «Проиграно» —
    # счёт отменяется. Ничего не блокируем: нет расчёта или цены — счёта нет,
    # в ленте сделки заметка.
    "name": "ПМК: счета покупателям и заказы в работе",
    # 19.0.1.0.1 — «Металл: Получен частично» (шаг З-5);
    # 19.0.1.1.0 — шаг З-9: черновик кнопкой «Счёт» в расчёте, согласование,
    #             условия, строки-изделия только для чтения, «Добавить услугу»;
    # 19.0.1.2.0 — шаг З-15: строка «Заказов в работе» — название из
    #             «Предмета КП», старт и сдача из срока счёта (рабочие дни),
    #             «Выиграно» с окном «Оплата / гарантия», галочка
    #             «Гарантийное письмо».
    "version": "19.0.1.7.0",  # 19.0.1.7.0 — чистый каталог продаж и ввод позиций в счёте (11.12); 19.0.1.6.0 — окно фильтра проще
    "summary": "Счёт покупателю из расчёта: черновик, условия, согласование, «Отправлен» по «Отправить КП», редакции, планировщик",
    "category": "Sales/Sales",
    "author": "ПМК Парк",
    "license": "LGPL-3",
    #
    # ШАГ З-9 (09.10.2026, карточка 9; решения Антона 09.10 меняют схему З-2):
    # счёт сам больше НЕ выставляется. Черновик — кнопкой «Счёт» в расчёте,
    # изделия идут вслед за расчётом, пока счёт не отправлен; условия
    # (оплата, срок изготовления, доставка, прочее); «На согласование» —
    # руководителю задача, «Согласовано» / «Вернуть на доработку» — только
    # ему, отправку не блокирует. «Отправлен» — по «Отправить КП» или когда
    # сделку переносят в «КП отправлено» руками («автоотправки не нужны»).
    # Каждая зависимость — по делу:
    #   sale_crm  — заказ клиента со сделкой (opportunity_id), штатный счётчик;
    #   project   — планировщик на штатных Проектах (строка = задача);
    #   pmk_deal  — главный расчёт сделки (pmk_spec_id), «КП отправлено»
    #               (kp_sent.py), кнопка «Доборки», после которой встают наши;
    #   pmk_org   — организация-продавец и налог её режима (компания —
    #               «цены включают налог»);
    #   pmk_theme — родительские меню «Продажи» и «Проекты», группы-
    #               выключатели («Убранное», «Деньги»), шапка шага 48;
    #   pmk_bridge — кнопки КП расчёта и окно «Отправить КП» (рядом —
    #               «Счёт» и строка о счёте в окне); уже приходит через
    #               pmk_deal, названа явно — на её виды идут xpath.
    # ⚠️ base_automation («Правила автоматизации») НЕ в зависимостях, хоть и
    # ставится этим шагом: он тянет sms, и удаление «SMS» в «Приложениях»
    # каскадом снесло бы pmk_orders вместе с проектом «Заказы в работе» и его
    # строками (ловушка удаления модулей). Ставится при первой выкладке:
    # INSTALL="pmk_orders base_automation" (deploy.sh). Ничего в нём не
    # настраиваем — он для мелких доработок Антона.
    # sale_project тоже не нужен: штатная генерация задач даёт задачу на
    # каждую строку, у нас строка планировщика одна на счёт.
    "depends": ["sale_crm", "project", "pmk_deal", "pmk_bridge", "pmk_org", "pmk_theme"],
    "data": [
        # Постоянных своих моделей нет: строки
        # планировщика — задачи штатного проекта (видимость «все
        # сотрудники», права project_todo), счёт — штатный заказ клиента.
        # Одно правило записей: продажи без «Проектов» правят и заводят
        # строки планировщика (security/ir_rule.xml).
        "security/ir_rule.xml",
        # Шаг З-9: группа «Руководитель: согласует счета» и права на окно
        # «Вернуть на доработку»; шаг З-15 — окно «Оплата / гарантия»
        # продавцам (свои модели — только эти два временных окна).
        "security/groups.xml",
        "security/ir.model.access.csv",
        "data/product.xml",
        "data/product_categories.xml",
        "data/product_types.xml",
        "data/dobor_templates.xml",
        "data/activity_types.xml",
        "data/orders_project.xml",
        "views/sale_order_views.xml",
        "views/contract_views.xml",
        "views/product_type_views.xml",
        "views/product_template_views.xml",
        "views/vent_settings_views.xml",
        "views/laser_tariff_views.xml",
        "views/mod_tariff_views.xml",
        "views/line_mod_wizard_views.xml",
        "views/metal_certificate_views.xml",
        "views/quality_passport_views.xml",
        "views/fence_settings_views.xml",
        "views/ebk_settings_views.xml",
        "views/gutter_settings_views.xml",
        "views/vent_invoice_wizard_views.xml",
        "views/dobor_template_views.xml",
        "views/dobor_invoice_wizard_views.xml",
        "views/plate_invoice_wizard_views.xml",
        "views/fence_invoice_wizard_views.xml",
        "views/ebk_invoice_wizard_views.xml",
        "views/gutter_invoice_wizard_views.xml",
        # «⚙ → Отменить счёт» (шапка «вариант А», 25.10.2026).
        "data/invoice_cancel_action.xml",
        "views/metal_spec_views.xml",
        "views/mail_compose_views.xml",
        "views/project_task_views.xml",
        "views/won_wizard_views.xml",
        "views/invoice_new_views.xml",
        "views/crm_lead_views.xml",
        "views/menus.xml",
    ],
    # Стили счетов и планировщика — в живых файлах темы (pmk_theme, forms_nexus.scss
    # и dark.scss, раздел «Счета покупателям и планировщик»). Своё — только фильтр
    # документов в окне ползунков, как в МоёмСкладе (13.10.2026).
    "assets": {
        "web.assets_backend": [
            "pmk_orders/static/src/js/filter_panel.js",
            "pmk_orders/static/src/xml/filter_panel.xml",
            "pmk_orders/static/src/scss/filter_panel.scss",
            "pmk_orders/static/src/scss/invoice_head.scss",
            "pmk_orders/static/src/js/invoice_cond_bar.js",
            "pmk_orders/static/src/xml/invoice_cond_bar.xml",
            "pmk_orders/static/src/js/invoice_list_bar.js",
            "pmk_orders/static/src/xml/invoice_list_bar.xml",
            "pmk_orders/static/src/js/statusbar_order_stage.js",
            "pmk_orders/static/src/js/search_panel_stage.js",
            "pmk_orders/static/src/xml/search_panel_stage.xml",
            "pmk_orders/static/src/scss/search_panel.scss",
            "pmk_orders/static/src/js/fast_m2o_cache.js",
            "pmk_orders/static/src/js/modal_mode_switch.js",
            "pmk_orders/static/src/xml/modal_mode_switch.xml",
            "pmk_orders/static/src/xml/picker_icon_svg.xml",
            "pmk_orders/static/src/js/invoice_catalog_dialog.js",
            "pmk_orders/static/src/xml/invoice_catalog_dialog.xml",
            "pmk_orders/static/src/js/invoice_picker_menu.js",
            "pmk_orders/static/src/xml/invoice_picker_menu.xml",
            "pmk_orders/static/src/js/butik_product_modal.js",
            "pmk_orders/static/src/xml/butik_product_modal.xml",
            "pmk_orders/static/src/js/invoice_calc_tab.js",
            "pmk_orders/static/src/xml/invoice_calc_tab.xml",
            "pmk_orders/static/src/js/invoice_cutting_tab.js",
            "pmk_orders/static/src/xml/invoice_cutting_tab.xml",
            "pmk_orders/static/src/js/invoice_metal_tab.js",
            "pmk_orders/static/src/xml/invoice_metal_tab.xml",
            "pmk_orders/static/src/js/line_icon_field.js",
            "pmk_orders/static/src/xml/line_icon_field.xml",
            "pmk_orders/static/src/js/invoice_drag_smooth.js",
            "pmk_orders/static/src/js/invoice_line_flow.js",
            "pmk_orders/static/src/xml/invoice_line_meta.xml",
            "pmk_orders/static/src/scss/product_card.scss",
            "pmk_orders/static/src/js/vent_batch_grid.js",
            "pmk_orders/static/src/xml/vent_batch_grid.xml",
            "pmk_orders/static/src/scss/vent_batch_grid.scss",
            "pmk_orders/static/src/js/dobor_sketch_dialog.js",
            "pmk_orders/static/src/xml/dobor_sketch_dialog.xml",
            "pmk_orders/static/src/js/dobor_batch_grid.js",
            "pmk_orders/static/src/xml/dobor_batch_grid.xml",
            "pmk_orders/static/src/scss/dobor_batch_grid.scss",
            "pmk_orders/static/src/js/plate_batch_grid.js",
            "pmk_orders/static/src/xml/plate_batch_grid.xml",
            "pmk_orders/static/src/js/laser_tariff_grid.js",
            "pmk_orders/static/src/xml/laser_tariff_grid.xml",
            "pmk_orders/static/src/js/gutter_price_grid.js",
            "pmk_orders/static/src/xml/gutter_price_grid.xml",
            "pmk_orders/static/src/js/order_line_mod.js",
            "pmk_orders/static/src/scss/order_line_mod.scss",
            "pmk_orders/static/src/cert_scan/cert_scan_widget.js",
            "pmk_orders/static/src/cert_scan/cert_scan_widget.xml",
            "pmk_orders/static/src/cert_scan/cert_scan_widget.scss",
            "pmk_orders/static/src/js/passport_print_menu.js",
            "pmk_orders/static/src/xml/passport_print_menu.xml",
            "pmk_orders/static/src/js/orders_gantt.js",
            "pmk_orders/static/src/xml/orders_gantt.xml",
            "pmk_orders/static/src/scss/orders_gantt.scss",
        ],
    },
    # Нумератор счетов «S00001» → «СЧ-00001» — при установке, только пока
    # заказов клиента нет (hooks.py).
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": False,
    "auto_install": False,
}
