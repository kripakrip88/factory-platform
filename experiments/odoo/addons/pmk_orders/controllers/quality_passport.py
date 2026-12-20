# -*- coding: utf-8 -*-
"""Печатные формы «Паспорт изделия» и «Документ о качестве (ГОСТ 23118-2019)»
в форматах PDF (WeasyPrint), PDF-пакет (+ чертежи + сертификаты, PyPDF2) и DOCX (python-docx)."""
import base64
import html
import io
import logging
import os
import re
from urllib.parse import quote

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)


def _e(val):
    return html.escape(str(val or "").strip(), quote=False)


def _fmt_num(v):
    if not v:
        return "—"
    s = f"{float(v):,.2f}".replace(",", " ").replace(".", ",")
    if s.endswith(",00"):
        s = s[:-3]
    return s


def _fmt_date_dot(dt):
    return dt.strftime("%d.%m.%Y") if dt else "—"


def _org_meta(rec):
    org = rec.org_id
    company = rec.env.company.sudo()
    org_name = (org.name if org else "") or company.name or "ИП Чулков В.В."
    inn = (org.inn if org else "") or getattr(company, "inn", "") or company.vat or ""
    ogrn = (org.ogrn if org else "") or ""
    kpp = (org.kpp if org else "") or ""
    addr = (org.legal_address if org else "") or "680000, Хабаровский край, г. Хабаровск, ул. Калинина 80, кв. 20"
    ogrn_lbl = "ОГРНИП" if ("ИП " in org_name or len(re.sub(r"\D", "", ogrn)) == 15) else "ОГРН"
    stamp_b64 = None
    if rec.include_stamp and getattr(company, "stamp", False):
        stamp_b64 = company.stamp.decode("ascii") if isinstance(company.stamp, bytes) else company.stamp
    return {
        "name": org_name,
        "inn": inn,
        "ogrn": ogrn,
        "ogrn_lbl": ogrn_lbl,
        "kpp": kpp,
        "addr": addr,
        "stamp_b64": stamp_b64,
    }


def _certs_summary(rec):
    rows = []
    for c in rec.certificate_ids:
        parts = []
        if c.cert_number:
            parts.append(f"№ {c.cert_number}")
        if c.cert_date:
            parts.append(f"от {c.cert_date}")
        if c.manufacturer:
            parts.append(c.manufacturer)
        if c.steel_grade:
            parts.append(f"марка {c.steel_grade}")
        if c.gost:
            parts.append(c.gost)
        if c.heat_numbers:
            parts.append(f"плавка: {c.heat_numbers}")
        rows.append(", ".join(parts) or c.name)
    return rows


def _render_html(rec, form_override=None):
    om = _org_meta(rec)
    partner = (rec.partner_id.commercial_partner_id.name or rec.partner_id.name) if rec.partner_id else "—"
    cert_rows = _certs_summary(rec)
    doc_form = form_override if form_override in ("quality_doc", "passport") else rec.doc_form

    req_parts = []
    if om["inn"]:
        req_parts.append(f"ИНН {_e(om['inn'])}")
    if om["kpp"]:
        req_parts.append(f"КПП {_e(om['kpp'])}")
    if om["ogrn"]:
        req_parts.append(f"{om['ogrn_lbl']} {_e(om['ogrn'])}")
    req_line = ", ".join(req_parts)

    stamp_html = ""
    if om["stamp_b64"]:
        stamp_html = (
            f'<img src="data:image/png;base64,{om["stamp_b64"]}" '
            f'style="position:absolute;right:40px;bottom:-18px;width:118px;opacity:0.86;pointer-events:none;"/>'
        )

    lines_table = ""
    print_lines = rec.line_ids.filtered(lambda l: l.line_kind == "product") or rec.line_ids
    if print_lines:
        trs = []
        sum_w = 0.0
        for idx, ln in enumerate(print_lines, 1):
            sum_w += float(ln.weight_total_kg or 0.0)
            st_gost = " / ".join(x for x in (ln.steel_grade, ln.gost) if x) or "—"
            trs.append(
                f"<tr>"
                f"<td class='c'>{idx}</td>"
                f"<td>{_e(ln.name)}</td>"
                f"<td class='r'>{_fmt_num(ln.qty)} {_e(ln.uom_name or 'шт')}</td>"
                f"<td class='r'>{_fmt_num(ln.weight_one_kg)}</td>"
                f"<td class='r'>{_fmt_num(ln.weight_total_kg)}</td>"
                f"<td>{_e(st_gost)}</td>"
                f"</tr>"
            )
        tot_w_disp = sum_w or float(rec.weight_total_kg or 0.0)
        tfoot = (
            f"<tfoot><tr>"
            f"<td colspan='4' class='r'><b>Итого масса партии, кг:</b></td>"
            f"<td class='r'><b>{_fmt_num(tot_w_disp)}</b></td>"
            f"<td></td>"
            f"</tr></tfoot>"
        )
        lines_table = (
            "<table class='spec-tbl'>"
            "<thead><tr>"
            "<th style='width:28px' class='c'>№</th>"
            "<th>Наименование / отправочная марка</th>"
            "<th style='width:76px' class='r'>Кол-во</th>"
            "<th style='width:78px' class='r'>Масса 1 шт, кг</th>"
            "<th style='width:84px' class='r'>Масса всего, кг</th>"
            "<th style='width:110px'>Марка стали / ГОСТ</th>"
            "</tr></thead>"
            f"<tbody>{''.join(trs)}</tbody>"
            f"{tfoot}"
            "</table>"
        )

    certs_block = "—"
    if cert_rows:
        certs_block = "<ul class='cert-ul'>" + "".join(f"<li>{_e(r)}</li>" for r in cert_rows) + "</ul>"

    if doc_form == "passport":
        # Форма 1: «ПАСПОРТ № ...» по ГОСТ Р 2.601-2019 / ГОСТ Р 2.610-2019
        body = f"""
        <div class="org-head">
          <div class="org-name">{_e(om['name'])}</div>
          <div class="org-sub">{req_line}</div>
          <div class="org-sub">{_e(om['addr'])}</div>
        </div>
        <hr class="top-rule"/>
        <div class="doc-title">ПАСПОРТ № {_e(rec.name)}</div>
        <div class="doc-subtitle">{_e(rec.product_title or 'на металлические конструкции и изделия')}<br/><span style="font-size:9pt;color:#444;">оформлен по ГОСТ Р 2.601-2019 / ГОСТ Р 2.610-2019</span></div>

        <ol class="ps-list">
          <li><span class="lbl">Заказчик:</span> <span class="val">{_e(partner)}</span></li>
          <li><span class="lbl">Наименование объекта:</span> <span class="val">{_e(rec.object_name or '—')}</span></li>
          <li><span class="lbl">Наименование изделия:</span> <span class="val">{_e(rec.product_title or '—')}</span></li>
          <li><span class="lbl">Болты, шайбы, гайки:</span> <span class="val">{_e(rec.fasteners_text or '—')}</span></li>
          <li><span class="lbl">Дата изготовления:</span> <span class="val">{_fmt_date_dot(rec.date_start)}{(' — ' + _fmt_date_dot(rec.date_end)) if rec.date_end else ''}</span></li>
          <li><span class="lbl">Наименование и адрес завода-изготовителя:</span> <span class="val">{_e(om['name'])}, {_e(rec.factory_address)}</span></li>
          <li><span class="lbl">Порядковый номер партии:</span> <span class="val">{_e(rec.batch_number or rec.name)}</span></li>
          <li><span class="lbl">Конструкции изготовлены из:</span> <span class="val">{_e(rec.steel_grades_text or '—')}</span></li>
          <li><span class="lbl">Нормативные документы:</span> <span class="val">{_e(rec.normative_docs or '—')}</span></li>
          <li><span class="lbl">Общая масса партии:</span> <span class="val">{_fmt_num(rec.weight_total_kg)} кг</span></li>
          <li><span class="lbl">Антикоррозийная защита / покрытие:</span> <span class="val">{_e(rec.coating_info or '—')}</span></li>
          <li><span class="lbl">Сертификаты качества на металл:</span> {certs_block}</li>
        </ol>
        {lines_table}
        <div class="conclusion"><b>Заключение ОТК:</b> {_e(rec.otk_conclusion)}</div>
        """
    else:
        # Форма 2: «Документ о качестве стальных строительных конструкций» (ГОСТ 23118-2019, Приложение В)
        order_ref = f"Счёт / заказ № {_e(rec.sale_order_id.name)}" if rec.sale_order_id else "—"
        coating_full = _e(rec.coating_info or "—")
        if rec.coating_thickness_um and rec.coating_thickness_um.strip() not in ("", "—"):
            coating_full += f" (толщина покрытия: {_e(rec.coating_thickness_um)})"
        body = f"""
        <div class="org-head">
          <div class="org-name">{_e(om['name'])}</div>
          <div class="org-sub italic">{_e(om['addr'])}</div>
          <div class="org-sub italic">{req_line}</div>
        </div>
        <hr class="top-rule"/>
        <div class="doc-title">ДОКУМЕНТ О КАЧЕСТВЕ № {_e(rec.name)}<br/>стальных строительных конструкций</div>
        <div class="doc-subtitle">по Приложению В ГОСТ 23118-2019</div>
        <div class="doc-customer"><b>Заказчик:</b> {_e(partner)}</div>

        <ol class="ps-list">
          <li><span class="lbl">Наименование объекта:</span> <span class="val">{_e(rec.object_name or '—')}</span> &nbsp;|&nbsp; <span class="lbl">Заказ:</span> <span class="val">{order_ref}</span></li>
          <li><span class="lbl">Шифр чертежей КМ / КМД:</span> <span class="val">{_e(rec.km_kmd_cipher or '—')}</span> &nbsp;|&nbsp; <span class="lbl">Организация КМД:</span> <span class="val">{_e(rec.kmd_info or '—')}</span></li>
          <li><span class="lbl">Ведомость отправочных марок и конструкций:</span>{lines_table}</li>
          <li><span class="lbl">Группа конструкций (ГОСТ 23118):</span> <span class="val">{_e(rec.construction_group or '—')}</span> &nbsp;|&nbsp; <span class="lbl">Марка качества:</span> <span class="val">{_e(rec.quality_grade or '—')}</span></li>
          <li><span class="lbl">Дата начала изготовления:</span> <span class="val">{_fmt_date_dot(rec.date_start or rec.issue_date)}</span> &nbsp;|&nbsp; <span class="lbl">Дата окончания изготовления:</span> <span class="val">{_fmt_date_dot(rec.date_end or rec.issue_date)}</span> &nbsp;|&nbsp; <span class="lbl">Дата отгрузки:</span> <span class="val">{_fmt_date_dot(rec.issue_date)}</span></li>
          <li><span class="lbl">Стальные конструкции изготовлены в соответствии с:</span> <span class="val">{_e(rec.normative_docs or 'ГОСТ 23118-2019; СП 70.13330.2012')}</span></li>
          <li><span class="lbl">Конструкции изготовлены из марок сталей:</span> <span class="val">{_e(rec.steel_grades_text or '—')}</span></li>
          <li><span class="lbl">Сведения о сертификатах качества на металл и номерах плавок:</span> {certs_block}</li>
          <li><span class="lbl">Сварочные материалы:</span> <span class="val">{_e(rec.welding_info or '—')}</span></li>
          <li><span class="lbl">Вид и объём контроля сварных соединений:</span> <span class="val">{_e(rec.weld_control_info or '—')}</span></li>
          <li><span class="lbl">Антикоррозийная защита (ЛКП):</span> <span class="val">{coating_full}</span></li>
          <li><span class="lbl">Болты, шайбы, гайки (метизы):</span> <span class="val">{_e(rec.fasteners_text or '—')}</span></li>
        </ol>
        <div class="conclusion"><b>Заключение ОТК:</b> {_e(rec.otk_conclusion)}</div>
        """

    signer_pos = rec.signer_position or "Индивидуальный предприниматель"
    signer_nm = rec.signer_name or om["name"]

    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8"/>
<style>
  @page {{
    size: A4 portrait;
    margin: 16mm 15mm 16mm 20mm;
  }}
  body {{
    font-family: "DejaVu Serif", "Times New Roman", serif;
    font-size: 10.5pt;
    line-height: 1.38;
    color: #111;
  }}
  .org-head {{
    text-align: center;
    margin-bottom: 6px;
  }}
  .org-name {{
    font-size: 12.5pt;
    font-weight: 700;
  }}
  .org-sub {{
    font-size: 9.5pt;
    color: #222;
  }}
  .org-sub.italic {{
    font-style: italic;
  }}
  .top-rule {{
    border: 0;
    border-top: 1.5px solid #111;
    margin: 8px 0 12px;
  }}
  .doc-title {{
    text-align: center;
    font-size: 13pt;
    font-weight: 700;
    margin-bottom: 4px;
  }}
  .doc-subtitle {{
    text-align: center;
    font-size: 10.5pt;
    margin-bottom: 12px;
  }}
  .doc-customer {{
    text-align: center;
    font-size: 11pt;
    margin-bottom: 12px;
  }}
  ol.ps-list {{
    margin: 0 0 10px 18px;
    padding: 0;
  }}
  ol.ps-list > li {{
    margin-bottom: 5px;
    text-align: justify;
  }}
  .lbl {{
    font-weight: 400;
  }}
  .val {{
    font-weight: 600;
  }}
  .spec-tbl {{
    width: 100%;
    border-collapse: collapse;
    margin: 8px 0 10px;
    font-size: 9.5pt;
  }}
  .spec-tbl th, .spec-tbl td {{
    border: 1px solid #333;
    padding: 4px 6px;
    vertical-align: top;
  }}
  .spec-tbl th {{
    background: #f2f4f7;
    font-weight: 700;
    text-align: left;
  }}
  .spec-tbl .r {{ text-align: right; white-space: nowrap; }}
  .spec-tbl .c {{ text-align: center; }}
  .cert-ul {{
    margin: 4px 0 4px 16px;
    padding: 0;
    font-size: 9.5pt;
  }}
  .cert-ul li {{
    margin-bottom: 2px;
  }}
  .conclusion {{
    margin-top: 12px;
    padding: 8px 10px;
    border: 1px solid #888;
    font-size: 10pt;
  }}
  .sign-box {{
    position: relative;
    margin-top: 26px;
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    page-break-inside: avoid;
  }}
  .sign-col {{
    width: 48%;
  }}
  .sign-line {{
    border-bottom: 1px solid #111;
    display: inline-block;
    width: 130px;
    margin: 0 8px;
  }}
  .mp {{
    margin-top: 10px;
    font-size: 9.5pt;
    color: #444;
  }}
</style>
</head>
<body>
{body}
<div class="sign-box">
  <div class="sign-col">
    <div>{_e(signer_pos)}</div>
    <div class="mp">М.П. &nbsp;&nbsp;&nbsp; Дата: {_fmt_date_dot(rec.issue_date)}</div>
  </div>
  <div class="sign-col" style="text-align:right;">
    <span class="sign-line"></span> / {_e(signer_nm)} /
  </div>
  {stamp_html}
</div>
</body>
</html>"""


def _image_bytes_to_pdf_bytes(img_bytes):
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes))
    if im.mode in ("RGBA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        if im.mode == "RGBA":
            bg.paste(im, mask=im.split()[3])
        else:
            bg.paste(im.convert("RGB"))
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="PDF", resolution=150.0)
    return buf.getvalue()


def _build_pdf_bytes(rec, bundle=False, form_override=None):
    import weasyprint
    html_str = _render_html(rec, form_override=form_override)
    base_pdf = weasyprint.HTML(string=html_str).write_pdf()
    if not bundle:
        return base_pdf

    from PyPDF2 import PdfReader, PdfWriter
    writer = PdfWriter()
    for p in PdfReader(io.BytesIO(base_pdf)).pages:
        writer.add_page(p)

    # 1. Приложенные чертежи / файлы (ir.attachment)
    for att in rec.attachment_ids:
        if not att.datas:
            continue
        try:
            raw = base64.b64decode(att.datas)
            fname = (att.name or "").lower()
            mime = (att.mimetype or "").lower()
            if fname.endswith(".pdf") or "pdf" in mime:
                for p in PdfReader(io.BytesIO(raw)).pages:
                    writer.add_page(p)
            elif any(fname.endswith(e) for e in (".jpg", ".jpeg", ".png", ".webp", ".bmp")) or mime.startswith("image/"):
                pdf_b = _image_bytes_to_pdf_bytes(raw)
                for p in PdfReader(io.BytesIO(pdf_b)).pages:
                    writer.add_page(p)
        except Exception:
            _logger.exception("Passport bundle: failed to append attachment %s", att.name)

    # 2. Оригинальные сканы привязанных сертификатов качества
    for cert in rec.certificate_ids:
        fpath = cert._get_raw_file_path()
        if not fpath or not os.path.isfile(fpath):
            continue
        try:
            ext = os.path.splitext(fpath)[1].lower()
            if ext == ".pdf":
                with open(fpath, "rb") as fh:
                    pdf_raw = fh.read()
                for p in PdfReader(io.BytesIO(pdf_raw)).pages:
                    writer.add_page(p)
            elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                with open(fpath, "rb") as fh:
                    pdf_b = _image_bytes_to_pdf_bytes(fh.read())
                for p in PdfReader(io.BytesIO(pdf_b)).pages:
                    writer.add_page(p)
        except Exception:
            _logger.exception("Passport bundle: failed to append cert %s", cert.id)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _build_docx_bytes(rec, form_override=None):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, Cm

    om = _org_meta(rec)
    partner = rec.partner_id.name if rec.partner_id else "—"
    cert_rows = _certs_summary(rec)
    doc_form = form_override if form_override in ("quality_doc", "passport") else rec.doc_form

    doc = Document()
    for sec in doc.sections:
        sec.top_margin = Cm(1.5)
        sec.bottom_margin = Cm(1.5)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(1.5)

    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(11)

    p_org = doc.add_paragraph()
    p_org.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_org.add_run(om["name"] + "\n")
    r.bold = True
    r.font.size = Pt(13)
    req_parts = [x for x in (
        f"ИНН {om['inn']}" if om["inn"] else "",
        f"КПП {om['kpp']}" if om["kpp"] else "",
        f"{om['ogrn_lbl']} {om['ogrn']}" if om["ogrn"] else "",
    ) if x]
    p_org.add_run(", ".join(req_parts) + "\n" + om["addr"])

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if doc_form == "passport":
        rt = p_title.add_run(f"ПАСПОРТ № {rec.name}\n")
        rt.bold = True
        rt.font.size = Pt(13)
        p_title.add_run((rec.product_title or "на металлические конструкции") + "\n(ГОСТ Р 2.601-2019 / ГОСТ Р 2.610-2019)")
    else:
        rt = p_title.add_run(f"Документ о качестве № {rec.name}\nстальных строительных конструкций\n")
        rt.bold = True
        rt.font.size = Pt(13)
        rc = p_title.add_run(f"Заказчик: {partner}")
        rc.bold = True

    items = [
        ("Заказчик", partner),
        ("Наименование объекта", rec.object_name or "—"),
        ("Наименование конструкций / изделий", rec.product_title or "—"),
        ("Марка качества", rec.quality_grade or "—"),
        ("Масса 1 изделия / Общая масса партии", f"{_fmt_num(rec.weight_one_kg)} кг / {_fmt_num(rec.weight_total_kg)} кг"),
        ("Дата начала изготовления", _fmt_date_dot(rec.date_start or rec.issue_date)),
        ("Дата окончания изготовления", _fmt_date_dot(rec.date_end or rec.issue_date)),
        ("Дата выдачи / отгрузки", _fmt_date_dot(rec.issue_date)),
        ("Завод-изготовитель и адрес", f"{om['name']}, {rec.factory_address or ''}"),
        ("Порядковый номер партии", rec.batch_number or rec.name),
        ("Шифр чертежей КМ / КМД и организация КМД", f"{rec.km_kmd_cipher or '—'} / {rec.kmd_info or '—'}"),
        ("Группа конструкций (ГОСТ 23118)", rec.construction_group or "—"),
        ("Нормативные документы", rec.normative_docs or "ГОСТ 23118-2019; СП 70.13330.2012"),
        ("Марки стали и ГОСТы проката", rec.steel_grades_text or "—"),
        ("Болты, шайбы, гайки", rec.fasteners_text or "—"),
        ("Сварочные материалы", rec.welding_info or "—"),
        ("Вид и объём контроля сварных швов", rec.weld_control_info or "—"),
        ("Антикоррозийная защита и толщина ЛКП", f"{rec.coating_info or '—'} ({rec.coating_thickness_um or '—'})"),
        ("Сертификаты качества на металл", "; ".join(cert_rows) if cert_rows else "—"),
    ]
    for idx, (lbl, val) in enumerate(items, 1):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(3)
        p.add_run(f"{idx}. {lbl}: ")
        rv = p.add_run(str(val))
        rv.bold = True

    docx_lines = rec.line_ids.filtered(lambda l: l.line_kind == "product") or rec.line_ids
    if docx_lines:
        tbl = doc.add_table(rows=1, cols=5)
        tbl.style = "Table Grid"
        hdrs = ("№", "Наименование", "Кол-во", "Масса 1 шт, кг", "Масса всего, кг")
        for i, h in enumerate(hdrs):
            tbl.rows[0].cells[i].text = h
        for idx, ln in enumerate(docx_lines, 1):
            row = tbl.add_row().cells
            row[0].text = str(idx)
            row[1].text = ln.name or ""
            row[2].text = f"{_fmt_num(ln.qty)} {ln.uom_name or 'шт'}"
            row[3].text = _fmt_num(ln.weight_one_kg)
            row[4].text = _fmt_num(ln.weight_total_kg)

    p_c = doc.add_paragraph()
    p_c.paragraph_format.space_before = Pt(8)
    rc_lbl = p_c.add_run("Заключение ОТК: ")
    rc_lbl.bold = True
    p_c.add_run(rec.otk_conclusion or "")

    p_s = doc.add_paragraph()
    p_s.paragraph_format.space_before = Pt(14)
    signer_pos = rec.signer_position or "Индивидуальный предприниматель"
    signer_nm = rec.signer_name or om["name"]
    p_s.add_run(f"{signer_pos}  ____________________  / {signer_nm} /\nМ.П.   Дата: {_fmt_date_dot(rec.issue_date)}")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class PmkQualityPassportController(http.Controller):

    @http.route("/pmk_orders/passport/<int:passport_id>/pdf", type="http", auth="user", methods=["GET"])
    def download_passport_pdf(self, passport_id, bundle=None, form=None, **kwargs):
        rec = request.env["pmk.quality.passport"].sudo().browse(passport_id).exists()
        if not rec:
            return request.not_found()
        is_bundle = str(bundle or "").lower() in ("1", "true", "yes")
        form_ov = form if form in ("quality_doc", "passport") else None
        pdf_bytes = _build_pdf_bytes(rec, bundle=is_bundle, form_override=form_ov)
        safe_num = re.sub(r'[\\/:*?"<>|]+', "_", rec.name or str(rec.id))
        prefix = "Паспорт" if (form_ov or rec.doc_form) == "passport" else "ДОК"
        suffix = "_с_сертификатами" if is_bundle else ""
        fname = f"{prefix}_{safe_num}{suffix}.pdf"
        headers = [
            ("Content-Type", "application/pdf"),
            ("Content-Length", str(len(pdf_bytes))),
            ("Content-Disposition", f"inline; filename*=UTF-8''{quote(fname)}"),
        ]
        return request.make_response(pdf_bytes, headers=headers)

    @http.route("/pmk_orders/passport/<int:passport_id>/docx", type="http", auth="user", methods=["GET"])
    def download_passport_docx(self, passport_id, form=None, **kwargs):
        rec = request.env["pmk.quality.passport"].sudo().browse(passport_id).exists()
        if not rec:
            return request.not_found()
        form_ov = form if form in ("quality_doc", "passport") else None
        docx_bytes = _build_docx_bytes(rec, form_override=form_ov)
        safe_num = re.sub(r'[\\/:*?"<>|]+', "_", rec.name or str(rec.id))
        prefix = "Паспорт" if (form_ov or rec.doc_form) == "passport" else "ДОК"
        fname = f"{prefix}_{safe_num}.docx"
        headers = [
            ("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("Content-Length", str(len(docx_bytes))),
            ("Content-Disposition", f"attachment; filename*=UTF-8''{quote(fname)}"),
        ]
        return request.make_response(docx_bytes, headers=headers)
