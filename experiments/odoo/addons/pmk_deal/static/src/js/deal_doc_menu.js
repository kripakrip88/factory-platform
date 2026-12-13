/** @odoo-module **/
/**
 * «Создать ▾» и «Печать ▾» в шапке сделки — как в МойСкладе (20.10.2026).
 *
 * Антон: «давай уходить от отдельных кнопок на создание каждого документа.
 * сделаем как в мой склад. выпадашка создать документ и выпадашка печатных
 * форм». Пункты отдаёт сервер (crm.lead.pmk_doc_menu, models/deal_flow.py):
 * модули дописывают свои (почта — «Письмо», счёт — этапом 5), меню их не
 * знает. Список читается при каждом открытии (beforeOpen): после нового
 * расчёта «КП (PDF)» в «Печати» появляется без перезагрузки.
 *
 * Пункт: несохранённую сделку сначала сохраняем, потом вызываем метод пункта
 * и выполняем его действие; после окна (задача, письмо) запись перечитываем.
 * Сервисы — через this.env.services (useService вешал вид, project_odoo_useservice_hang).
 */
import { Component, useEffect, useState } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { registry } from "@web/core/registry";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

export class DealDocMenu extends Component {
    static template = "pmk_deal.DealDocMenu";
    static components = { Dropdown, DropdownItem };
    static props = { ...standardWidgetProps };

    setup() {
        this.state = useState({ create: [], print: [], send: [], loaded: false });
        this._loadedKey = null;
        this._pending = null;
        this.load = this.load.bind(this);
        // Предзагрузка пунктов меню в фоне при открытии/смене документа,
        // чтобы «Создать ▾» и «Печать ▾» выпадали мгновенно без ожидания RPC.
        useEffect(
            () => {
                this._fetch();
            },
            () => [this.props.record?.resModel, this.props.record?.resId]
        );
    }

    get showCreate() {
        return this.props.record?.resModel !== "pmk.dobor.order";
    }

    _cacheKey() {
        const rec = this.props.record;
        return `${rec?.resModel || ""}:${rec?.resId || 0}`;
    }

    _fetch() {
        const rec = this.props.record;
        if (!rec?.resModel) {
            return Promise.resolve();
        }
        const key = this._cacheKey();
        const id = rec.resId;
        const model = rec.resModel;
        const req = this.env.services.orm
            .call(model, "pmk_doc_menu", [id ? [id] : []])
            .then((menu) => {
                if (this._cacheKey() !== key) {
                    return;
                }
                this.state.create = menu.create || [];
                this.state.print = menu.print || [];
                // «Печать и отправка» (25.10.2026): отправка документа клиенту — под чертой.
                this.state.send = menu.send || [];
                this.state.loaded = true;
                this._loadedKey = key;
            })
            .catch(() => {})
            .finally(() => {
                if (this._pending === req) {
                    this._pending = null;
                }
            });
        this._pending = req;
        return req;
    }

    async load() {
        const key = this._cacheKey();
        if (this.state.loaded && this._loadedKey === key) {
            // Уже загружено: открываем меню мгновенно, а список тихо освежаем в фоне.
            if (!this._pending) {
                this._fetch();
            }
            return;
        }
        if (this._pending) {
            await this._pending;
            return;
        }
        await this._fetch();
    }

    async run(item) {
        const record = this.props.record;
        if (record.isNew || (await record.isDirty())) {
            const saved = await record.save();
            if (!saved) {
                return;
            }
        }
        const action = await this.env.services.orm.call(record.resModel, item.method, [[record.resId]]);
        if (action) {
            await this.env.services.action.doAction(action, {
                onClose: () => record.load(),
            });
        } else {
            await record.load();
        }
    }
}

registry.category("view_widgets").add("pmk_deal_doc_menu", { component: DealDocMenu });
