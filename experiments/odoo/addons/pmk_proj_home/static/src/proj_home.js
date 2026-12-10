/** @odoo-module **/
import { Component, onWillStart, status, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

let _projHomeCache = null;

const EMPTY = {
    hello: "",
    date: "",
    kpis: [],
    projects: [],
    tasks: [],
    total_my_tasks: 0,
};

export class PmkProjHome extends Component {
    static template = "pmk_proj_home.Home";
    static props = { "*": true };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({ data: _projHomeCache, loading: !_projHomeCache });
        onWillStart(() => {
            if (_projHomeCache) {
                this.load({ silent: true });
                return;
            }
            return this.load();
        });
    }

    get d() {
        return this.state.data || EMPTY;
    }

    async load({ silent = false } = {}) {
        if (!silent) {
            this.state.loading = true;
        }
        try {
            const data = await this.orm.call("pmk.proj.home", "get_data", []);
            _projHomeCache = data;
            if (status(this) !== "destroyed") {
                this.state.data = data;
            }
        } finally {
            if (status(this) !== "destroyed") {
                this.state.loading = false;
            }
        }
    }

    async open(key) {
        if (key === "orders") {
            return this.action.doAction("pmk_orders.action_orders");
        }
        if (key === "dev") {
            return this.action.doAction("pmk_theme.action_dev_tasks");
        }
        if (key === "todo") {
            return this.action.doAction("project_todo.project_task_action_todo");
        }
        if (key === "all_projects") {
            return this.action.doAction("project.open_view_project_all");
        }
        if (key === "new_project") {
            return this.action.doAction({
                type: "ir.actions.act_window",
                name: "Новый проект",
                res_model: "project.project",
                views: [[false, "form"]],
                target: "new",
            }, {
                onClose: () => this.load(),
            });
        }
    }

    async openProject(p) {
        if (p.is_orders) {
            return this.action.doAction("pmk_orders.action_orders");
        }
        if (p.is_dev) {
            return this.action.doAction("pmk_theme.action_dev_tasks");
        }
        return this.action.doAction("project.act_project_project_2_project_task_all", {
            additionalContext: {
                active_id: p.id,
                active_ids: [p.id],
                active_model: "project.project",
                default_project_id: p.id,
            },
        });
    }

    async openTask(t) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "project.task",
            res_id: t.id,
            views: [[false, "form"]],
            target: "current",
        });
    }
}

registry.category("actions").add("pmk_proj_home", PmkProjHome);
