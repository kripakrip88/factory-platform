/** @odoo-module **/
/**
 * Главная производства (16.10.2026) — клиентское действие pmk_prod_home.
 *
 * Прототип принят Антоном 16.10. Данные — pmk.prod.home.get_dashboard, щелчок —
 * open_block(key, id). Оформление — общее с главной продаж (pmk_sales_home, классы
 * o_pmk_home__*). Сервисы — env.services (грабля шага 31).
 */
import { Component, onWillStart, status, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useHomeMotion } from "@pmk_sales_home/home_motion";

let _prodHomeCache = null;

export class PmkProdHome extends Component {
    static template = "pmk_prod_home.Home";
    static props = ["*"];

    setup() {
        this.orm = this.env.services.orm;
        this.action = this.env.services.action;
        this.notification = this.env.services.notification;
        this.state = useState({ data: _prodHomeCache, loading: !_prodHomeCache });
        this.motion = useHomeMotion();
        onWillStart(() => {
            if (_prodHomeCache) {
                this.load({ silent: true });
                return;
            }
            return this.load();
        });
    }

    async load({ silent = false } = {}) {
        if (!silent) {
            this.state.loading = true;
        }
        const before = this.motion.before();
        const data = await this.orm.call("pmk.prod.home", "get_dashboard", []);
        _prodHomeCache = data;
        if (status(this) !== "destroyed") {
            this.motion.after(before);
            this.state.data = data;
            this.state.loading = false;
        }
    }

    get d() {
        return this.state.data || {};
    }

    async open(key, resId = false) {
        const action = await this.orm.call("pmk.prod.home", "open_block", [key, resId]);
        if (!action) {
            this.notification.add("Раздел вам недоступен.", { type: "warning" });
            return;
        }
        await this.action.doAction(action);
    }

    openTodo(item) {
        const key = { order: "order", metal: "metal_po", spec: "spec", laser: "laser_task" }[item.kind];
        return this.open(key, item.id);
    }

    pctWidth(row) {
        return Math.max(0, Math.min(100, row.pct || 0));
    }
}

registry.category("actions").add("pmk_prod_home", PmkProdHome);
