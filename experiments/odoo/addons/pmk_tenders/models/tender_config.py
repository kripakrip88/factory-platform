# -*- coding: utf-8 -*-
import re

from odoo import api, fields, models

PARAM_SYNC_TOKEN = "pmk_tenders.sync_token"

DFO_REGIONS_DEFAULT = "03, 14, 25, 27, 28, 41, 49, 65, 75, 79, 87"

DFO_REGION_NAMES = {
    "03": "Республика Бурятия",
    "14": "Республика Саха (Якутия)",
    "25": "Приморский край",
    "27": "Хабаровский край",
    "28": "Амурская область",
    "41": "Камчатский край",
    "49": "Магаданская область",
    "65": "Сахалинская область",
    "75": "Забайкальский край",
    "79": "Еврейская АО",
    "87": "Чукотский АО",
}

DEFAULT_OKPD2_INCLUDE = "\n".join([
    "25.11",      # Металлоконструкции строительные и их части
    "24.33",      # Профили стальные гнутые, профлист, сэндвич-панели
    "25.12",      # Двери, окна, ворота металлические
    "25.99",      # Прочие готовые металлоизделия
    "43.91",      # Кровельные работы
    "43.99.50",   # Монтаж стальных конструкций и навесных панелей
    "43.39.19",   # Прочие фасадные/отделочные работы
    "43.29.11",   # Утепление фасадов / изоляционные работы
    "33.20.12",   # Монтаж металлоизделий
])

DEFAULT_OKPD2_EXCLUDE = "\n".join([
    "81.22",      # Мойка фасадов, очистка зданий
    "81.29",      # Очистка крыш от снега и наледи
])

DEFAULT_KEYWORDS = "\n".join([
    # Кровля
    "кровл",
    "крыш",
    "профлист",
    "профнастил",
    "металлочерепиц",
    "фальцев",
    "водосточн",
    "снегозадержат",
    "ограждение кровл",
    "доборн",
    "карнизн",
    # Фасады
    "фасад",
    "вентфасад",
    "вентилируем",
    "металлосайдинг",
    "фасадные кассет",
    "металлокассет",
    "сэндвич-панел",
    "облицовк",
    "отлив",
    # Металлоконструкции и металлоизделия
    "металлоконструкц",
    "металлоиздел",
    "стальные конструкц",
    "металлический каркас",
    "ферм",
    "балка",
    "колонн",
    "прогон",
    "закладн",
    "огражден",
    "забор",
    "навес",
    "ангар",
    "пожарная лестниц",
    "ворота",
    "пандус",
])

DEFAULT_MINUS_WORDS = "\n".join([
    "очистк",
    "снег",
    "налед",
    "сосульк",
    "мойк",
    "уборк",
    "дезинфекц",
])


def _split_list(text):
    """Разбирает многострочное/через-запятую текстовое поле в чистый список."""
    if not text:
        return []
    tokens = re.split(r"[\n,;]+", text)
    return [t.strip() for t in tokens if t.strip()]


class PmkTenderConfig(models.Model):
    _name = "pmk.tender.config"
    _description = "Настройки мониторинга тендеров ДФО"

    name = fields.Char(
        "Название профиля", required=True,
        default="ДФО — Металлоконструкции, кровля, фасады",
    )
    active = fields.Boolean("Активен", default=True)
    provider = fields.Selection(
        [
            ("gosplan", "ГосПлан API (v2.gosplan.info)"),
            ("eis_getdocsip", "ЕИС getDocsIP (прямой SOAP API)"),
        ],
        string="Источник данных",
        default="gosplan",
        required=True,
    )

    regions_text = fields.Char(
        "Коды регионов (через запятую)",
        default=DFO_REGIONS_DEFAULT,
        required=True,
        help="По умолчанию все 11 регионов ДФО: 03, 14, 25, 27, 28, 41, 49, 65, 75, 79, 87.",
    )
    law_44 = fields.Boolean("44-ФЗ", default=True)
    law_223 = fields.Boolean("223-ФЗ", default=True)
    law_615 = fields.Boolean("615-ПП (капремонт МКД)", default=True)

    min_price = fields.Float(
        "Минимальная сумма контракта, ₽",
        default=500000.0,
        digits=(16, 2),
        help="Контракты ниже этой суммы не загружаются. 0 — без ограничения.",
    )
    lookback_days = fields.Integer(
        "Глубина проверки (дней)",
        default=3,
        help="За сколько последних дней проверять новые и обновлённые контракты при ежедневном запуске.",
    )

    okpd2_include = fields.Text(
        "Целевые коды ОКПД 2 (префиксы)",
        default=DEFAULT_OKPD2_INCLUDE,
        help="По одному коду на строку или через запятую. По ним воркер дополнительно отбирает контракты.",
    )
    okpd2_exclude = fields.Text(
        "Исключаемые коды ОКПД 2 (префиксы)",
        default=DEFAULT_OKPD2_EXCLUDE,
        help="Контракты с этими кодами отбрасываются (например, 81.22 / 81.29 — уборка снега и мойка).",
    )
    keywords = fields.Text(
        "Ключевые слова (основы слов)",
        default=DEFAULT_KEYWORDS,
        help="Ищутся без учёта регистра в предмете закупки и внутри прикреплённых файлов ТЗ/смет.",
    )
    minus_words = fields.Text(
        "Минус-слова",
        default=DEFAULT_MINUS_WORDS,
        help="Если предмет закупки содержит минус-слово, контракт отбрасывается.",
    )

    scan_attachments = fields.Boolean(
        "Проверять ключевые слова в файлах ТЗ и смет",
        default=True,
        help="Воркер скачивает .docx, .xlsx, .pdf, .zip с zakupki.gov.ru и ищет ключевые слова внутри.",
    )
    max_attachment_mb = fields.Integer(
        "Макс. размер файла вложения, МБ",
        default=25,
        help="Файлы крупнее этого порога пропускаются, чтобы не тормозить выгрузку.",
    )

    sync_requested = fields.Boolean(
        "Запрошена внеочередная синхронизация",
        default=False,
        readonly=True,
    )
    last_sync_at = fields.Datetime("Последняя синхронизация", readonly=True)
    last_sync_status = fields.Selection(
        [
            ("never", "Не запускалась"),
            ("ok", "Успешно"),
            ("partial", "Частично (с предупреждениями)"),
            ("error", "Ошибка"),
        ],
        string="Статус синхронизации",
        default="never",
        readonly=True,
    )
    last_sync_log = fields.Text("Журнал последнего запуска", readonly=True)

    def action_request_sync(self):
        """Ставит флаг в БД — фоновый воркер подхватит его в течение минуты, не блокируя Odoo."""
        self.write({"sync_requested": True})
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Синхронизация запланирована",
                "message": "Фоновый воркер подхватит задачу в течение минуты. Обновите список позже.",
                "type": "info",
                "sticky": False,
            },
        }

    @api.model
    def pmk_export_worker_config(self):
        """Возвращает активную конфигурацию для фонового воркера (GET /pmk_tenders/config)."""
        cfg = self.search([("active", "=", True)], limit=1)
        if not cfg:
            return {"active": False}

        regions = []
        for raw in _split_list(cfg.regions_text):
            digits = re.sub(r"\D", "", raw)
            if digits:
                regions.append(int(digits))

        laws = []
        if cfg.law_44:
            laws.append("44")
        if cfg.law_223:
            laws.append("223")
        if cfg.law_615:
            laws.append("615")

        pending_recs = self.env["pmk.tender"].sudo().search(
            [("winner_inn", "!=", False), ("dadata_enriched", "=", False)],
            limit=30,
        )
        pending_enrich = [
            {"law": t.law, "reg_num": t.reg_num, "winner_inn": t.winner_inn}
            for t in pending_recs
        ]

        return {
            "active": True,
            "config_id": cfg.id,
            "provider": cfg.provider,
            "regions": regions,
            "laws": laws,
            "min_price": float(cfg.min_price or 0.0),
            "lookback_days": max(1, int(cfg.lookback_days or 3)),
            "okpd2_include": _split_list(cfg.okpd2_include),
            "okpd2_exclude": _split_list(cfg.okpd2_exclude),
            "keywords": [k.lower() for k in _split_list(cfg.keywords)],
            "minus_words": [m.lower() for m in _split_list(cfg.minus_words)],
            "scan_attachments": bool(cfg.scan_attachments),
            "max_attachment_mb": max(1, int(cfg.max_attachment_mb or 25)),
            "sync_requested": bool(cfg.sync_requested),
            "dadata_api_key": self.env["ir.config_parameter"].sudo().get_param("pmk.dadata.api_key") or "",
            "checko_api_key": self.env["ir.config_parameter"].sudo().get_param("pmk.checko.api_key") or "",
            "pending_enrich": pending_enrich,
        }
