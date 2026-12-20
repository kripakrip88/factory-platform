/** @odoo-module **/
/**
 * Диаграмма Ганта «Заказы в работе» (project.task):
 *  - Кнопка переключения в шапке ControlPanel («Список | Канбан | Гант»)
 *  - Фиксированная левая таблица (~390px) + горизонтально прокручиваемая шкала
 *  - Масштабы Дни | Недели | Месяц, вертикальная линия «Сегодня», фильтр, поиск
 */
import { Component, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { ControlPanel } from "@web/search/control_panel/control_panel";

const MONTHS_RU = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
];
const MONTHS_SHORT_RU = [
    "янв", "фев", "мар", "апр", "май", "июн",
    "июл", "авг", "сен", "окт", "ноя", "дек",
];
const WEEKDAYS_RU = ["Вс", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб"];

const SCALES = {
    day: { key: "day", label: "Дни", dayWidth: 36 },
    week: { key: "week", label: "Недели", dayWidth: 16 },
    month: { key: "month", label: "Месяц", dayWidth: 6 },
};

function parseIsoDate(iso) {
    if (!iso) return null;
    const [y, m, d] = iso.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, d));
}

function addDays(date, days) {
    const res = new Date(date.getTime());
    res.setUTCDate(res.getUTCDate() + days);
    return res;
}

function diffDays(a, b) {
    return Math.round((b.getTime() - a.getTime()) / 86400000);
}

function fmtDayMonth(date) {
    const d = String(date.getUTCDate()).padStart(2, "0");
    const m = String(date.getUTCMonth() + 1).padStart(2, "0");
    return `${d}.${m}`;
}

patch(ControlPanel.prototype, {
    setup() {
        super.setup(...arguments);
        this._pmkActionService = useService("action");
    },

    get pmkIsOrdersAction() {
        return (
            this.env.searchModel?.resModel === "project.task" &&
            (this.env.config?.actionName === "Заказы в работе" ||
                window.location.pathname.includes("orders-in-work"))
        );
    },

    pmkOpenGantt() {
        this._pmkActionService.doAction("pmk_orders.action_orders_gantt");
    },
});

export class OrdersGanttView extends Component {
    static template = "pmk_orders.OrdersGanttView";
    static props = { "*": true };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.timelineRef = useRef("timeline");
        this.leftBodyRef = useRef("leftBody");
        this.rightBodyRef = useRef("rightBody");
        this._syncingScroll = false;

        this.state = useState({
            loading: true,
            showAll: false,
            search: "",
            scale: "day",
            today: "",
            tasks: [],
            hoveredTask: null,
            tooltipStyle: "",
        });

        onWillStart(() => this.loadData());
        onMounted(() => {
            requestAnimationFrame(() => this.scrollToToday(false));
        });
    }

    async loadData() {
        this.state.loading = true;
        try {
            const data = await this.orm.call("project.task", "pmk_get_gantt_data", [], {
                show_all: this.state.showAll,
            });
            this.state.today = data.today;
            this.state.tasks = data.tasks || [];
        } finally {
            this.state.loading = false;
        }
    }

    async toggleShowAll(showAll) {
        if (this.state.showAll === showAll) return;
        this.state.showAll = showAll;
        await this.loadData();
        requestAnimationFrame(() => this.scrollToToday(false));
    }

    setScale(scaleKey) {
        if (this.state.scale === scaleKey) return;
        this.state.scale = scaleKey;
        requestAnimationFrame(() => this.scrollToToday(false));
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value || "";
    }

    get filteredTasks() {
        const q = (this.state.search || "").trim().toLowerCase();
        if (!q) return this.state.tasks;
        return this.state.tasks.filter((t) => {
            return (
                (t.order_number || "").toLowerCase().includes(q) ||
                (t.partner_name || "").toLowerCase().includes(q) ||
                (t.name || "").toLowerCase().includes(q) ||
                (t.deal_number || "").toLowerCase().includes(q)
            );
        });
    }

    get scaleConfig() {
        return SCALES[this.state.scale] || SCALES.day;
    }

    get timeline() {
        const dayWidth = this.scaleConfig.dayWidth;
        const todayDate = parseIsoDate(this.state.today) || new Date();
        let minDate = addDays(todayDate, -14);
        let maxDate = addDays(todayDate, 45);

        for (const t of this.filteredTasks) {
            const s = parseIsoDate(t.date_start);
            const e = parseIsoDate(t.date_due) || (s ? addDays(s, 7) : null);
            if (s && addDays(s, -5) < minDate) minDate = addDays(s, -5);
            if (e && addDays(e, 10) > maxDate) maxDate = addDays(e, 10);
        }

        const totalDays = Math.max(30, diffDays(minDate, maxDate) + 1);
        const totalWidth = totalDays * dayWidth;
        const todayIdx = diffDays(minDate, todayDate);
        const todayLeft = todayIdx * dayWidth + Math.floor(dayWidth / 2);

        const months = [];
        const ticks = [];
        const weekends = [];

        let curMonthKey = null;
        let curMonthStart = 0;

        for (let i = 0; i < totalDays; i++) {
            const d = addDays(minDate, i);
            const y = d.getUTCFullYear();
            const m = d.getUTCMonth();
            const dow = d.getUTCDay();
            const dom = d.getUTCDate();
            const mKey = `${y}-${m}`;

            if (mKey !== curMonthKey) {
                if (curMonthKey !== null) {
                    const prev = months[months.length - 1];
                    prev.widthPx = (i - curMonthStart) * dayWidth;
                }
                months.push({
                    key: mKey,
                    label: `${MONTHS_RU[m]} ${y}`,
                    shortLabel: `${MONTHS_SHORT_RU[m]} ${String(y).slice(2)}`,
                    leftPx: i * dayWidth,
                    widthPx: 0,
                });
                curMonthKey = mKey;
                curMonthStart = i;
            }

            if (dow === 0 || dow === 6) {
                if (this.state.scale !== "month") {
                    weekends.push({
                        key: i,
                        leftPx: i * dayWidth,
                        widthPx: dayWidth,
                    });
                }
            }

            if (this.state.scale === "day") {
                ticks.push({
                    key: i,
                    leftPx: i * dayWidth,
                    widthPx: dayWidth,
                    top: String(dom),
                    sub: WEEKDAYS_RU[dow],
                    isWeekend: dow === 0 || dow === 6,
                    isToday: i === todayIdx,
                });
            } else if (this.state.scale === "week") {
                if (dow === 1 || i === 0) {
                    ticks.push({
                        key: i,
                        leftPx: i * dayWidth,
                        widthPx: 7 * dayWidth,
                        top: fmtDayMonth(d),
                        sub: "",
                        isWeekend: false,
                        isToday: false,
                    });
                }
            } else if (this.state.scale === "month") {
                if (dom === 1 || i === 0) {
                    ticks.push({
                        key: i,
                        leftPx: i * dayWidth,
                        widthPx: 30 * dayWidth,
                        top: `${MONTHS_SHORT_RU[m]}`,
                        sub: "",
                        isWeekend: false,
                        isToday: false,
                    });
                }
            }
        }
        if (months.length) {
            months[months.length - 1].widthPx = (totalDays - curMonthStart) * dayWidth;
        }

        return {
            minDate,
            totalDays,
            totalWidth,
            dayWidth,
            todayLeft,
            months,
            ticks,
            weekends,
        };
    }

    getBarMetrics(task) {
        const tl = this.timeline;
        const s = parseIsoDate(task.date_start) || tl.minDate;
        const startIdx = diffDays(tl.minDate, s);
        const leftPx = startIdx * tl.dayWidth;
        let widthPx;
        if (task.date_due) {
            const e = parseIsoDate(task.date_due);
            const endIdx = Math.max(startIdx, diffDays(tl.minDate, e));
            widthPx = Math.max(tl.dayWidth, (endIdx - startIdx + 1) * tl.dayWidth);
        } else {
            widthPx = Math.max(56, 7 * tl.dayWidth);
        }
        return {
            leftPx,
            widthPx,
            style: `left: ${leftPx}px; width: ${widthPx}px;`,
        };
    }

    scrollToToday(smooth = true) {
        const el = this.timelineRef.el;
        if (!el) return;
        const tl = this.timeline;
        const target = Math.max(0, tl.todayLeft - el.clientWidth * 0.25);
        el.scrollTo({ left: target, behavior: smooth ? "smooth" : "auto" });
    }

    onLeftScroll(ev) {
        if (this._syncingScroll) return;
        this._syncingScroll = true;
        if (this.rightBodyRef.el) {
            this.rightBodyRef.el.scrollTop = ev.target.scrollTop;
        }
        requestAnimationFrame(() => {
            this._syncingScroll = false;
        });
    }

    onRightScroll(ev) {
        if (this._syncingScroll) return;
        this._syncingScroll = true;
        if (this.leftBodyRef.el) {
            this.leftBodyRef.el.scrollTop = ev.target.scrollTop;
        }
        requestAnimationFrame(() => {
            this._syncingScroll = false;
        });
    }

    onBarMouseEnter(task, ev) {
        const rect = ev.currentTarget.getBoundingClientRect();
        const top = Math.min(window.innerHeight - 170, Math.max(12, rect.bottom + 8));
        const left = Math.min(window.innerWidth - 320, Math.max(12, rect.left));
        this.state.hoveredTask = task;
        this.state.tooltipStyle = `top: ${top}px; left: ${left}px;`;
    }

    onBarMouseLeave() {
        this.state.hoveredTask = null;
    }

    formatWorkdaysLeft(task) {
        if (task.workdays_left === null || task.workdays_left === undefined) {
            return "Срок сдачи не задан";
        }
        if (task.workdays_left < 0) {
            return `Просрочено на ${Math.abs(task.workdays_left)} раб. дн.`;
        }
        if (task.workdays_left === 0) {
            return "Сдача сегодня";
        }
        return `Осталось ${task.workdays_left} раб. дн.`;
    }

    openTask(task) {
        this.state.hoveredTask = null;
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "project.task",
            res_id: task.id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    switchToView(viewType) {
        this.action.doAction("pmk_orders.action_orders", { viewType });
    }
}

registry.category("actions").add("pmk_orders.orders_gantt", OrdersGanttView);
