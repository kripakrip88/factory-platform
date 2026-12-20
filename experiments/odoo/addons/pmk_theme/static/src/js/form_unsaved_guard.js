/** @odoo-module **/
import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";

patch(FormController.prototype, {
    beforeUnload(ev) {
        if (this.model?.root?.dirty) {
            ev.preventDefault();
            ev.returnValue = "";
            return "";
        }
        return super.beforeUnload ? super.beforeUnload(ev) : undefined;
    },

    async beforeLeave() {
        const root = this.model?.root;
        if (!root || !root.dirty) {
            return super.beforeLeave ? await super.beforeLeave() : true;
        }
        return await new Promise((resolve) => {
            this.env.services.dialog.add(ConfirmationDialog, {
                title: "Несохранённые изменения",
                body: "В документе есть несохранённые изменения. Сохранить перед уходом со страницы?",
                confirmLabel: "Сохранить",
                cancelLabel: "Не сохранять",
                confirm: async () => {
                    try {
                        const ok = await root.save({ reload: false });
                        resolve(ok !== false);
                    } catch {
                        resolve(false);
                    }
                },
                cancel: async () => {
                    try {
                        await root.discard();
                    } catch {}
                    resolve(true);
                },
                dismiss: () => resolve(false),
            });
        });
    },
});
