# -*- coding: utf-8 -*-
"""Скачивание вложений с zakupki.gov.ru и поиск ключевых слов внутри ТЗ и смет."""
import io
import logging
import os
import re
from urllib.parse import urljoin, urlparse
import zipfile

import requests

ALLOWED_DOC_HOSTS = ("zakupki.gov.ru",)


def _is_allowed_doc_url(url):
    """Разрешаем скачивание вложений только по HTTPS с zakupki.gov.ru (защита от SSRF)."""
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    return any(host == dom or host.endswith("." + dom) for dom in ALLOWED_DOC_HOSTS)

try:
    import docx
except ImportError:
    docx = None

try:
    import openpyxl
except ImportError:
    openpyxl = None

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None

_logger = logging.getLogger(__name__)

SUPPORTED_EXTS = {".docx", ".xlsx", ".xlsm", ".pdf", ".txt", ".csv", ".zip"}
SKIP_EXTS = {".sig", ".p7s", ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".dwg", ".dxf", ".mp4"}


def find_keywords_in_text(text, keywords):
    """Ищет основы ключевых слов в тексте (без учёта регистра), возвращает (matched_list, snippet)."""
    if not text or not keywords:
        return [], ""
    normalized = re.sub(r"\s+", " ", text)
    lower = normalized.lower()

    matched = []
    snippets = []
    for kw in keywords:
        kw_low = kw.lower().strip()
        if not kw_low:
            continue
        pos = lower.find(kw_low)
        if pos != -1:
            matched.append(kw_low)
            if len(snippets) < 3:
                start = max(0, pos - 70)
                end = min(len(normalized), pos + len(kw_low) + 90)
                frag = normalized[start:end].strip()
                snippets.append(f"«…{frag}…»")
    return matched, " | ".join(snippets)


def _extract_docx(raw_bytes):
    if not docx:
        return ""
    document = docx.Document(io.BytesIO(raw_bytes))
    parts = [p.text for p in document.paragraphs if p.text]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
            if cells:
                parts.append(" ".join(cells))
    return "\n".join(parts)


def _extract_xlsx(raw_bytes):
    if not openpyxl:
        return ""
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    parts = []
    try:
        for ws in wb.worksheets[:10]:
            row_count = 0
            for row in ws.iter_rows(values_only=True):
                row_count += 1
                if row_count > 3000:
                    break
                vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if vals:
                    parts.append(" ".join(vals))
    finally:
        wb.close()
    return "\n".join(parts)


def _extract_pdf(raw_bytes):
    if not fitz:
        return ""
    parts = []
    with fitz.open(stream=raw_bytes, filetype="pdf") as doc:
        for page in doc[:80]:
            txt = page.get_text("text")
            if txt:
                parts.append(txt)
    return "\n".join(parts)


def extract_text_from_bytes(filename, raw_bytes, depth=0):
    """Извлекает текст из одного файла или ZIP-архива (до глубины 2)."""
    ext = os.path.splitext(filename.lower())[1]
    if ext in SKIP_EXTS:
        return "", False

    try:
        if ext == ".docx":
            return _extract_docx(raw_bytes), True
        if ext in (".xlsx", ".xlsm"):
            return _extract_xlsx(raw_bytes), True
        if ext == ".pdf":
            return _extract_pdf(raw_bytes), True
        if ext in (".txt", ".csv"):
            for enc in ("utf-8", "cp1251"):
                try:
                    return raw_bytes.decode(enc), True
                except UnicodeDecodeError:
                    continue
            return raw_bytes.decode("utf-8", errors="ignore"), True
        if ext == ".zip" and depth < 2:
            texts = []
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for info in zf.infolist()[:30]:
                    if info.is_dir() or info.file_size > 20 * 1024 * 1024:
                        continue
                    inner_name = info.filename
                    inner_ext = os.path.splitext(inner_name.lower())[1]
                    if inner_ext not in SUPPORTED_EXTS:
                        continue
                    inner_bytes = zf.read(info)
                    txt, ok = extract_text_from_bytes(inner_name, inner_bytes, depth=depth + 1)
                    if ok and txt:
                        texts.append(txt)
            return "\n".join(texts), bool(texts)
    except Exception as exc:
        _logger.debug("Failed parsing %s: %s", filename, exc)
    return "", False


class DocumentScanner:
    def __init__(self, max_mb=25, verify_ssl=True, timeout=25):
        self.max_bytes = max(1, int(max_mb)) * 1024 * 1024
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (compatible; PMK-Tenders-Worker/1.0)",
        })

    def scan_attachments(self, attachments, keywords, max_files=8):
        """Скачивает поддерживаемые файлы и ищет ключевые слова. Возвращает отчёт по файлам."""
        results = []
        all_matched = []
        all_snippets = []
        scanned = 0

        # Приоритезируем файлы с ТЗ, сметами, спецификациями и описанием объекта закупки
        def priority(att):
            n = (att.get("file_name") or "").lower()
            if any(w in n for w in ("тз", "техническ", "смет", "специфик", "описан", "дефект", "ведомост")):
                return 0
            return 1

        ordered = sorted(attachments or [], key=priority)

        for att in ordered:
            fname = att.get("file_name") or "Документ"
            url = att.get("file_url") or ""
            ext = os.path.splitext(fname.lower())[1]

            entry = {
                "file_name": fname,
                "file_url": url,
                "parsed_ok": False,
                "matched_keywords": "",
                "snippet": "",
            }

            if scanned < max_files and url and ext in SUPPORTED_EXTS:
                scanned += 1
                raw = self._download(url)
                if raw:
                    text, parsed_ok = extract_text_from_bytes(fname, raw)
                    entry["parsed_ok"] = parsed_ok
                    if parsed_ok and text:
                        matched, snippet = find_keywords_in_text(text, keywords)
                        if matched:
                            entry["matched_keywords"] = ", ".join(matched)
                            entry["snippet"] = snippet
                            for kw in matched:
                                if kw not in all_matched:
                                    all_matched.append(kw)
                            all_snippets.append(f"[{fname}] {snippet}")

            results.append(entry)

        return {
            "docs": results,
            "matched_keywords": all_matched,
            "snippets": "\n".join(all_snippets[:8]),
        }

    def _download(self, url):
        current = str(url or "").strip()
        try:
            for _ in range(4):
                if not _is_allowed_doc_url(current):
                    _logger.warning("Blocked non-EIS attachment URL: %s", current[:120])
                    return None
                with self.session.get(
                    current,
                    stream=True,
                    timeout=self.timeout,
                    verify=self.verify_ssl,
                    allow_redirects=False,
                ) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location")
                        if not loc:
                            return None
                        current = urljoin(current, loc)
                        continue
                    if resp.status_code != 200:
                        return None
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit() and int(cl) > self.max_bytes:
                        return None
                    buf = io.BytesIO()
                    total = 0
                    for chunk in resp.iter_content(chunk_size=65536):
                        total += len(chunk)
                        if total > self.max_bytes:
                            return None
                        buf.write(chunk)
                    return buf.getvalue()
            return None
        except requests.RequestException as exc:
            _logger.debug("Download failed %s: %s", current, exc)
            return None
