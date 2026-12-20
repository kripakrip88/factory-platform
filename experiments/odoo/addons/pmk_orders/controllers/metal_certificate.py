# -*- coding: utf-8 -*-
import mimetypes
import os
from urllib.parse import quote
from odoo import http
from odoo.http import request


class PmkMetalCertificateController(http.Controller):
    @http.route("/pmk/certificate/<int:cert_id>/file", type="http", auth="user", methods=["GET"])
    def serve_certificate_file(self, cert_id, download=None, **kwargs):
        cert = request.env["pmk.metal.certificate"].sudo().browse(cert_id)
        if not cert.exists():
            return request.not_found()
        fpath = cert._get_raw_file_path()
        if not fpath or not os.path.isfile(fpath):
            return request.not_found()
        mime, _ = mimetypes.guess_type(fpath)
        if not mime:
            ext = os.path.splitext(fpath)[1].lower()
            mime = {
                ".pdf": "application/pdf",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".webp": "image/webp",
                ".gif": "image/gif",
            }.get(ext, "application/octet-stream")
        fname = cert.filename or os.path.basename(fpath)
        disp = "attachment" if str(download or "").lower() in ("1", "true", "yes") else "inline"
        with open(fpath, "rb") as fh:
            data = fh.read()
        headers = [
            ("Content-Type", mime),
            ("Content-Length", str(len(data))),
            ("Content-Disposition", f"{disp}; filename*=UTF-8''{quote(fname)}"),
            ("X-Content-Type-Options", "nosniff"),
            ("Cache-Control", "private, max-age=3600"),
        ]
        return request.make_response(data, headers=headers)
