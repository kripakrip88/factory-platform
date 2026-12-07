{
    "name": "ПМК — новая почта",
    "version": "19.0.0.1.0",
    "summary": "«Почта (новая)»: переписка как в мессенджере, файлы плашками, сделка над письмом",
    "description": """
Отдельный экран почты рядом со старым («Почта (новая)» в Продажах и
Закупках). Старую «Почту» (mail_client + pmk_mail_ui) модуль не меняет:
новый экран — наследники её компонентов со своими шаблонами, а сервер
отдаёт новые данные только запросам с флагом pmk_mail_next в контексте.

Когда дошлифуем — новый экран станет основным, а старый уберём
(решение Антона, 07.12.2026). Что взято у Кодекса и что нет — README.md.
""",
    "category": "Productivity/Mail",
    "author": "ПМК Парк",
    "depends": ["pmk_mail_ui", "pmk_deal"],
    "data": [
        "data/menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "pmk_mail_next/static/src/**/*.js",
            "pmk_mail_next/static/src/**/*.xml",
            "pmk_mail_next/static/src/**/*.scss",
        ],
    },
    "license": "LGPL-3",
    "installable": True,
    "application": False,
}
