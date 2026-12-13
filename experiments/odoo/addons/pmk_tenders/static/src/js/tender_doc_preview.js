/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";

export class PmkTenderDocPreviewDialog extends Component {
    static template = "pmk_tenders.DocPreviewDialog";
    static components = { Dialog };
    static props = {
        fileName: { type: String },
        embedUrl: { type: String },
        fullUrl: { type: String },
        downloadUrl: { type: String },
        close: { type: Function },
    };

    setup() {
        this.state = useState({ loading: true });
    }

    onIframeLoad() {
        this.state.loading = false;
    }

    onOpenNewTab() {
        window.open(this.props.fullUrl, "_blank", "noopener");
    }

    onDownload() {
        window.open(this.props.downloadUrl, "_blank", "noopener");
    }
}

registry.category("actions").add("pmk_tender_doc_preview", (env, action) => {
    const params = action.params || {};
    env.services.dialog.add(PmkTenderDocPreviewDialog, {
        fileName: params.file_name || "Предпросмотр документа",
        embedUrl: params.embed_url || "",
        fullUrl: params.full_url || "",
        downloadUrl: params.download_url || "",
    });
});
