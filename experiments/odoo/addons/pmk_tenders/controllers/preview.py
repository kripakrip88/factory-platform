# -*- coding: utf-8 -*-
"""Предпросмотр файлов закупочной документации ЕИС «на лету» (без сохранения на диск).

Поддерживает:
- PDF и изображения (PNG/JPG/GIF/WEBP) — нативный просмотр прямо в браузере (Content-Disposition: inline);
- DOCX — чистый HTML-предпросмотр абзацев и таблиц с подсветкой найденных ключевых слов;
- XLSX/XLSM — предпросмотр листов и таблиц смет с переключением вкладок и подсветкой;
- TXT/CSV — текстовый предпросмотр с подсветкой;
- ZIP — оглавление архива с кнопками «Просмотр» и «Скачать» для каждого файла внутри.
"""
import html
import io
import logging
import mimetypes
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from urllib.parse import quote, unquote, urljoin, urlparse

import requests
from werkzeug.wrappers import Response

from odoo import http
from odoo.exceptions import AccessError
from odoo.http import request
from odoo.tools import html_sanitize

try:
    import openpyxl
except ImportError:
    openpyxl = None

_logger = logging.getLogger(__name__)

ALLOWED_DOC_HOSTS = ("zakupki.gov.ru",)
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024  # 25 МБ
MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024
MAX_XLSX_ROWS = 500
MAX_XLSX_COLS = 40
REQUEST_TIMEOUT = 20

INLINE_BINARY_MIMES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

PREVIEWABLE_EXTS = set(INLINE_BINARY_MIMES) | {".docx", ".xlsx", ".xlsm", ".txt", ".csv", ".html", ".htm"}

_CA_BUNDLE_PATH = None


def _get_ca_bundle():
    """Возвращает путь к комбинированному CA-бандлу (системные CA + Минцифры РФ)."""
    global _CA_BUNDLE_PATH
    if _CA_BUNDLE_PATH and os.path.isfile(_CA_BUNDLE_PATH):
        return _CA_BUNDLE_PATH

    cert_file = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "certs", "russian_trusted_root_ca.pem",
    )
    if not os.path.isfile(cert_file):
        return True

    bundle_path = os.path.join(tempfile.gettempdir(), "pmk_tenders_ca_bundle.pem")
    try:
        parts = []
        for sys_ca in ("/etc/ssl/certs/ca-certificates.crt", requests.certs.where()):
            if sys_ca and os.path.isfile(sys_ca):
                with open(sys_ca, "rb") as f:
                    parts.append(f.read())
                break
        with open(cert_file, "rb") as f:
            parts.append(b"\n" + f.read() + b"\n")
        with open(bundle_path, "wb") as out:
            out.write(b"".join(parts))
        _CA_BUNDLE_PATH = bundle_path
        return _CA_BUNDLE_PATH
    except Exception as exc:
        _logger.warning("pmk_tenders preview: failed to build CA bundle: %s", exc)
        return True


def _is_allowed_doc_url(url):
    """Разрешаем скачивание только по HTTPS с zakupki.gov.ru (защита от SSRF)."""
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    return any(host == dom or host.endswith("." + dom) for dom in ALLOWED_DOC_HOSTS)


def _parse_content_disposition_filename(header_val):
    """Извлекает реальное имя файла из заголовка Content-Disposition ответа ЕИС."""
    if not header_val:
        return ""
    m_ext = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)", header_val)
    if m_ext:
        try:
            name = unquote(m_ext.group(1).strip().strip('"')).strip()
            if name:
                return os.path.basename(name)
        except Exception:
            pass
    m_plain = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\r\n]+)', header_val)
    if m_plain:
        raw = (m_plain.group(1) or m_plain.group(2) or "").strip().strip('"')
        if raw:
            # Часто сервер шлёт UTF-8 байты в latin-1 заголовке
            try:
                raw = raw.encode("latin-1").decode("utf-8")
            except Exception:
                pass
            return os.path.basename(unquote(raw)).strip()
    return ""


def _detect_ext(raw_bytes, file_name, content_type=""):
    """Определяет расширение файла по имени, магическим байтам и Content-Type."""
    ext = os.path.splitext(file_name or "")[1].lower()
    if ext and len(ext) <= 8:
        return ext

    head = raw_bytes[:16] if raw_bytes else b""
    if head.startswith(b"%PDF-"):
        return ".pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                names = set(zf.namelist())
                if "word/document.xml" in names:
                    return ".docx"
                if "xl/workbook.xml" in names:
                    return ".xlsx"
                return ".zip"
        except Exception:
            return ".zip"

    ct = (content_type or "").split(";")[0].strip().lower()
    ct_map = {
        "application/pdf": ".pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "application/zip": ".zip",
        "text/plain": ".txt",
        "text/csv": ".csv",
        "image/png": ".png",
        "image/jpeg": ".jpg",
    }
    return ct_map.get(ct, "")


def _fetch_eis_file(url):
    """Скачивает файл с zakupki.gov.ru в память с ручной проверкой редиректов и лимитом размера."""
    if not _is_allowed_doc_url(url):
        raise ValueError("Неразрешённый домен источника файла.")

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; PMK-Park-ERP/1.0)",
        "Accept": "*/*",
    }
    ca_bundle = _get_ca_bundle()
    current_url = url
    resp = None

    for _ in range(5):
        resp = requests.get(
            current_url,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
            stream=True,
            allow_redirects=False,
            verify=ca_bundle,
        )
        if resp.is_redirect or resp.is_permanent_redirect:
            loc = resp.headers.get("Location")
            resp.close()
            if not loc:
                raise ValueError("Пустой редирект ЕИС.")
            next_url = urljoin(current_url, loc)
            if not _is_allowed_doc_url(next_url):
                raise ValueError("Редирект на неразрешённый домен заблокирован.")
            current_url = next_url
            continue
        break

    if resp is None:
        raise ValueError("Не удалось подключиться к ЕИС.")
    try:
        resp.raise_for_status()
        header_name = _parse_content_disposition_filename(resp.headers.get("Content-Disposition"))
        content_type = resp.headers.get("Content-Type") or ""
        buf = io.BytesIO()
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValueError("Файл больше 25 МБ — используйте кнопку «Скачать».")
            buf.write(chunk)
        return buf.getvalue(), header_name, content_type
    finally:
        resp.close()


def _decode_zip_filename(info):
    """Корректно декодирует русские имена файлов в ZIP (UTF-8 или CP866 из Windows)."""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
        for enc in ("cp866", "utf-8", "cp1251"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
    except Exception:
        pass
    return info.filename


def _format_size(num_bytes):
    if num_bytes < 1024:
        return f"{num_bytes} Б"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} КБ"
    return f"{num_bytes / (1024 * 1024):.1f} МБ"


def _highlight_text(raw_text, keywords):
    """Экранирует HTML и подсвечивает найденные ключевые слова."""
    escaped = html.escape(raw_text or "")
    if not keywords or not escaped:
        return escaped
    clean_kws = [k.strip() for k in keywords if k and len(k.strip()) >= 2]
    if not clean_kws:
        return escaped
    pattern = re.compile(
        "(" + "|".join(re.escape(html.escape(k)) for k in sorted(clean_kws, key=len, reverse=True)) + ")",
        re.IGNORECASE,
    )
    return pattern.sub(r'<mark class="pmk-hl">\1</mark>', escaped)


def _render_docx_html(raw_bytes, keywords):
    """Разбирает .docx через stdlib zipfile + XML (абзацы и таблицы)."""
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        if "word/document.xml" not in zf.namelist():
            return "<p class='pmk-muted'>Внутри DOCX не найден word/document.xml.</p>"
        root = ET.fromstring(zf.read("word/document.xml"))

    body = root.find("w:body", ns)
    if body is None:
        return "<p class='pmk-muted'>Документ пустой.</p>"

    blocks = []
    for child in body:
        tag = child.tag.split("}")[-1]
        if tag == "p":
            texts = [t.text for t in child.findall(".//w:t", ns) if t.text]
            para = "".join(texts).strip()
            if not para:
                continue
            pstyle = child.find("w:pPr/w:pStyle", ns)
            style_val = (pstyle.attrib.get(f"{{{ns['w']}}}val") or "") if pstyle is not None else ""
            rendered = _highlight_text(para, keywords)
            if style_val.lower().startswith("heading") or style_val.startswith("Заголовок"):
                blocks.append(f"<h3>{rendered}</h3>")
            else:
                blocks.append(f"<p>{rendered}</p>")
        elif tag == "tbl":
            rows_html = []
            for r_idx, tr in enumerate(child.findall("w:tr", ns)):
                cells_html = []
                cell_tag = "th" if r_idx == 0 else "td"
                for tc in tr.findall("w:tc", ns):
                    cell_paras = []
                    for p in tc.findall("w:p", ns):
                        pt = "".join(t.text for t in p.findall(".//w:t", ns) if t.text).strip()
                        if pt:
                            cell_paras.append(_highlight_text(pt, keywords))
                    cells_html.append(f"<{cell_tag}>{'<br/>'.join(cell_paras)}</{cell_tag}>")
                if cells_html:
                    rows_html.append(f"<tr>{''.join(cells_html)}</tr>")
            if rows_html:
                blocks.append(f"<div class='pmk-tbl-wrap'><table>{''.join(rows_html)}</table></div>")

    return "\n".join(blocks) or "<p class='pmk-muted'>Текст в документе не найден.</p>"


def _render_xlsx_html(raw_bytes, keywords):
    """Разбирает .xlsx/.xlsm в HTML-вкладки по листам."""
    if not openpyxl:
        return "<p class='pmk-muted'>Модуль openpyxl недоступен — используйте кнопку «Скачать».</p>"

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    tabs_html = []
    panels_html = []
    try:
        for idx, sheet_name in enumerate(wb.sheetnames):
            ws = wb[sheet_name]
            rows_html = []
            truncated = False
            row_count = 0
            for row in ws.iter_rows(values_only=True):
                if not any(c is not None and str(c).strip() != "" for c in row[:MAX_XLSX_COLS]):
                    continue
                row_count += 1
                if row_count > MAX_XLSX_ROWS:
                    truncated = True
                    break
                tag = "th" if row_count == 1 else "td"
                cells = []
                for val in row[:MAX_XLSX_COLS]:
                    text = "" if val is None else str(val)
                    cells.append(f"<{tag}>{_highlight_text(text, keywords)}</{tag}>")
                rows_html.append(f"<tr>{''.join(cells)}</tr>")

            active_cls = " active" if idx == 0 else ""
            tabs_html.append(
                f"<button type='button' class='pmk-tab{active_cls}' onclick='pmkSwitchTab({idx})'>"
                f"{html.escape(sheet_name)}</button>"
            )
            note = (
                f"<div class='pmk-note'>Показаны первые {MAX_XLSX_ROWS} непустых строк листа. "
                f"Для полной таблицы нажмите «Скачать».</div>"
                if truncated else ""
            )
            tbl = (
                f"<div class='pmk-tbl-wrap'><table>{''.join(rows_html)}</table></div>{note}"
                if rows_html else "<p class='pmk-muted'>Лист пустой.</p>"
            )
            panels_html.append(f"<div class='pmk-panel{active_cls}' data-tab='{idx}'>{tbl}</div>")
    finally:
        wb.close()

    if not tabs_html:
        return "<p class='pmk-muted'>В книге нет листов.</p>"

    tab_bar = f"<div class='pmk-tabs'>{''.join(tabs_html)}</div>" if len(tabs_html) > 1 else ""
    script = """
    <script>
    function pmkSwitchTab(idx) {
      document.querySelectorAll('.pmk-tab').forEach((b, i) => b.classList.toggle('active', i === idx));
      document.querySelectorAll('.pmk-panel').forEach((p, i) => p.classList.toggle('active', i === idx));
    }
    </script>
    """
    return tab_bar + "".join(panels_html) + script


def _render_html_doc(raw_bytes):
    text = None
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    text = (text or "")[:300000]
    m = re.search(r"<body[^>]*>(.*)</body>", text, flags=re.IGNORECASE | re.DOTALL)
    inner = m.group(1) if m else text
    safe = html_sanitize(
        inner,
        strip_style=True,
        strip_classes=False,
        sanitize_tags=True,
        sanitize_attributes=True,
    )
    return f"<div class='pmk-html-doc'>{safe}</div>"


def _render_text_html(raw_bytes, keywords):
    text = None
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    text = (text or "")[:200000]
    return f"<pre class='pmk-pre'>{_highlight_text(text, keywords)}</pre>"


def _render_zip_index_html(raw_bytes, doc_id, embed=False):
    """Рендерит оглавление ZIP-архива с кнопками «Просмотр» и «Скачать» для каждого файла."""
    rows = []
    emb_q = "&embed=1" if embed else ""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        for idx, info in enumerate(zf.infolist()):
            if info.is_dir():
                continue
            decoded_name = _decode_zip_filename(info)
            ext = os.path.splitext(decoded_name)[1].lower()
            can_preview = ext in PREVIEWABLE_EXTS
            entry_param = quote(str(idx), safe="")
            preview_url = f"/pmk_tenders/doc/{doc_id}/preview?entry={entry_param}{emb_q}"
            dl_url = f"/pmk_tenders/doc/{doc_id}/preview?entry={entry_param}&download=1"

            actions = []
            if can_preview:
                actions.append(f"<a class='pmk-btn pmk-btn--primary' href='{preview_url}'>Просмотр</a>")
            actions.append(f"<a class='pmk-btn' href='{dl_url}'>Скачать</a>")

            rows.append(
                "<tr>"
                f"<td class='pmk-zip-name'>{html.escape(decoded_name)}</td>"
                f"<td class='pmk-zip-ext'>{html.escape(ext.lstrip('.').upper() or '—')}</td>"
                f"<td class='pmk-zip-size'>{html.escape(_format_size(info.file_size))}</td>"
                f"<td class='pmk-zip-act'>{''.join(actions)}</td>"
                "</tr>"
            )

    if not rows:
        return "<p class='pmk-muted'>Архив пустой.</p>"

    return (
        "<div class='pmk-tbl-wrap'><table>"
        "<thead><tr><th>Файл в архиве</th><th>Тип</th><th>Размер</th><th>Действия</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _wrap_page(title, subtitle, body_html, download_url, back_url=None, keywords=None, embed=False):
    kw_badge = ""
    if keywords:
        kw_text = html.escape(", ".join(keywords))
        kw_badge = f"<div class='pmk-kw'>Найдены слова: <b>{kw_text}</b></div>"
    back_btn = f"<a class='pmk-btn' href='{html.escape(back_url)}'>← К архиву</a>" if back_url else ""
    dl_btn = (
        f"<a class='pmk-btn pmk-btn--primary' href='{html.escape(download_url)}'>Скачать файл</a>"
        if download_url else ""
    )
    if embed:
        top_bar = (
            f"<div class='pmk-bar pmk-bar--embed'>"
            f"<div class='pmk-bar__actions'>{back_btn}</div>"
            f"<div class='pmk-bar__title'>{html.escape(title)}</div>"
            f"<div class='pmk-bar__actions'>{dl_btn}</div>"
            f"</div>"
            if back_url else ""
        )
    else:
        top_bar = (
            f"<div class='pmk-bar'>"
            f"<div class='pmk-bar__info'>"
            f"<div class='pmk-bar__title'>{html.escape(title)}</div>"
            f"<div class='pmk-bar__sub'>{html.escape(subtitle)}</div>"
            f"</div>"
            f"<div class='pmk-bar__actions'>{back_btn}{dl_btn}</div>"
            f"</div>"
        )
    wrap_cls = "pmk-wrap pmk-wrap--embed" if embed else "pmk-wrap"
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)} — Предпросмотр · ПМК ERP</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
    background: #f5f6f8;
    color: #1f2328;
    line-height: 1.5;
  }}
  .pmk-bar {{
    position: sticky; top: 0; z-index: 10;
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    padding: 12px 24px;
    background: #ffffff;
    border-bottom: 1px solid #e2e6ec;
  }}
  .pmk-bar__info {{ min-width: 0; }}
  .pmk-bar__title {{
    font-size: 15px; font-weight: 600; color: #1f2328;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }}
  .pmk-bar__sub {{ font-size: 12px; color: #6b7280; margin-top: 2px; }}
  .pmk-bar__actions {{ display: flex; gap: 8px; flex-shrink: 0; }}
  .pmk-btn {{
    display: inline-flex; align-items: center; gap: 6px;
    padding: 6px 12px; border-radius: 8px;
    border: 1px solid #d8dde4; background: #ffffff; color: #1f2328;
    font-size: 13px; font-weight: 500; text-decoration: none; cursor: pointer;
  }}
  .pmk-btn:hover {{ background: #f3f4f6; }}
  .pmk-btn--primary {{ background: #1f2328; border-color: #1f2328; color: #ffffff; }}
  .pmk-btn--primary:hover {{ background: #32383f; }}
  .pmk-wrap {{ max-width: 1180px; margin: 20px auto 40px; padding: 0 20px; }}
  .pmk-wrap--embed {{ max-width: none; margin: 0; padding: 16px 20px 28px; }}
  .pmk-bar--embed {{ padding: 8px 20px; }}
  .pmk-card {{
    background: #ffffff; border: 1px solid #e2e6ec; border-radius: 12px;
    padding: 24px 28px; box-shadow: 0 1px 2px rgba(16, 24, 40, 0.03);
  }}
  .pmk-kw {{
    margin-bottom: 16px; padding: 8px 12px; border-radius: 8px;
    background: #fef9c3; border: 1px solid #fde047; font-size: 13px; color: #713f12;
  }}
  .pmk-hl {{ background: #fef08a; color: #1f2328; padding: 0 2px; border-radius: 3px; }}
  .pmk-card h3 {{ font-size: 16px; margin: 18px 0 8px; color: #111827; }}
  .pmk-card p {{ margin: 0 0 10px; font-size: 14px; }}
  .pmk-pre {{
    margin: 0; white-space: pre-wrap; word-break: break-word;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px;
  }}
  .pmk-tbl-wrap {{ overflow-x: auto; margin: 12px 0; border: 1px solid #e2e6ec; border-radius: 8px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{
    padding: 8px 10px; border-bottom: 1px solid #eef0f3; border-right: 1px solid #eef0f3;
    text-align: left; vertical-align: top;
  }}
  th {{ background: #f8f9fb; font-weight: 600; color: #374151; }}
  tr:last-child td {{ border-bottom: 0; }}
  th:last-child, td:last-child {{ border-right: 0; }}
  .pmk-zip-ext {{ width: 70px; color: #6b7280; }}
  .pmk-zip-size {{ width: 95px; color: #6b7280; white-space: nowrap; }}
  .pmk-zip-act {{ width: 190px; white-space: nowrap; display: flex; gap: 6px; }}
  .pmk-tabs {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; }}
  .pmk-tab {{
    padding: 6px 12px; border-radius: 8px; border: 1px solid #d8dde4;
    background: #f8f9fb; color: #374151; font-size: 13px; cursor: pointer;
  }}
  .pmk-tab.active {{ background: #1f2328; border-color: #1f2328; color: #ffffff; }}
  .pmk-panel {{ display: none; }}
  .pmk-panel.active {{ display: block; }}
  .pmk-note {{ margin-top: 10px; font-size: 12px; color: #6b7280; }}
  .pmk-muted {{ color: #6b7280; font-size: 14px; }}
</style>
</head>
<body>
  {top_bar}
  <div class="{wrap_cls}">
    <div class="pmk-card">
      {kw_badge}
      {body_html}
    </div>
  </div>
</body>
</html>"""


def _disposition_header(filename, inline=True):
    disp = "inline" if inline else "attachment"
    encoded = quote(filename, safe="")
    ascii_fallback = re.sub(r"[^\x20-\x7E]", "_", filename).replace('"', "'") or "document"
    return f"{disp}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


class PmkTendersPreviewController(http.Controller):

    @http.route(
        "/pmk_tenders/doc/<int:doc_id>/preview",
        type="http",
        auth="user",
        methods=["GET"],
        csrf=False,
    )
    def preview_doc(self, doc_id, entry=None, download=None, embed=None, **kwargs):
        is_embed = str(embed) in ("1", "true")
        doc = request.env["pmk.tender.doc"].browse(doc_id).exists()
        if not doc:
            return Response("Документ не найден.", status=404, mimetype="text/plain; charset=utf-8")
        try:
            doc.check_access("read")
        except AccessError:
            return Response("Нет доступа к документу.", status=403, mimetype="text/plain; charset=utf-8")

        if not doc.file_url:
            return Response("У документа нет ссылки на ЕИС.", status=404, mimetype="text/plain; charset=utf-8")

        tender = doc.tender_id
        subtitle = f"Контракт № {tender.reg_num} · {tender.winner_display or ''}".strip(" ·")
        keywords = [
            k.strip() for k in (doc.matched_keywords or tender.matched_keywords or "").split(",") if k.strip()
        ]
        dl_url = f"/pmk_tenders/doc/{doc.id}/preview?download=1"

        try:
            raw_bytes, header_name, content_type = _fetch_eis_file(doc.file_url)
        except Exception as exc:
            _logger.warning("pmk_tenders preview download failed for doc %s: %s", doc.id, exc)
            err_html = _wrap_page(
                doc.file_name or "Документ",
                subtitle,
                f"<p class='pmk-muted'>Не удалось загрузить файл с ЕИС: {html.escape(str(exc))}</p>",
                doc.file_url,
                embed=is_embed,
            )
            return Response(err_html, status=502, mimetype="text/html; charset=utf-8")

        file_name = doc.file_name or "Документ"
        if header_name and (file_name == "Документ" or "." not in file_name):
            file_name = header_name
        ext = _detect_ext(raw_bytes, file_name, content_type)
        if ext and not file_name.lower().endswith(ext):
            file_name = f"{file_name}{ext}"
        # Автоматически исправляем в БД безликое имя «Документ» на реальное имя/формат
        if file_name and file_name != (doc.file_name or "") and (
            (doc.file_name or "") == "Документ" or "." not in (doc.file_name or "")
        ):
            try:
                doc.sudo().write({"file_name": file_name[:255]})
            except Exception:
                pass
        back_url = None

        # Если открываем конкретный файл внутри ZIP-архива
        if ext == ".zip" and entry is not None and str(entry).isdigit():
            entry_idx = int(entry)
            try:
                with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                    infos = zf.infolist()
                    if entry_idx < 0 or entry_idx >= len(infos):
                        return Response("Файл в архиве не найден.", status=404, mimetype="text/plain; charset=utf-8")
                    info = infos[entry_idx]
                    if info.file_size > MAX_ZIP_ENTRY_BYTES:
                        raise ValueError("Файл внутри архива больше 20 МБ.")
                    file_name = os.path.basename(_decode_zip_filename(info)) or f"file_{entry_idx}"
                    raw_bytes = zf.read(info)
                    ext = _detect_ext(raw_bytes, file_name)
                    back_url = f"/pmk_tenders/doc/{doc.id}/preview" + ("?embed=1" if is_embed else "")
                    dl_url = f"/pmk_tenders/doc/{doc.id}/preview?entry={entry_idx}&download=1"
            except Exception as exc:
                err_html = _wrap_page(
                    doc.file_name or "Архив",
                    subtitle,
                    f"<p class='pmk-muted'>Не удалось открыть файл из архива: {html.escape(str(exc))}</p>",
                    dl_url,
                    back_url=f"/pmk_tenders/doc/{doc.id}/preview" + ("?embed=1" if is_embed else ""),
                    embed=is_embed,
                )
                return Response(err_html, status=400, mimetype="text/html; charset=utf-8")

        # Принудительное скачивание (через наш сервер с сертификатом Минцифры)
        if str(download) in ("1", "true"):
            mime = INLINE_BINARY_MIMES.get(ext) or mimetypes.guess_type(file_name)[0] or "application/octet-stream"
            return Response(
                raw_bytes,
                status=200,
                mimetype=mime,
                headers={"Content-Disposition": _disposition_header(file_name, inline=False)},
            )

        # Нативный просмотр PDF и изображений прямо в браузере
        if ext in INLINE_BINARY_MIMES:
            return Response(
                raw_bytes,
                status=200,
                mimetype=INLINE_BINARY_MIMES[ext],
                headers={"Content-Disposition": _disposition_header(file_name, inline=True)},
            )

        # HTML-предпросмотр для ZIP / DOCX / XLSX / TXT / CSV
        try:
            if ext == ".zip":
                body_html = _render_zip_index_html(raw_bytes, doc.id, embed=is_embed)
            elif ext == ".docx":
                body_html = _render_docx_html(raw_bytes, keywords)
            elif ext in (".xlsx", ".xlsm"):
                body_html = _render_xlsx_html(raw_bytes, keywords)
            elif ext in (".txt", ".csv"):
                body_html = _render_text_html(raw_bytes, keywords)
            elif ext in (".html", ".htm"):
                body_html = _render_html_doc(raw_bytes)
            else:
                body_html = (
                    f"<p class='pmk-muted'>Встроенный предпросмотр для формата <b>{html.escape(ext or 'без расширения')}</b> "
                    f"не поддерживается. Нажмите «Скачать файл» справа сверху.</p>"
                )
        except Exception as exc:
            _logger.warning("pmk_tenders preview render error (%s): %s", file_name, exc)
            body_html = (
                f"<p class='pmk-muted'>Не удалось построить предпросмотр ({html.escape(str(exc))}). "
                f"Нажмите «Скачать файл» справа сверху.</p>"
            )

        page_html = _wrap_page(
            file_name, subtitle, body_html, dl_url, back_url=back_url, keywords=keywords, embed=is_embed
        )
        return Response(page_html, status=200, mimetype="text/html; charset=utf-8")
