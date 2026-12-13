/** @odoo-module **/
import { useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { listView } from "@web/views/list/list_view";
import { ListController } from "@web/views/list/list_controller";

const LAW_FILTERS = ["filter_44", "filter_223", "filter_615"];
const PRICE_FILTERS = ["filter_1m", "filter_3m", "filter_10m"];

export class PmkTenderListController extends ListController {
    static template = "pmk_tenders.ListView";

    setup() {
        super.setup();
        this.qbarState = useState({ rev: 0 });
        const sm = this.env.searchModel;
        if (sm) {
            sm.addEventListener("update", () => {
                this.qbarState.rev++;
            });
        }
    }

    _findFilter(name) {
        const sm = this.env.searchModel;
        if (!sm) {
            return null;
        }
        const items = sm.getSearchItems((it) => it.type === "filter" && it.name === name);
        return items.length ? items[0] : null;
    }

    isFilterActive(name) {
        // Читаем rev, чтобы Owl перерисовывал активные кнопки при смене фильтров.
        void this.qbarState.rev;
        const item = this._findFilter(name);
        return Boolean(item && item.isActive);
    }

    isAnyActive(names) {
        void this.qbarState.rev;
        return names.some((n) => {
            const it = this._findFilter(n);
            return Boolean(it && it.isActive);
        });
    }

    toggleSingle(name) {
        const sm = this.env.searchModel;
        const item = this._findFilter(name);
        if (sm && item) {
            sm.toggleSearchItem(item.id);
        }
    }

    selectExclusive(group, targetName) {
        const sm = this.env.searchModel;
        if (!sm) {
            return;
        }
        for (const name of group) {
            const it = this._findFilter(name);
            if (!it) {
                continue;
            }
            if (targetName === null) {
                if (it.isActive) {
                    sm.toggleSearchItem(it.id);
                }
            } else if (name === targetName) {
                if (!it.isActive) {
                    sm.toggleSearchItem(it.id);
                }
            } else if (it.isActive) {
                sm.toggleSearchItem(it.id);
            }
        }
    }

    selectLaw(name) {
        this.selectExclusive(LAW_FILTERS, name);
    }

    selectPrice(name) {
        this.selectExclusive(PRICE_FILTERS, name);
    }

    get anyLawActive() {
        return this.isAnyActive(LAW_FILTERS);
    }

    get anyPriceActive() {
        return this.isAnyActive(PRICE_FILTERS);
    }
}

registry.category("views").add("pmk_tender_list", {
    ...listView,
    Controller: PmkTenderListController,
});
