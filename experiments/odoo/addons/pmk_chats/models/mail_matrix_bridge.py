# -*- coding: utf-8 -*-
"""Мост Почта ПМК (mail.client.message) ↔ Matrix / Element X.

Архитектура (Вариант А + двусторонние ответы):
- Отдельное пространство (Matrix Space) «Почта ПМК» в Element X.
- 1 отправитель (email) = 1 комната внутри Space («Имя / Компания · Почта»).
- Рассылки, банки, noreply и спам отсекаются фильтром в тихую комнату «Рассылки, банки и спам».
- Тело письма очищается от цитат прошлых ответов; вложения пересылаются файлами/картинками.
- Ответ сотрудника в комнате клиента в Element X отправляет письмо через mail.client.compose
  (в тестовом/нейтрализованном режиме сохраняет черновик без реальной отправки наружу).
"""
import base64
import hashlib
import html as html_lib
import io
import json
import logging
import mimetypes
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.utils import parseaddr

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext

_logger = logging.getLogger(__name__)

DEFAULT_NOISE_PATTERNS = "\n".join([
    "noreply", "no-reply", "no_reply", "donotreply", "do-not-reply",
    "mailer-daemon", "postmaster", "bounce", "notifications@", "notify@",
    "newsletter", "digest", "subscribe", "unsubscribe", "promo@", "marketing@",
    "info@mailer", "news@", "robot@", "auto@", "system@", "support@mail.ru",
    "sberbank.ru", "sber.ru", "tbank.ru", "tinkoff.ru", "alfabank.ru", "vtb.ru",
    "tochka.com", "modulbank.ru", "raiffeisen.ru", "gazprombank.ru",
    "ozon.ru", "wildberries.ru", "wb.ru", "avito.ru", "hh.ru", "superjob.ru",
    "gosuslugi.ru", "nalog.ru", "yandex.ru", "e.mail.ru", "corp.mail.ru",
    "kontur.ru", "sbis.ru", "moysklad.ru", "bitrix24", "amocrm",
    "beget.com", "reg.ru", "firstvds.ru", "timeweb", "selectel",
    "b2b-center.ru", "marketplace@", "tender@", "zakupki",
    "github.com", "google.com", "apple.com", "vk.com", "telegram.org",
])

_QUOTE_SPLIT_RE = re.compile(
    r"(?im)^[\s>]*("
    r"-{2,}\s*(?:Original Message|Исходное сообщение|Пересылаемое сообщение|Forwarded message)\s*-{2,}|"
    r"On\s+.{5,140}\s+wrote:\s*$|"
    r"(?:Пн|Вт|Ср|Чт|Пт|Сб|Вс|Понедельник|Вторник|Среда|Четверг|Пятница|Суббота|Воскресенье)[,\s].{5,160}(?:писал|написал|от\s).{0,80}:\s*$|"
    r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}[,\s]+.{0,140}(?:писал|написал|wrote).{0,40}:\s*$|"
    r"\*?\s*(?:From|От|От кого)\s*:?\s*\*?\s+.{2,160}$|"
    r"\*?\s*(?:Sent|Отправлено)\s*:?\s*\*?\s+.{4,120}$|"
    r"\*?\s*Внимание\s*:?\s*\*?\s*Это внешнее электронное письмо"
    r")"
)
_HTML_QUOTE_RE = re.compile(
    r"(?is)(<blockquote\b[^>]*>.*|<(?:div|table)\b[^>]*(?:gmail_quote|yahoo_quoted|divRplyFwdMsg|appendonsend|OutlookMessageHeader)[^>]*>.*)"
)
_FOOTNOTE_REF_RE = re.compile(r"\s*\[\d+\]")
_FOOTNOTE_DEF_RE = re.compile(r"(?m)^\[\d+\]\s+(?:mailto:|https?://).+$")

# Мусорные вложения из подписей и трекеров (mail.ru, Outlook, Apple Mail)
_JUNK_ATT_NAME_RE = re.compile(
    r"^(?:mailrusigimg_|image\d{3,}|img_?\d{1,3}\.(?:png|gif|jpe?g)$|"
    r"sig(?:nature)?|logo|banner|icon|spacer|pixel|tracking|vcard|smime)",
    re.I,
)
_JUNK_ATT_EXTS = (".vcf", ".p7s")

_FREE_MAIL_DOMAINS = {
    "mail.ru", "bk.ru", "list.ru", "inbox.ru", "internet.ru",
    "gmail.com", "googlemail.com", "yandex.ru", "ya.ru", "yandex.com",
    "rambler.ru", "lenta.ru", "myrambler.ru", "icloud.com", "me.com",
    "outlook.com", "hotmail.com", "live.com", "yahoo.com", "proton.me", "protonmail.com",
}
_MAILRU_DOMAINS = {"mail.ru", "bk.ru", "list.ru", "inbox.ru", "internet.ru"}
_AVATAR_PALETTE = [
    (59, 130, 246),   # blue
    (99, 102, 241),   # indigo
    (14, 165, 233),   # sky
    (20, 184, 166),   # teal
    (16, 185, 129),   # emerald
    (245, 158, 11),   # amber
    (234, 88, 12),    # orange
    (225, 29, 72),    # rose
    (168, 85, 247),   # purple
    (100, 116, 139),  # slate
    (2, 132, 199),    # deep sky
    (5, 150, 105),    # deep emerald
]


def _pick_initials(display_name, sender_email):
    name = (display_name or "").replace(" · Почта", "").strip()
    # Убираем ООО / ИП / АО / скобки
    cleaned = re.sub(r"\([^)]*\)", " ", name)
    cleaned = re.sub(r'\b(?:ооо|ип|ао|зао|пао|тд|гк)\b', " ", cleaned, flags=re.I)
    words = [w for w in re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", cleaned) if len(w) >= 1]
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    if len(words) == 1:
        return words[0][:2].upper()
    local = (sender_email or "?").split("@", 1)[0]
    letters = re.findall(r"[A-Za-zА-Яа-яЁё0-9]", local)
    return "".join(letters[:2]).upper() or "@"


def _fetch_url_bytes(url, timeout=4):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status == 200:
                return r.read()
    except Exception:
        return None
    return None


def _build_sender_avatar_png(sender_email, display_name, partner=None):
    """Собрать PNG 192x192 для почтового отправителя:
      1) Фото/лого из карточки контрагента в Odoo;
      2) Логотип корпоративного домена (favicon.yandex.net);
      3) Реальная аватарка Mail.ru (если не пустая заглушка);
      4) Фирменная цветная аватарка с инициалами;
    + аккуратный бейджик синего конвертика в правом нижнем углу.
    """
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except Exception:
        return None

    size = 192
    email_l = (sender_email or "").strip().lower()
    domain = email_l.split("@", 1)[1] if "@" in email_l else ""

    base_img = None
    is_logo = False

    # 1. Фото из карточки Odoo
    if partner and getattr(partner, "image_128", False):
        try:
            raw = base64.b64decode(partner.image_128)
            im = Image.open(io.BytesIO(raw)).convert("RGBA")
            if im.width >= 32 and im.height >= 32:
                base_img = ImageOps.fit(im, (size, size), method=Image.LANCZOS)
        except Exception:
            base_img = None

    # 2. Логотип корпоративного домена
    if base_img is None and domain and domain not in _FREE_MAIL_DOMAINS:
        raw = _fetch_url_bytes(f"https://favicon.yandex.net/favicon/v2/https://{urllib.parse.quote(domain)}?size=120&stub=1", timeout=4)
        if raw and len(raw) > 900:
            try:
                im = Image.open(io.BytesIO(raw)).convert("RGBA")
                # Отсекаем стандартную мелкую заглушку-глобус (<32px)
                if im.width >= 32 and im.height >= 32:
                    canvas = Image.new("RGBA", (size, size), (255, 255, 255, 255))
                    im.thumbnail((128, 128), Image.LANCZOS)
                    ox = (size - im.width) // 2
                    oy = (size - im.height) // 2
                    canvas.paste(im, (ox, oy), im)
                    base_img = canvas
                    is_logo = True
            except Exception:
                base_img = None

    # 3. Аватарка Mail.ru (отфильтровываем пустую стандартную заглушку 2061 байт)
    if base_img is None and domain in _MAILRU_DOMAINS and email_l:
        raw = _fetch_url_bytes(f"https://filin.mail.ru/pic?email={urllib.parse.quote(email_l)}&width=180&height=180&d=404", timeout=4)
        if raw and len(raw) > 2500:
            try:
                im = Image.open(io.BytesIO(raw)).convert("RGBA")
                if im.width >= 48 and im.height >= 48:
                    base_img = ImageOps.fit(im, (size, size), method=Image.LANCZOS)
            except Exception:
                base_img = None

    # 4. Fallback: стильный цветной фон + инициалы
    if base_img is None:
        h = int(hashlib.md5((email_l or display_name or "mail").encode("utf-8")).hexdigest()[:8], 16)
        rgb = _AVATAR_PALETTE[h % len(_AVATAR_PALETTE)]
        base_img = Image.new("RGBA", (size, size), rgb + (255,))
        draw = ImageDraw.Draw(base_img)
        initials = _pick_initials(display_name, sender_email)
        font = None
        for fp in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ):
            try:
                font = ImageFont.truetype(fp, 74)
                break
            except Exception:
                continue
        if font is None:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), initials, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = (size - tw) / 2 - bbox[0]
        ty = (size - th) / 2 - bbox[1] - 2
        draw.text((tx, ty), initials, fill=(255, 255, 255, 255), font=font)

    # Если это логотип на белом фоне — добавим тонкую светло-серую рамку по краю круга
    draw = ImageDraw.Draw(base_img)
    if is_logo:
        draw.ellipse((2, 2, size - 3, size - 3), outline=(226, 232, 240, 255), width=3)

    # Бейджик конвертика в правом нижнем углу (как значок MAX)
    bx0, by0, bx1, by1 = 130, 130, 188, 188
    draw.ellipse((bx0 - 4, by0 - 4, bx1 + 4, by1 + 4), fill=(255, 255, 255, 255))
    draw.ellipse((bx0, by0, bx1, by1), fill=(37, 99, 235, 255))
    # Белый конвертик внутри бейджика
    ex0, ey0, ex1, ey1 = 143, 148, 175, 170
    draw.rounded_rectangle((ex0, ey0, ex1, ey1), radius=3, outline=(255, 255, 255, 255), width=3)
    draw.line([(ex0 + 2, ey0 + 2), (159, 160), (ex1 - 2, ey0 + 2)], fill=(255, 255, 255, 255), width=3)

    out = io.BytesIO()
    base_img.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _fmt_size(size_b):
    b = int(size_b or 0)
    if b >= 1024 * 1024:
        return ("%.1f МБ" % (b / (1024.0 * 1024.0))).replace(".", ",")
    if b >= 1024:
        return "%d КБ" % max(1, round(b / 1024.0))
    return "%d Б" % b


def _is_junk_attachment(part):
    """Определить, является ли вложение картинкой из подписи / трекером / служебным файлом."""
    fname = (part.name or "").strip()
    fl = fname.lower()
    mime = (part.content_type or mimetypes.guess_type(fname)[0] or "").lower()
    size_b = int(part.file_size or 0)
    if any(fl.endswith(ext) for ext in _JUNK_ATT_EXTS):
        return True
    if _JUNK_ATT_NAME_RE.match(fname):
        return True
    if mime.startswith("image/"):
        if size_b and size_b < 12 * 1024:
            return True
        if mime == "image/gif" and size_b and size_b < 50 * 1024:
            return True
        if (getattr(part, "is_inline", False) or getattr(part, "content_id", "")) and size_b < 65 * 1024:
            return True
    return False


def _folder_icon(folder_name):
    fl = (folder_name or "").strip().lower()
    if "отправлен" in fl or "sent" in fl:
        return "📤"
    if "спам" in fl or "spam" in fl or "junk" in fl:
        return "🚫"
    if "корзин" in fl or "trash" in fl:
        return "🗑"
    if "рассыл" in fl or "новост" in fl or "соцсет" in fl:
        return "📢"
    if "расчет" in fl or "расчёт" in fl:
        return "🧮"
    if "счет" in fl or "счёт" in fl:
        return "📑"
    if "чертеж" in fl or "чертёж" in fl:
        return "📐"
    if "прайс" in fl:
        return "📊"
    if "черновик" in fl or "draft" in fl:
        return "📝"
    if "архив" in fl or "archive" in fl:
        return "🗄"
    if "документ" in fl or "чек" in fl:
        return "📄"
    return "📁"


def _is_inbox_folder(folder_name):
    fl = (folder_name or "").strip().lower()
    return (not fl) or ("входящ" in fl) or (fl == "inbox")


def _is_sent_folder(folder_name):
    fl = (folder_name or "").strip().lower()
    return ("отправлен" in fl) or ("sent" in fl)


def _is_spam_or_trash_folder(folder_name):
    fl = (folder_name or "").strip().lower()
    return any(w in fl for w in ("спам", "spam", "junk", "корзин", "trash", "рассыл", "новост", "соцсет"))


def _extract_email(raw):
    name, addr = parseaddr(raw or "")
    addr = (addr or "").strip().lower()
    if not addr and raw and "@" in raw:
        m = re.search(r"[\w.+-]+@[\w.-]+\.\w+", raw)
        if m:
            addr = m.group(0).lower()
    return (name or "").strip(), addr


def _clean_email_body(html_body, preview_text="", max_len=1600):
    """Очистить тело письма от HTML, сохранив реальные переносы строк (<div>, <p>, <br>, <li>, <tr>),
    отрезать хвосты цитат Outlook/Gmail/Mail.ru, сноски и подписи."""
    src_html = html_body or ""
    if src_html:
        # До конвертации в текст отрезаем стандартные блоки цитат HTML
        m_hq = _HTML_QUOTE_RE.search(src_html)
        if m_hq and m_hq.start() > 20:
            src_html = src_html[:m_hq.start()]
        # Убираем head/style/script целиком
        s = re.sub(r"(?is)<(?:head|style|script)\b[^>]*>.*?</(?:head|style|script)>", "", src_html)
        # Сохраняем переносы строк на блочных тегах (Mail.ru оборачивает каждую строку в <div>)
        s = re.sub(r"(?i)<br\s*/?>", "\n", s)
        s = re.sub(r"(?i)</(?:div|p|li|tr|h[1-6]|blockquote)>", "\n", s)
        s = re.sub(r"(?i)<(?:li)\b[^>]*>", "• ", s)
        s = re.sub(r"(?i)<(?:td|th)\b[^>]*>", " ", s)
        s = re.sub(r"<[^>]+>", "", s)
        text = html_lib.unescape(s)
    else:
        text = preview_text or ""

    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\r\n", "\n").replace("\r", "\n")
    # Убираем сноски [1] mailto:..., маркеры inline-картинок "Image cid:..." и лишние табы
    text = _FOOTNOTE_DEF_RE.sub("", text)
    text = _FOOTNOTE_REF_RE.sub("", text)
    text = re.sub(r"Image\s+cid:\S+", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)

    # Отрезаем хвост цитирования по разделителям Outlook / Gmail / Mail.ru
    m = _QUOTE_SPLIT_RE.search(text)
    if m and m.start() > 10:
        text = text[:m.start()]

    # Убираем строки-цитаты, подпись "С уважением..." (если до неё есть суть письма) и лишние пустые строки
    out_lines = []
    blank_streak = 0
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith(">"):
            continue
        if re.match(r"^(?:_{3,}|-{2,}|={3,})$", s):
            if len("\n".join(out_lines).strip()) > 20:
                break
            continue
        if re.match(r"^(?:с\s+уважением|best\s+regards|kind\s+regards|regards)[,!.\s]*$", s, re.I):
            if len("\n".join(out_lines).strip()) > 15:
                break
        if not s:
            blank_streak += 1
            if blank_streak <= 1 and out_lines:
                out_lines.append("")
        else:
            blank_streak = 0
            clean_line = re.sub(r"\*\s*([^*\n]+?)\s*\*", r"\1", s)
            out_lines.append(clean_line)

    cleaned = "\n".join(out_lines).strip()
    if not cleaned:
        cleaned = (preview_text or "").strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip() + "\n… (сокращено — откройте целиком в ERP)"
    return cleaned


class PmkMailMatrixBridge(models.Model):
    _name = "pmk.mail.matrix.bridge"
    _description = "Мост Почта ПМК ↔ Matrix (Element X)"

    name = fields.Char("Название", required=True, default="Почта ПМК → Element X")
    active = fields.Boolean("Активен", default=True)
    account_id = fields.Many2one("mail.client.account", "Почтовый ящик ERP", required=True, ondelete="cascade")

    homeserver_url = fields.Char("Сервер Matrix", required=True, default="https://chat.erppark.ru")
    bot_user_id = fields.Char("Matrix ID бота", required=True, default="@mailbot:chat.erppark.ru")
    bot_access_token = fields.Char("Токен бота (access_token)")

    space_room_id = fields.Char("ID пространства «Почта ПМК»", readonly=True)
    subspace_inbox_id = fields.Char("Подпространство «Входящие»", readonly=True)
    subspace_work_id = fields.Char("Подпространство «Рабочие папки»", readonly=True)
    subspace_archive_id = fields.Char("Подпространство «Отправленные и архив»", readonly=True)
    subspace_quiet_id = fields.Char("Подпространство «Рассылки, спам, корзина»", readonly=True)
    quiet_room_id = fields.Char("ID тихой комнаты «Рассылки, банки и спам»", readonly=True)
    member_mxids = fields.Text(
        "Участники (Matrix ID, по одному в строке)",
        default="@anton:chat.erppark.ru",
        help="Кого автоматически приглашать в пространство «Почта ПМК» и комнаты писем.",
    )

    allow_reply_from_matrix = fields.Boolean("Разрешить ответы на письма из Element X", default=True)
    dry_run = fields.Boolean(
        "Тестовый режим (не отправлять реальные письма наружу)",
        default=True,
        help="В тестовом режиме ответы из Element X сохраняются в черновики ERP без отправки через SMTP.",
    )
    noise_patterns = fields.Text(
        "Фильтр рассылок, банков и спама (подстроки email/темы)",
        default=DEFAULT_NOISE_PATTERNS,
    )

    last_mail_id = fields.Integer("Последний обработанный ID письма", default=0)
    matrix_since = fields.Char("Matrix sync cursor", copy=False)
    last_sync_at = fields.Datetime("Последняя синхронизация", readonly=True)
    status_note = fields.Char("Статус", readonly=True)

    room_ids = fields.One2many("pmk.mail.matrix.room", "bridge_id", string="Почтовые комнаты")

    # ─── Низкоуровневый Matrix Client API ────────────────────────────────────

    def _mx_call(self, method, path, payload=None, raw_bytes=None, content_type=None, timeout=20, token=None):
        self.ensure_one()
        use_tok = token or self.bot_access_token
        if not use_tok:
            raise UserError(_("Не указан access_token для бота %s.") % (self.bot_user_id or "@mailbot"))
        base = (self.homeserver_url or "https://chat.erppark.ru").rstrip("/")
        url = base + path
        headers = {"Authorization": f"Bearer {use_tok}"}
        data = None
        if raw_bytes is not None:
            data = raw_bytes
            headers["Content-Type"] = content_type or "application/octet-stream"
        elif payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        for attempt in range(4):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                    if not raw:
                        return {}
                    ctype = resp.headers.get("Content-Type", "")
                    if "application/json" in ctype or raw[:1] in (b"{", b"["):
                        return json.loads(raw.decode("utf-8"))
                    return {"raw": raw, "content_type": ctype}
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 429 and attempt < 3:
                    wait_s = 1.5
                    try:
                        wait_s = max(0.5, min(5.0, float(json.loads(body).get("retry_after_ms", 1500)) / 1000.0 + 0.1))
                    except Exception:
                        pass
                    time.sleep(wait_s)
                    continue
                raise UserError(_("Matrix API %s %s → %s: %s") % (method, path, exc.code, body[:300])) from exc
            except Exception as exc:
                raise UserError(_("Ошибка соединения с Matrix (%s): %s") % (base, exc)) from exc

    def _mx_download(self, mxc_url):
        self.ensure_one()
        if not mxc_url or not mxc_url.startswith("mxc://"):
            return b"", "application/octet-stream"
        rest = mxc_url[len("mxc://"):]
        if "/" not in rest:
            return b"", "application/octet-stream"
        srv, mid = rest.split("/", 1)
        base = (self.homeserver_url or "https://chat.erppark.ru").rstrip("/")
        url = f"{base}/_matrix/client/v1/media/download/{urllib.parse.quote(srv)}/{urllib.parse.quote(mid)}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.bot_access_token}"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            return resp.read(), resp.headers.get("Content-Type", "application/octet-stream")

    def _member_list(self):
        self.ensure_one()
        out = []
        for line in (self.member_mxids or "").splitlines():
            m = line.strip()
            if m and m.startswith("@") and ":" in m and m != self.bot_user_id:
                out.append(m)
        return out

    def _is_neutralized(self):
        val = self.env["ir.config_parameter"].sudo().get_param("database.is_neutralized")
        return str(val or "").lower() in ("1", "true", "yes")

    def _is_noise_message(self, msg, sender_email):
        self.ensure_one()
        if getattr(msg, "is_spam", False):
            return True
        if (getattr(msg, "spam_score", 0) or 0) >= 5:
            return True
        folder_name = (msg.folder_id.name or "").lower() if msg.folder_id else ""
        if any(w in folder_name for w in ("spam", "спам", "junk", "trash", "корзин", "рассыл")):
            return True
        email_l = (sender_email or "").lower()
        subj_l = (msg.subject or "").lower()
        patterns = [p.strip().lower() for p in (self.noise_patterns or "").splitlines() if p.strip()]
        for pat in patterns:
            if pat in email_l:
                return True
        # Признаки рассылки в теме
        if any(w in subj_l for w in ("отписаться", "unsubscribe", "дайджест", "акция", "скидк", "вебинар", "выписка по счету", "код подтверждения")):
            return True
        return False

    # ─── Настройка Space «Почта ПМК» и тихой комнаты ─────────────────────────

    def _auto_join_members(self, room_id, members):
        """Автоматически добавить участников в комнату через Synapse Admin API (без кнопки «Разрешить»)."""
        self.ensure_one()
        rid_enc = urllib.parse.quote(room_id, safe="")
        for mxid in members:
            try:
                self._mx_call("POST", f"/_synapse/admin/v1/join/{rid_enc}", {"user_id": mxid})
            except Exception as exc:
                _logger.warning("Auto-join %s to %s failed (invite remains): %s", mxid, room_id, exc)

    def action_setup_space(self):
        """Создать пространство (Space) «Почта ПМК» и тихую комнату рассылок в Matrix."""
        self.ensure_one()
        members = self._member_list()
        domain = (self.bot_user_id.split(":", 1)[1] if ":" in (self.bot_user_id or "") else "chat.erppark.ru")

        if not self.space_room_id:
            res = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
                "name": "Почта ПМК",
                "topic": "Входящая и исходящая почта ПМК Парк (1 клиент = 1 чат)",
                "preset": "private_chat",
                "creation_content": {"type": "m.space"},
                "invite": members,
                "power_level_content_override": {"events_default": 50, "invite": 50},
            })
            self.space_room_id = res.get("room_id")
            self._auto_join_members(self.space_room_id, members)

        if not self.quiet_room_id:
            qres = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
                "name": "🔕 Рассылки и спам",
                "topic": "Автоматически отфильтрованные рассылки, уведомления банков и сервисные письма (без звука).",
                "preset": "private_chat",
                "invite": members,
            })
            qrid = qres.get("room_id")
            self.quiet_room_id = qrid
            self._attach_room_to_space(qrid, domain)
            self._auto_join_members(qrid, members)
            # Сохраняем запись тихой комнаты
            Room = self.env["pmk.mail.matrix.room"].sudo()
            if not Room.search([("bridge_id", "=", self.id), ("is_quiet", "=", True)], limit=1):
                Room.create({
                    "bridge_id": self.id,
                    "sender_email": "__quiet__",
                    "display_name": "Рассылки, банки и спам",
                    "matrix_room_id": qrid,
                    "is_quiet": True,
                })

        # Фиксируем watermark на текущем максимальном ID письма, чтобы не выгружать старую историю
        if not self.last_mail_id:
            latest = self.env["mail.client.message"].sudo().search(
                [("account_id", "=", self.account_id.id)], order="id desc", limit=1
            )
            if latest:
                self.last_mail_id = latest.id

        self.write({
            "status_note": f"Space готов ({self.space_room_id}), тихая комната готова",
            "last_sync_at": fields.Datetime.now(),
        })
        return True

    def _attach_room_to_space(self, child_room_id, domain="chat.erppark.ru", parent_space_id=None, order_key=None):
        self.ensure_one()
        parent_id = parent_space_id or self.space_room_id
        if not parent_id or not child_room_id:
            return
        sp_enc = urllib.parse.quote(parent_id, safe="")
        ch_enc = urllib.parse.quote(child_room_id, safe="")
        child_body = {"via": [domain], "suggested": True}
        if order_key:
            child_body["order"] = order_key
        try:
            self._mx_call("PUT", f"/_matrix/client/v3/rooms/{sp_enc}/state/m.space.child/{ch_enc}", child_body)
            self._mx_call("PUT", f"/_matrix/client/v3/rooms/{ch_enc}/state/m.space.parent/{sp_enc}", {
                "via": [domain],
                "canonical": True,
            })
        except Exception as exc:
            _logger.warning("Space link failed for %s -> %s: %s", parent_id, child_room_id, exc)

    def _detach_room_from_space(self, child_room_id, parent_space_id=None):
        self.ensure_one()
        parent_id = parent_space_id or self.space_room_id
        if not parent_id or not child_room_id:
            return
        sp_enc = urllib.parse.quote(parent_id, safe="")
        ch_enc = urllib.parse.quote(child_room_id, safe="")
        try:
            self._mx_call("PUT", f"/_matrix/client/v3/rooms/{sp_enc}/state/m.space.child/{ch_enc}", {})
        except Exception as exc:
            _logger.warning("Space detach failed for %s -> %s: %s", parent_id, child_room_id, exc)

    def _ensure_subspace(self, field_name, title, topic, order_key="01"):
        """Создать (если ещё нет) вложенное подпространство внутри Space «Почта ПМК»."""
        self.ensure_one()
        existing = self[field_name]
        if existing:
            return existing
        if not self.space_room_id:
            self.action_setup_space()
        members = self._member_list()
        domain = (self.bot_user_id.split(":", 1)[1] if ":" in (self.bot_user_id or "") else "chat.erppark.ru")
        res = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
            "name": title,
            "topic": topic,
            "preset": "private_chat",
            "creation_content": {"type": "m.space"},
            "invite": members,
            "power_level_content_override": {"events_default": 50, "invite": 50},
        })
        sub_id = res.get("room_id")
        if sub_id:
            self[field_name] = sub_id
            self._attach_room_to_space(sub_id, domain=domain, parent_space_id=self.space_room_id, order_key=order_key)
            self._auto_join_members(sub_id, members)
        return sub_id

    def _ensure_all_subspaces(self):
        self.ensure_one()
        return {
            "inbox": self._ensure_subspace(
                "subspace_inbox_id", "📥 Входящие",
                "Переписка с клиентами и поставщиками (1 отправитель = 1 чат)", "01"
            ),
            "work": self._ensure_subspace(
                "subspace_work_id", "💼 Рабочие папки",
                "Счета на оплату, чертежи, прайсы, расчёт заказов и рабочие папки", "02"
            ),
            "archive": self._ensure_subspace(
                "subspace_archive_id", "📤 Отправленные и архив",
                "Отправленные письма, черновики и архив (без звука уведомлений)", "03"
            ),
            "quiet": self._ensure_subspace(
                "subspace_quiet_id", "🔕 Рассылки, спам и корзина",
                "Рассылки, новости, соцсети, спам и корзина (без звука уведомлений)", "04"
            ),
        }

    @staticmethod
    def _subspace_key_for_folder(folder_name):
        fl = (folder_name or "").strip().lower()
        if _is_noise_folder(fl):
            return "quiet"
        if any(w in fl for w in ("отправлен", "sent", "черновик", "draft", "архив", "archive")):
            return "archive"
        return "work"

    def action_organize_subspaces(self):
        """Разложить все существующие комнаты «Почта ПМК» по 4 вложенным подпространствам:
        Входящие / Рабочие папки / Отправленные и архив / Рассылки, спам и корзина."""
        self.ensure_one()
        if not self.space_room_id:
            self.action_setup_space()
        subs = self._ensure_all_subspaces()
        domain = (self.bot_user_id.split(":", 1)[1] if ":" in (self.bot_user_id or "") else "chat.erppark.ru")
        moved = 0
        for room in self.room_ids:
            rid = room.matrix_room_id
            if not rid:
                continue
            if room.sender_email == "__quiet__":
                target = subs["quiet"]
            elif (room.sender_email or "").startswith("__folder__:"):
                fname = room.folder_id.name if room.folder_id else (room.display_name or "")
                target = subs[self._subspace_key_for_folder(fname)]
            else:
                target = subs["inbox"]
            self._attach_room_to_space(rid, domain=domain, parent_space_id=target)
            self._detach_room_from_space(rid, parent_space_id=self.space_room_id)
            moved += 1
        self.write({
            "status_note": f"Подпространства настроены, разложено комнат: {moved}",
            "last_sync_at": fields.Datetime.now(),
        })
        return True

    def _own_org_partner_ids(self):
        """ID партнёров наших собственных организаций (ИП Чулков, ООО ПМК Парк и т.д.),
        чтобы они никогда не подставлялись названием чата клиента."""
        ids = set()
        if self.env.company and self.env.company.partner_id:
            ids.add(self.env.company.partner_id.id)
        if "pmk.org" in self.env:
            for org in self.env["pmk.org"].sudo().search([]):
                if getattr(org, "partner_id", False):
                    ids.add(org.partner_id.id)
                    if org.partner_id.commercial_partner_id:
                        ids.add(org.partner_id.commercial_partner_id.id)
        return ids

    def _resolve_client_partner(self, sender_email, msg_partner=None):
        """Найти реального партнёра по email (исключая наши собственные организации)."""
        own_ids = self._own_org_partner_ids()
        Partner = self.env["res.partner"].sudo()
        if sender_email:
            found = Partner.search([
                ("email_normalized", "=", sender_email.lower()),
                ("id", "not in", list(own_ids)),
            ], limit=1)
            if found:
                comm = found.commercial_partner_id
                if comm and comm.id not in own_ids:
                    return found
        if msg_partner and msg_partner.id not in own_ids:
            comm = msg_partner.commercial_partner_id
            if not comm or comm.id not in own_ids:
                # Проверяем, что это не случайная привязка с чужим email
                p_email = (msg_partner.email_normalized or msg_partner.email or "").strip().lower()
                if p_email and sender_email and p_email == sender_email.lower():
                    return msg_partner
        return Partner.browse()

    def _get_or_create_sender_room(self, sender_email, sender_name, partner=None):
        """Найти или создать Matrix-комнату для конкретного email-отправителя внутри Space."""
        self.ensure_one()
        Room = self.env["pmk.mail.matrix.room"].sudo()
        room = Room.search([("bridge_id", "=", self.id), ("sender_email", "=", sender_email)], limit=1)
        if room:
            return room

        if not self.space_room_id:
            self.action_setup_space()

        real_partner = self._resolve_client_partner(sender_email, msg_partner=partner)
        title = ""
        if real_partner:
            commercial = real_partner.commercial_partner_id
            if commercial.is_company and commercial.name != real_partner.name:
                title = f"{real_partner.name} ({commercial.name})"
            else:
                title = real_partner.name
        if not title:
            clean_sn = (sender_name or "").strip().strip('"').strip("'")
            title = clean_sn if (clean_sn and "@" not in clean_sn) else sender_email
        room_title = title

        domain = (self.bot_user_id.split(":", 1)[1] if ":" in (self.bot_user_id or "") else "chat.erppark.ru")
        members = self._member_list()
        res = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
            "name": room_title,
            "topic": f"Email: {sender_email} — ответьте здесь, чтобы отправить письмо клиенту.",
            "preset": "private_chat",
            "invite": members,
        })
        rid = res.get("room_id")
        self._apply_room_sender_identity(rid, sender_email, room_title, partner=real_partner)
        target_space = self.subspace_inbox_id or self.space_room_id
        self._attach_room_to_space(rid, domain, parent_space_id=target_space)
        self._auto_join_members(rid, members)
        return Room.create({
            "bridge_id": self.id,
            "sender_email": sender_email,
            "display_name": title,
            "partner_id": real_partner.id if real_partner else False,
            "matrix_room_id": rid,
            "is_quiet": False,
        })

    def _apply_room_sender_identity(self, room_id, sender_email, display_name, partner=None):
        """Задать комнате и боту @mailbot внутри неё имя отправителя + аватарку с бейджиком почты."""
        self.ensure_one()
        if not room_id or not display_name or not self.bot_user_id:
            return
        mxc_avatar = None
        try:
            png_bytes = _build_sender_avatar_png(sender_email, display_name, partner=partner)
            if png_bytes:
                up = self._mx_call(
                    "POST",
                    "/_matrix/media/v3/upload?" + urllib.parse.urlencode({"filename": "avatar.png"}),
                    raw_bytes=png_bytes,
                    content_type="image/png",
                )
                mxc_avatar = up.get("content_uri")
        except Exception as exc:
            _logger.warning("Avatar build/upload failed for %s: %s", sender_email, exc)

        rid_enc = urllib.parse.quote(room_id, safe="")
        bot_enc = urllib.parse.quote(self.bot_user_id, safe="")
        if mxc_avatar:
            try:
                self._mx_call(
                    "PUT",
                    f"/_matrix/client/v3/rooms/{rid_enc}/state/m.room.avatar",
                    {"url": mxc_avatar},
                )
            except Exception as exc:
                _logger.warning("Set room avatar failed for %s: %s", room_id, exc)
        try:
            member_payload = {"membership": "join", "displayname": display_name[:120]}
            if mxc_avatar:
                member_payload["avatar_url"] = mxc_avatar
            self._mx_call(
                "PUT",
                f"/_matrix/client/v3/rooms/{rid_enc}/state/m.room.member/{bot_enc}",
                member_payload,
            )
        except Exception as exc:
            _logger.warning("Set per-room identity failed for %s (%s): %s", room_id, display_name, exc)

    def _get_or_create_folder_room(self, folder_name, folder=None):
        """Найти или создать тихую Matrix-комнату для папки почты внутри Space «Почта ПМК»."""
        self.ensure_one()
        Room = self.env["pmk.mail.matrix.room"].sudo()
        key = f"__folder__:{folder.id}" if folder else f"__folder__:{(folder_name or 'other').strip().lower()}"
        room = Room.search([("bridge_id", "=", self.id), ("sender_email", "=", key)], limit=1)
        if room:
            return room

        if not self.space_room_id:
            self.action_setup_space()

        clean_name = (folder_name or (folder.name if folder else "") or "Папка").strip()
        icon = _folder_icon(clean_name)
        room_title = f"{icon} {clean_name}"
        domain = (self.bot_user_id.split(":", 1)[1] if ":" in (self.bot_user_id or "") else "chat.erppark.ru")
        members = self._member_list()
        res = self._mx_call("POST", "/_matrix/client/v3/createRoom", {
            "name": room_title,
            "topic": f"Папка почты «{clean_name}» (тихие сообщения без звука уведомлений).",
            "preset": "private_chat",
            "invite": members,
        })
        rid = res.get("room_id")
        sub_key = self._subspace_key_for_folder(clean_name)
        sub_map = {
            "work": self.subspace_work_id,
            "archive": self.subspace_archive_id,
            "quiet": self.subspace_quiet_id,
        }
        target_space = sub_map.get(sub_key) or self.space_room_id
        self._attach_room_to_space(rid, domain, parent_space_id=target_space)
        self._auto_join_members(rid, members)
        return Room.create({
            "bridge_id": self.id,
            "sender_email": key,
            "display_name": room_title,
            "folder_id": folder.id if folder else False,
            "matrix_room_id": rid,
            "is_quiet": True,
        })

    def action_sync_folders(self):
        """Создать тихие комнаты для всех папок почтового ящика (кроме «Входящие» — они идут по клиентам)."""
        self.ensure_one()
        if not self.space_room_id:
            self.action_setup_space()
        created = 0
        if "mail.client.folder" in self.env:
            folders = self.env["mail.client.folder"].sudo().search(
                [("account_id", "=", self.account_id.id)], order="id asc"
            )
            for f in folders:
                if _is_inbox_folder(f.name):
                    continue
                before = self.env["pmk.mail.matrix.room"].sudo().search_count([
                    ("bridge_id", "=", self.id),
                    ("sender_email", "=", f"__folder__:{f.id}"),
                ])
                self._get_or_create_folder_room(f.name, folder=f)
                if not before:
                    created += 1
        self.write({
            "status_note": f"Папки почты синхронизированы (+{created} новых комнат без звука)",
            "last_sync_at": fields.Datetime.now(),
        })
        return True

    # ─── Отправка письма в Matrix (Гибридный Вариант А: 1 файл=1 пузырь, 2+=тред) ──

    def _get_outgoing_user_token(self):
        """Токен реального пользователя (@anton) для отправки исходящих писем справа."""
        ch = self.env["pmk.chat.channel"].sudo().search(
            [("matrix_access_token", "!=", False)], order="id asc", limit=1
        )
        return ch.matrix_access_token if ch else None

    @staticmethod
    def _norm_subject(subj):
        s = (subj or "").strip().lower()
        while True:
            s2 = re.sub(r"^(?:(?:re|fwd|fw|ответ|пересл)\s*(?:\[\d+\])?\s*:\s*)+", "", s, flags=re.I)
            if s2 == s:
                break
            s = s2.strip()
        return re.sub(r"\s+", " ", s)

    def _send_email_payload(self, target_room_id, body_plain, body_html, uploaded_atts, silent=False, as_outgoing=False):
        """Отправить письмо в конкретную Matrix-комнату:
          - 0 файлов → 1 пузырь (m.text / m.notice при silent=True);
          - 1 файл и не silent → 1 единый пузырь (файл + текст подписью MSC2530);
          - 2+ файлов (или silent/outgoing с файлами) → 1 пузырь текста + файлы прямо в ленте
            с флагом pmk_silent="1" (без тредов и без лишних push-уведомлений на каждый файл).
          - as_outgoing=True → отправляем от токена пользователя (справа, бесшумно).
        """
        room_enc = urllib.parse.quote(target_room_id, safe="")
        send_tok = self._get_outgoing_user_token() if as_outgoing else None

        def _post(payload):
            payload["pmk_from_erp"] = "1"
            if send_tok:
                try:
                    return self._mx_call(
                        "PUT",
                        f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{uuid.uuid4().hex}",
                        payload,
                        token=send_tok,
                    )
                except Exception as exc:
                    _logger.warning("Outgoing user-token send failed in %s, fallback to bot: %s", target_room_id, exc)
            return self._mx_call(
                "PUT",
                f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{uuid.uuid4().hex}",
                payload,
            )

        if len(uploaded_atts) == 1 and not silent and not as_outgoing:
            fname, mime, size_b, mxc = uploaded_atts[0]
            msgtype = "m.image" if mime.startswith("image/") else "m.file"
            resp = _post({
                "msgtype": msgtype,
                "body": body_plain,
                "filename": fname,
                "url": mxc,
                "info": {"mimetype": mime, "size": size_b},
            })
            return resp.get("event_id")

        root_msgtype = "m.notice" if (silent and not as_outgoing) else "m.text"
        root_payload = {
            "msgtype": root_msgtype,
            "body": body_plain,
        }
        if silent or as_outgoing:
            root_payload["pmk_silent"] = "1"
        resp = _post(root_payload)
        root_event_id = resp.get("event_id")

        for fname, mime, size_b, mxc in uploaded_atts:
            msgtype = "m.image" if mime.startswith("image/") else "m.file"
            payload = {
                "msgtype": msgtype,
                "body": fname,
                "filename": fname,
                "url": mxc,
                "info": {"mimetype": mime, "size": size_b},
                "pmk_silent": "1",
            }
            _post(payload)
        return root_event_id

    def _push_email_to_matrix(self, msg):
        """Отправить одно письмо mail.client.message в комнату отправителя или в тихую комнату папки."""
        self.ensure_one()
        acc_email = (self.account_id.email or "").strip().lower()
        from_name, from_addr = _extract_email(msg.email_from)
        folder = msg.folder_id
        folder_name = (folder.name or "").strip() if folder else ""
        is_outgoing = bool((acc_email and from_addr == acc_email) or _is_sent_folder(folder_name))

        if is_outgoing:
            to_name, to_addr = _extract_email(msg.email_to)
            peer_email = to_addr or from_addr
            peer_name = to_name or peer_email
        else:
            peer_email = from_addr
            peer_name = from_name or peer_email

        if not peer_email:
            return False

        is_self = bool(acc_email and peer_email == acc_email)
        in_inbox = _is_inbox_folder(folder_name)
        in_sent = _is_sent_folder(folder_name)
        is_spam_folder = _is_spam_or_trash_folder(folder_name)
        is_noise = (not is_outgoing) and (is_spam_folder or self._is_noise_message(msg, peer_email))

        # Минималистичная маршрутизация (Антон 14.12.2026):
        #   - Живые входящие и исходящие → 1 клиент = 1 чат в «Почта ПМК»
        #   - Рассылки, банки, спам → 1 тихая комната «🔕 Рассылки и спам»
        #   - Письма самому себе и прочие архивные папки → не засоряем мессенджер
        mirror_client_room = None
        if is_self:
            return False
        if not in_inbox and not in_sent:
            if is_spam_folder:
                return False
            # Прочие папки не плодим 20 комнатами в мессенджере
            return False
        elif is_noise:
            if not self.quiet_room_id:
                self.action_setup_space()
            room = self.env["pmk.mail.matrix.room"].sudo().search(
                [("bridge_id", "=", self.id), ("is_quiet", "=", True)], limit=1
            )
            target_room_id = self.quiet_room_id
            silent_room = True
        elif in_sent:
            # Исходящее клиенту — кладём прямо в его чат тихо (без звука), чтобы видеть всю переписку
            room = self._get_or_create_sender_room(peer_email, peer_name, partner=msg.partner_id)
            target_room_id = room.matrix_room_id
            silent_room = True
        else:
            room = self._get_or_create_sender_room(peer_email, peer_name, partner=msg.partner_id)
            target_room_id = room.matrix_room_id
            silent_room = False

        if not msg.body_html and getattr(msg, "body_state", None) != "fetched" and not self._is_neutralized():
            try:
                msg._fetch_body()
            except Exception as exc:
                _logger.warning("Mail body fetch before Matrix push failed for %s: %s", msg.id, exc)
        clean_text = _clean_email_body(msg.body_html, msg.preview or "")
        subj = (msg.subject or "(без темы)").strip()

        # Фильтруем мусор из подписей (mailrusigimg_*, image00*, дубли) и загружаем только реальные файлы
        uploaded_atts = []
        skipped_names = []
        hidden_junk = 0
        seen_keys = set()
        allow_upload = not (is_noise or is_spam_folder)

        for part in msg.client_attachment_ids[:12]:
            fname = (part.name or "file.bin").strip()
            dedup_key = (fname.lower(), int(part.file_size or 0))
            if dedup_key in seen_keys:
                hidden_junk += 1
                continue
            seen_keys.add(dedup_key)

            if _is_junk_attachment(part):
                hidden_junk += 1
                continue

            if not allow_upload:
                skipped_names.append(fname)
                continue

            raw = None
            att = part.attachment_id
            neutral = self._is_neutralized()
            if not att and not neutral and (part.file_size or 0) <= 15 * 1024 * 1024:
                try:
                    att = part._fetch()
                except Exception as exc:
                    _logger.warning("Mail attachment fetch skipped for %s: %s", fname, exc)
            if att:
                try:
                    if att.datas:
                        raw = base64.b64decode(att.datas)
                except Exception as exc:
                    _logger.warning("Mail attachment read skipped for %s: %s", fname, exc)
            if raw:
                try:
                    mime = part.content_type or mimetypes.guess_type(fname)[0] or "application/octet-stream"
                    up = self._mx_call(
                        "POST",
                        "/_matrix/media/v3/upload?" + urllib.parse.urlencode({"filename": fname}),
                        raw_bytes=raw,
                        content_type=mime,
                    )
                    mxc = up.get("content_uri")
                    if mxc:
                        uploaded_atts.append((fname, mime, len(raw), mxc))
                        continue
                except Exception as exc:
                    _logger.warning("Mail attachment upload to Matrix failed (%s): %s", fname, exc)
            skipped_names.append(fname)

        # Формируем чистую компактную шапку:
        # - В тихой комнате (рассылки/спам) показываем отправителя + тему.
        # - В обычном чате клиента не повторяем тему, если она такая же, как в прошлом письме;
        #   убираем громоздкие полосы ──────── и <hr/>.
        is_quiet_target = bool(room and room.is_quiet)
        same_subject = bool(
            room and not is_quiet_target and room.last_subject
            and self._norm_subject(room.last_subject) == self._norm_subject(subj)
        )
        as_outgoing = bool(is_outgoing and not is_quiet_target)

        if is_quiet_target:
            dir_arrow = f"📤 → {peer_name} <{peer_email}>" if is_outgoing else f"📩 {peer_name} <{peer_email}>"
            prefix_plain = f"{dir_arrow}\n{subj}\n\n"
            prefix_html = f"<strong>{escape(dir_arrow)}</strong><br/><em>{escape(subj)}</em><br/><br/>"
        else:
            header_lines_plain = []
            header_lines_html = []
            if is_outgoing and from_name and from_name.lower() not in (acc_email, "pmkpark@mail.ru", "антон корнеев", "антон карнеев"):
                header_lines_plain.append(from_name)
                header_lines_html.append(f"<em>{escape(from_name)}</em>")
            if not same_subject and subj and subj != "(без темы)":
                header_lines_plain.append(subj)
                header_lines_html.append(f"<strong>{escape(subj)}</strong>")
            prefix_plain = ("\n".join(header_lines_plain) + "\n\n") if header_lines_plain else ""
            prefix_html = ("<br/>".join(header_lines_html) + "<br/><br/>") if header_lines_html else ""

        footer_parts_plain = []
        footer_parts_html = []
        if len(uploaded_atts) >= 2 or (len(uploaded_atts) == 1 and (silent_room or as_outgoing)):
            flist = ", ".join(f"{fn} ({_fmt_size(sz)})" for fn, _m, sz, _u in uploaded_atts)
            footer_parts_plain.append(f"📎 {flist}")
            footer_parts_html.append(f"<em>📎 {escape(flist)}</em>")
        if skipped_names:
            slist = ", ".join(skipped_names[:5])
            footer_parts_plain.append(f"📎 Вложения в ERP ({len(skipped_names)}): {slist}")
            footer_parts_html.append(f"<em>📎 Вложения в ERP ({len(skipped_names)}): {escape(slist)}</em>")

        att_footer_plain = ("\n\n" + "\n".join(footer_parts_plain)) if footer_parts_plain else ""
        att_footer_html = ("<br/><br/>" + "<br/>".join(footer_parts_html)) if footer_parts_html else ""

        body_plain = f"{prefix_plain}{clean_text}{att_footer_plain}".strip() or subj
        clean_html = str(escape(clean_text)).replace("\n", "<br/>")
        body_html = f"{prefix_html}{clean_html}{att_footer_html}" or escape(subj)

        self._send_email_payload(
            target_room_id, body_plain, body_html, uploaded_atts,
            silent=silent_room, as_outgoing=as_outgoing,
        )

        # Если исходящее письмо относится к существующему чату клиента — тихо дублируем в его чат
        if mirror_client_room and mirror_client_room.matrix_room_id != target_room_id:
            m_plain = f"📤 Исходящее · {subj}\n────────────────────\n{clean_text}{att_footer_plain}"
            m_html = f"<strong>📤 Исходящее · {escape(subj)}</strong><hr/>{clean_html}{att_footer_html}"
            self._send_email_payload(mirror_client_room.matrix_room_id, m_plain, m_html, uploaded_atts, silent=True)

        if room and not room.is_quiet:
            room.write({
                "last_message_id": msg.id,
                "last_subject": subj,
                "last_at": msg.date or fields.Datetime.now(),
            })
        return True

    # ─── Приём ответов из Element X → отправка письма через ERP ──────────────

    def _poll_matrix_replies(self):
        """Прочитать новые сообщения сотрудников в комнатах Почты ПМК и отправить ответ клиенту."""
        self.ensure_one()
        if not self.bot_access_token or not self.allow_reply_from_matrix:
            return 0

        filt = json.dumps({"room": {"timeline": {"limit": 20}, "ephemeral": {"types": []}}})
        qs = {"timeout": "0", "filter": filt}
        if self.matrix_since:
            qs["since"] = self.matrix_since
        data = self._mx_call("GET", "/_matrix/client/v3/sync?" + urllib.parse.urlencode(qs), timeout=25)
        next_batch = data.get("next_batch")

        # При первом sync просто запоминаем курсор, чтобы не отправлять старые сообщения
        if not self.matrix_since:
            if next_batch:
                self.matrix_since = next_batch
            return 0

        joined = (data.get("rooms") or {}).get("join") or {}
        Room = self.env["pmk.mail.matrix.room"].sudo()
        rooms_by_id = {
            r.matrix_room_id: r
            for r in Room.search([("bridge_id", "=", self.id), ("is_quiet", "=", False)])
        }

        sent_cnt = 0
        for room_id, rdata in joined.items():
            room = rooms_by_id.get(room_id)
            if not room:
                continue
            events = (rdata.get("timeline") or {}).get("events") or []
            for ev in events:
                if ev.get("type") != "m.room.message":
                    continue
                sender = ev.get("sender") or ""
                if not sender or sender == self.bot_user_id:
                    continue
                content = ev.get("content") or {}
                if content.get("pmk_from_erp"):
                    continue
                msgtype = content.get("msgtype") or "m.text"
                if msgtype not in ("m.text", "m.file", "m.image"):
                    continue
                body_txt = (content.get("body") or "").strip()
                att_ids = []
                if msgtype in ("m.file", "m.image") and content.get("url"):
                    try:
                        raw, mime = self._mx_download(content["url"])
                        fname = content.get("filename") or body_txt or "attachment.bin"
                        att = self.env["ir.attachment"].sudo().create({
                            "name": fname,
                            "type": "binary",
                            "datas": base64.b64encode(raw).decode("ascii"),
                            "mimetype": mime,
                        })
                        att_ids.append(att.id)
                        if body_txt == fname:
                            body_txt = ""
                    except Exception as exc:
                        _logger.warning("Failed to download Matrix reply attachment: %s", exc)

                if not body_txt and not att_ids:
                    continue

                # Команда /спам прямо в чате клиента: отправляем адрес в спам-фильтр без отправки письма
                if body_txt.lower() in ("/спам", "/spam"):
                    patterns = [p.strip() for p in (self.noise_patterns or "").splitlines() if p.strip()]
                    if room.sender_email and room.sender_email.lower() not in [p.lower() for p in patterns]:
                        patterns.append(room.sender_email.lower())
                        self.noise_patterns = "\n".join(patterns)
                    room.is_quiet = True
                    r_enc = urllib.parse.quote(room.matrix_room_id, safe="")
                    self._mx_call("PUT", f"/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{uuid.uuid4().hex}", {
                        "msgtype": "m.notice",
                        "body": f"🚫 {room.sender_email} добавлен в спам — новые письма будут уходить в тихую папку без звука.",
                    })
                    continue

                self._send_email_reply_from_matrix(room, body_txt, att_ids, sender)
                sent_cnt += 1

        if next_batch:
            self.matrix_since = next_batch
        return sent_cnt

    def _send_email_reply_from_matrix(self, room, body_text, att_ids, mx_sender):
        """Создать и отправить ответ на email через штатный mail.client.compose."""
        self.ensure_one()
        parent = room.last_message_id
        raw_subj = (room.last_subject or (parent.subject if parent else "") or "Сообщение от ПМК Парк").strip()
        subj = raw_subj if raw_subj.lower().startswith("re:") else f"Re: {raw_subj}"
        body_html = f"<p>{escape(body_text).replace(chr(10), '<br/>')}</p>" if body_text else "<p>Во вложении файл.</p>"

        compose = self.env["mail.client.compose"].sudo().create({
            "account_id": self.account_id.id,
            "user_id": self.account_id.user_id.id or self.env.user.id,
            "email_to": room.sender_email,
            "subject": subj,
            "body_html": body_html,
            "parent_id": parent.id if parent else False,
            "compose_mode": "reply" if parent else "new",
            "attachment_ids": [(6, 0, att_ids)] if att_ids else False,
        })

        room_enc = urllib.parse.quote(room.matrix_room_id, safe="")
        is_safe_dry = bool(self.dry_run or self._is_neutralized())
        if is_safe_dry:
            notice = (
                f"📝 [Тестовый режим] Ответ для {room.sender_email} сохранён в черновик ERP "
                f"(Тема: {subj}). Реальное письмо наружу не отправлено."
            )
            self._mx_call("PUT", f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{uuid.uuid4().hex}", {
                "msgtype": "m.notice",
                "body": notice,
            })
            return

        try:
            compose.action_send()
            notice = f"✉️ Письмо отправлено на {room.sender_email} (Тема: {subj})"
        except Exception as exc:
            notice = f"⚠️ Не удалось отправить письмо на {room.sender_email}: {exc}"
        self._mx_call("PUT", f"/_matrix/client/v3/rooms/{room_enc}/send/m.room.message/{uuid.uuid4().hex}", {
            "msgtype": "m.notice",
            "body": notice,
        })

    # ─── Синхронизация и тестовые кнопки ─────────────────────────────────────

    def action_sync_now(self):
        self.ensure_one()
        if not self.space_room_id:
            self.action_setup_space()
        pushed = 0
        cutoff = fields.Datetime.subtract(fields.Datetime.now(), days=7)
        msgs = self.env["mail.client.message"].sudo().search(
            [
                ("account_id", "=", self.account_id.id),
                ("id", ">", self.last_mail_id or 0),
                ("date", ">=", cutoff),
            ],
            order="id asc",
            limit=60,
        )
        for m in msgs:
            try:
                self._push_email_to_matrix(m)
                pushed += 1
            except Exception as exc:
                _logger.warning("Push email %s to Matrix failed: %s", m.id, exc)
            self.last_mail_id = m.id

        replied = 0
        try:
            replied = self._poll_matrix_replies()
        except Exception as exc:
            _logger.warning("Poll Matrix mail replies failed: %s", exc)

        self.write({
            "last_sync_at": fields.Datetime.now(),
            "status_note": f"Синхронизация: +{pushed} писем в Element, {replied} ответов ({fields.Datetime.now().strftime('%H:%M:%S')})",
        })
        return True

    def action_push_recent_test(self):
        """Тестовая кнопка: отправить последние 5 писем из базы в Space «Почта ПМК»."""
        self.ensure_one()
        if not self.space_room_id:
            self.action_setup_space()
        msgs = self.env["mail.client.message"].sudo().search(
            [("account_id", "=", self.account_id.id)],
            order="id desc",
            limit=5,
        )
        pushed = 0
        for m in reversed(msgs):
            self._push_email_to_matrix(m)
            pushed += 1
            if m.id > (self.last_mail_id or 0):
                self.last_mail_id = m.id
        # Инициализируем курсор ответов
        self._poll_matrix_replies()
        self.write({
            "last_sync_at": fields.Datetime.now(),
            "status_note": f"Тест: отправлено {pushed} последних писем в Space «Почта ПМК»",
        })
        return True

    @api.model
    def _cron_sync_mail_matrix(self):
        bridges = self.sudo().search([("active", "=", True), ("bot_access_token", "!=", False)])
        for b in bridges:
            try:
                b.action_sync_now()
            except Exception as exc:
                _logger.warning("Mail↔Matrix cron failed for %s: %s", b.name, exc)


class PmkMailMatrixRoom(models.Model):
    _name = "pmk.mail.matrix.room"
    _description = "Комната почтового отправителя в Matrix"
    _order = "last_at desc, id desc"

    bridge_id = fields.Many2one("pmk.mail.matrix.bridge", "Мост", required=True, ondelete="cascade", index=True)
    sender_email = fields.Char("Email отправителя", required=True, index=True)
    display_name = fields.Char("Имя / Компания")
    partner_id = fields.Many2one("res.partner", "Контрагент")
    folder_id = fields.Many2one("mail.client.folder", "Папка почты", index=True, ondelete="set null")
    matrix_room_id = fields.Char("Matrix Room ID", required=True, index=True)
    is_quiet = fields.Boolean("Тихая комната (рассылки/спам)", default=False)
    last_message_id = fields.Many2one("mail.client.message", "Последнее письмо")
    last_subject = fields.Char("Последняя тема")
    last_at = fields.Datetime("Последнее письмо от")

    _sql_constraints = [
        ("uniq_bridge_email", "unique(bridge_id, sender_email)", "Комната для этого email уже существует."),
    ]
