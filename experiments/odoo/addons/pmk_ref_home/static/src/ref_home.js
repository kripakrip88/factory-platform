/** @odoo-module **/
/**
 * Главная справочников (09.12.2026) — клиентское действие pmk_ref_home.
 *
 * Данные — pmk.ref.home.get_dashboard, щелчок — open_block(key).
 * Сервисы — env.services (грабля шага 31: useService вешает вид).
 */
import { Component, onWillStart, status, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useHomeMotion } from "@pmk_sales_home/home_motion";

let _refHomeCache = null;

export class PmkRefHome extends Component {
    static template = "pmk_ref_home.Home";
    static props = ["*"];

    setup() {
        this.orm = this.env.services.orm;
        this.action = this.env.services.action;
        this.notification = this.env.services.notification;
        this.state = useState({ data: _refHomeCache, loading: !_refHomeCache, query: "" });
        this.motion = useHomeMotion();
        onWillStart(() => {
            if (_refHomeCache) {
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
        const data = await this.orm.call("pmk.ref.home", "get_dashboard", []);
        _refHomeCache = data;
        if (status(this) !== "destroyed") {
            this.motion.after(before);
            this.state.data = data;
            this.state.loading = false;
        }
    }

    get d() {
        return this.state.data || { kpis: [], groups: [], alerts: [] };
    }

    get filteredGroups() {
        const q = (this.state.query || "").trim().toLowerCase();
        const groups = this.d.groups || [];
        if (!q) {
            return groups;
        }
        return groups
            .map((g) => ({
                ...g,
                items: g.items.filter((it) => {
                    const hay = `${it.name} ${it.desc} ${it.keywords || ""}`.toLowerCase();
                    return hay.includes(q);
                }),
            }))
            .filter((g) => g.items.length > 0);
    }

    onQueryInput(ev) {
        this.state.query = ev.target.value || "";
    }

    async open(key) {
        const action = await this.orm.call("pmk.ref.home", "open_block", [key]);
        if (!action) {
            this.notification.add("Раздел вам недоступен.", { type: "warning" });
            return;
        }
        await this.action.doAction(action);
    }
}

registry.category("actions").add("pmk_ref_home", PmkRefHome);
