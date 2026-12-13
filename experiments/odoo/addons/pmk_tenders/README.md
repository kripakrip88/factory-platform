# `pmk_tenders` — Победители тендеров ДФО (44-ФЗ, 223-ФЗ, 615-ПП)

Модуль для Odoo 19 Community + изолированный фоновый воркер `tenders-worker`.
Подготовлен для передачи в соседний чат на интеграцию, проверку на копии `odoo_stage` (`:8099`) и последующую выкладку по команде Антона.

## Что делает модуль

- **Ежедневно** собирает контракты с победителями по **11 регионам ДФО** (`03, 14, 25, 27, 28, 41, 49, 65, 75, 79, 87`) по законам **44-ФЗ**, **223-ФЗ** и **615-ПП** (капремонт МКД).
- **Фильтрует по настройкам из интерфейса Odoo** (без правки кода):
  - минимальная сумма контракта (`min_price`);
  - глубина проверки (`lookback_days`);
  - целевые и исключаемые коды ОКПД 2 (по умолчанию исключены `81.22` / `81.29` — уборка снега и мойка фасадов);
  - ключевые слова (металлоконструкции, металлоизделия, кровля, фасады) и минус-слова.
- **Проверяет закупочную документацию:** скачивает вложения (`.docx`, `.xlsx`, `.pdf`, `.zip`) с `zakupki.gov.ru`, ищет ключевые слова внутри ТЗ/смет и сохраняет цитаты с указанием файла.
- **Автоматически связывает победителя с контрагентом в Odoo** (`res.partner`) по ИНН (`vat` в формате `ИНН` или `RU+ИНН`).
- **Не замедляет Odoo** (правило Антона от 18.10.2026): Odoo сам никуда не ходит и не ждёт сеть. Кнопка «Запустить синхронизацию» лишь ставит флаг `sync_requested = True`, который воркер подхватывает в течение минуты.

## Структура модуля

```text
experiments/odoo/addons/pmk_tenders/
├── __init__.py
├── __manifest__.py
├── README.md
├── controllers/
│   ├── __init__.py
│   └── sync.py                  # GET /pmk_tenders/config, POST /pmk_tenders/ingest
├── data/
│   └── default_config.xml       # Стартовый профиль ДФО (noupdate=1)
├── models/
│   ├── __init__.py
│   ├── tender.py                # pmk.tender, pmk.tender.doc
│   └── tender_config.py         # pmk.tender.config
├── security/
│   └── ir.model.access.csv
├── views/
│   ├── menus.xml                # Продажи → Тендеры ДФО
│   ├── tender_config_views.xml
│   └── tender_views.xml
└── worker/
    ├── Dockerfile               # Python 3.12 + PyMuPDF + python-docx + openpyxl + CA Минцифры
    ├── requirements.txt
    ├── gosplan_client.py        # Клиент v2.gosplan.info (44/223/615)
    ├── doc_scanner.py           # Скачивание и поиск ключевых слов в .docx/.xlsx/.pdf/.zip
    ├── odoo_client.py           # Обмен с Odoo по X-Pmk-Tenders-Token
    └── worker.py                # Демон + разовый запуск (--once)
```

---

## Инструкция для интеграции (соседний чат)

> ⚠️ Сначала **только на копии `odoo_stage` (`:8099`)**, на боевой — только после осмотра глазами в браузере и прямой команды Антона.

### 1. Добавить сервис `tenders-worker` в `experiments/odoo/docker-compose.yml` (и в stage compose)

По аналогии с `zk-worker`:

```yaml
  tenders-worker:
    image: pmk-tenders-worker:1
    build: ./addons-extra/pmk_tenders/worker
    container_name: odoo-tenders-worker
    restart: unless-stopped
    depends_on:
      - odoo
    environment:
      ODOO_URL: "http://odoo:8069"
      PMK_TENDERS_TOKEN: "${PMK_TENDERS_TOKEN:?не задан PMK_TENDERS_TOKEN}"
      GOSPLAN_API_KEY: "${GOSPLAN_API_KEY:?не задан GOSPLAN_API_KEY}"
      SYNC_HOUR_UTC: "19"   # 05:00 по Хабаровску
      VERIFY_EIS_SSL: "1"
    volumes:
      - ${EXTRA_ADDONS:-/opt/experiments/odoo/addons-extra}:/mnt/third-party:ro
    mem_limit: 512m
    cpus: 1.0
```

### 2. Секреты (в репозиторий не коммитить!)

1. Сгенерировать случайный токен для связи воркер ↔ Odoo:
   ```bash
   openssl rand -hex 24
   ```
2. Записать его в `.env` рядом с `docker-compose.yml` как `PMK_TENDERS_TOKEN=...` и добавить `GOSPLAN_API_KEY=...` (пробный ключ на 7 дней Антон уже получил в `@gosplan_info_bot`).
3. Записать тот же `PMK_TENDERS_TOKEN` в системный параметр Odoo `pmk_tenders.sync_token` (через Настройки → Технические → Системные параметры или `odoo shell`):
   ```python
   env["ir.config_parameter"].sudo().set_param("pmk_tenders.sync_token", "<TOKEN>")
   env.cr.commit()
   ```

### 3. Установка модуля на `odoo_stage` (`:8099`)

1. Установить модуль `pmk_tenders` на копии (`-i pmk_tenders`, без `-u base`!).
2. Собрать образ воркера и выполнить разовый тестовый прогон:
   ```bash
   docker compose build tenders-worker
   docker compose run --rm tenders-worker --once
   ```
3. Проверить в браузере на широком экране:
   - Меню **Продажи → Тендеры ДФО → Победители тендеров**: таблица, итог по колонке «Сумма», фильтры («44-ФЗ», «223-ФЗ», «615-ПП», «Найдено в ТЗ», «Уже наш контрагент», «От 1 млн ₽»).
   - Карточка тендера: все вкладки («Предмет и цитаты из ТЗ», «Файлы документации», «Комментарий»), кнопки «Открыть в ЕИС», «Создать контрагента», «Создать сделку».
   - Меню **Продажи → Тендеры ДФО → Настройки мониторинга**: изменение минимальной суммы, ключевых/минус-слов, кодов ОКПД 2, кнопка «Запустить синхронизацию», вкладка «Журнал последнего запуска».

### 4. Замечания и развитие
- **По 223-ФЗ:** у подсанкционных заказчиков (ПП РФ № 301) ИНН поставщика в открытой части ЕИС не публикуется — в таких строках поле «Победитель» будет пустым, но сам контракт, сумма и цитаты из ТЗ всё равно видны.
- **Переход с ГосПлана на бесплатный ЕИС `getDocsIP`:** в `pmk.tender.config` уже заложено поле `provider = eis_getdocsip`. Как только у Антона будет токен `individualPerson_token` ЕИС (одноразово получается с Windows-ПК), достаточно добавить `eis_client.py` в `worker/` без изменений в самом модуле Odoo.
