# Фоновый воркер мониторинга тендеров ДФО (pmk_tenders).
# Образ Odoo не трогаем — все сетевые запросы к ГосПлану / ЕИС и разбор
# вложений (.docx, .xlsx, .pdf, .zip) изолированы в этом контейнере.
FROM python:3.12.7-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Устанавливаем корневой сертификат Минцифры РФ для скачивания вложений с zakupki.gov.ru
RUN curl -fsSL https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt \
        -o /usr/local/share/ca-certificates/russian_trusted_root_ca.crt \
    && update-ca-certificates \
    || true

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm -f /tmp/requirements.txt

RUN groupadd -g 101 odoo && useradd -u 100 -g 101 -M -d /nonexistent odoo
USER odoo

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt

ENTRYPOINT ["python3", "/mnt/third-party/pmk_tenders/worker/worker.py"]
