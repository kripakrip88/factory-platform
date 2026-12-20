/** @odoo-module **/
import { Component, onWillStart, onWillUpdateProps, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

const COLORS = ["#2563eb", "#059669", "#d97706", "#7c3aed", "#dc2626", "#0891b2", "#4f46e5", "#65a30d"];

function fmtDateShort(iso) {
    if (!iso) return "";
    const parts = String(iso).split("-");
    if (parts.length !== 3) return iso;
    return `${parts[2]}.${parts[1]}.${parts[0]}`;
}

function fmtDateAxis(iso) {
    if (!iso) return "";
    const parts = String(iso).split("-");
    if (parts.length !== 3) return iso;
    return `${parts[2]}.${parts[1]}`;
}

function fmtNum(v, dec = 0) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    return Number(v).toLocaleString("ru-RU", {
        minimumFractionDigits: dec,
        maximumFractionDigits: dec,
    });
}

export class PmkProductPriceChart extends Component {
    static template = "pmk_bridge.ProductPriceChart";
    static props = { ...standardWidgetProps };

    setup() {
        this.orm = useService("orm");
        this.state = useState({
            loading: true,
            grade: "",
            range: "30", // '30' | '90' | 'all'
            data: null,
            hovered: null,
        });
        this._lastId = null;

        onWillStart(() => this._load(this.props.record?.resId, ""));
        onWillUpdateProps((nextProps) => {
            const nextId = nextProps.record?.resId || null;
            if (nextId !== this._lastId) {
                this.state.grade = "";
                this.state.hovered = null;
                this._load(nextId, "");
            }
        });
    }

    async _load(resId, grade) {
        this._lastId = resId || null;
        if (!resId) {
            this.state.data = null;
            this.state.loading = false;
            return;
        }
        this.state.loading = true;
        try {
            const res = await this.orm.call(
                "product.template",
                "pmk_market_price_data",
                [[resId]],
                { grade: grade || false, days: 30 }
            );
            this.state.data = res || null;
            if (this.state.data?.points?.length) {
                const inWin = this.state.data.points.filter((p) => p.in_window).length;
                if (inWin < 2 && this.state.data.points.length >= 2) {
                    this.state.range = "all";
                }
            }
        } catch {
            this.state.data = null;
        } finally {
            this.state.loading = false;
        }
    }

    async selectGrade(grade) {
        if (this.state.grade === grade) return;
        this.state.grade = grade;
        this.state.hovered = null;
        await this._load(this._lastId, grade);
    }

    selectRange(range) {
        this.state.range = range;
        this.state.hovered = null;
    }

    onHover(pt) {
        this.state.hovered = pt;
    }

    onLeave() {
        this.state.hovered = null;
    }

    fmtNum(v, dec = 0) {
        return fmtNum(v, dec);
    }

    fmtDate(iso) {
        return fmtDateShort(iso);
    }

    get chart() {
        const d = this.state.data;
        if (!d || !d.points || !d.points.length) return null;
        const useTon = Boolean(d.has_ton && d.avg_ton > 0);
        const allPts = d.points
            .map((p) => ({
                ...p,
                val: useTon ? p.price_ton : p.price_base,
                ts: new Date(p.date + "T00:00:00").getTime(),
            }))
            .filter((p) => p.val > 0 && Number.isFinite(p.ts));
        if (!allPts.length) return null;

        const maxAllTs = Math.max(...allPts.map((p) => p.ts));
        let pts = allPts;
        if (this.state.range === "30") {
            const cut = maxAllTs - 30 * 86400000;
            const sub = allPts.filter((p) => p.ts >= cut);
            if (sub.length) pts = sub;
        } else if (this.state.range === "90") {
            const cut = maxAllTs - 90 * 86400000;
            const sub = allPts.filter((p) => p.ts >= cut);
            if (sub.length) pts = sub;
        }

        const W = 1240;
        const H = 228;
        const padL = 72;
        const padR = 104;
        const padT = 16;
        const padB = 30;
        const plotW = W - padL - padR;
        const plotH = H - padT - padB;

        const minTs = Math.min(...pts.map((p) => p.ts));
        const maxTs = Math.max(...pts.map((p) => p.ts));
        const rawSpanTs = maxTs - minTs;
        const padTs = rawSpanTs > 0 ? Math.max(rawSpanTs * 0.04, 86400000 * 0.5) : 86400000;
        const axisMinTs = minTs - padTs;
        const axisMaxTs = maxTs + padTs;
        const spanTs = Math.max(axisMaxTs - axisMinTs, 86400000);

        const avgVal = useTon ? d.avg_ton : d.avg_base;
        const vals = pts.map((p) => p.val).concat(avgVal > 0 ? [avgVal] : []);
        const rawMin = Math.min(...vals);
        const rawMax = Math.max(...vals);
        const padVal = Math.max((rawMax - rawMin) * 0.16, rawMax * 0.04, 1);
        const minV = Math.max(0, rawMin - padVal);
        const maxV = rawMax + padVal;
        const spanV = Math.max(maxV - minV, 1);

        const xOf = (ts) => padL + ((ts - axisMinTs) / spanTs) * plotW;
        const yOf = (v) => padT + plotH - ((v - minV) / spanV) * plotH;

        // В режиме «Все марки» с несколькими марками строим отдельную серию по каждой марке стали
        const distinctGrades = [...new Set(pts.map((p) => p.grade || "Без марки"))];
        const byGradeMode = !this.state.grade && distinctGrades.filter((g) => g !== "Без марки").length > 1;

        const yTicks = [];
        for (let i = 0; i <= 3; i++) {
            const v = minV + (spanV * i) / 3;
            yTicks.push({
                y: Math.round(yOf(v)),
                label: fmtNum(useTon ? Math.round(v) : v, useTon ? 0 : 2),
            });
        }

        const xTicks = [];
        const uniqDates = [...new Set(pts.map((p) => p.date))].sort();
        if (uniqDates.length <= 7) {
            for (const iso of uniqDates) {
                const ts = new Date(iso + "T00:00:00").getTime();
                xTicks.push({ x: Math.round(xOf(ts)), label: fmtDateAxis(iso) });
            }
        } else {
            for (let i = 0; i < 6; i++) {
                const ts = minTs + ((maxTs - minTs) * i) / 5;
                const iso = new Date(ts).toISOString().slice(0, 10);
                xTicks.push({ x: Math.round(xOf(ts)), label: fmtDateAxis(iso) });
            }
        }

        const series = [];
        let dots = [];
        let legend = [];

        if (byGradeMode) {
            const gradeOrder = distinctGrades.sort((a, b) => {
                if (a === "Без марки") return 1;
                if (b === "Без марки") return -1;
                return a.localeCompare(b, "ru");
            });
            const colorOfGrade = (g) =>
                g === "Без марки" ? "#94a3b8" : COLORS[gradeOrder.indexOf(g) % COLORS.length];

            for (const g of gradeOrder) {
                const gPts = pts.filter((p) => (p.grade || "Без марки") === g);
                const color = colorOfGrade(g);
                const byDate = new Map();
                for (const p of gPts) {
                    if (!byDate.has(p.date)) byDate.set(p.date, []);
                    byDate.get(p.date).push(p.val);
                }
                const coords = [...byDate.entries()]
                    .sort((a, b) => a[0].localeCompare(b[0]))
                    .map(([iso, arr]) => {
                        const ts = new Date(iso + "T00:00:00").getTime();
                        const avg = arr.reduce((a, b) => a + b, 0) / arr.length;
                        return `${Math.round(xOf(ts))},${Math.round(yOf(avg))}`;
                    })
                    .join(" ");

                const winPts = gPts.filter((p) => p.in_window);
                const calcPts = winPts.length ? winPts : gPts;
                const gAvg = calcPts.reduce((a, p) => a + p.val, 0) / calcPts.length;

                series.push({
                    key: g,
                    color,
                    coords,
                    dashed: g === "Без марки",
                });
                legend.push({
                    name: g,
                    gradeKey: g === "Без марки" ? "" : g,
                    color,
                    avgFmt: useTon ? `${fmtNum(gAvg, 0)} ₽/т` : `${fmtNum(gAvg, 2)} ₽/${d.uom}`,
                    clickable: g !== "Без марки",
                });
            }

            dots = pts.map((p) => ({
                ...p,
                cx: Math.round(xOf(p.ts)),
                cy: Math.round(yOf(p.val)),
                color: colorOfGrade(p.grade || "Без марки"),
                dateFmt: fmtDateShort(p.date),
                valFmt: useTon ? `${fmtNum(p.price_ton, 0)} ₽/т` : `${fmtNum(p.price_base, 2)} ₽/${d.uom}`,
            }));
        } else {
            const supList = [...new Set(pts.map((p) => p.supplier))];
            const colorOf = (sup) => COLORS[supList.indexOf(sup) % COLORS.length];

            const byDate = new Map();
            for (const p of pts) {
                if (!byDate.has(p.date)) byDate.set(p.date, []);
                byDate.get(p.date).push(p.val);
            }
            const coords = [...byDate.entries()]
                .sort((a, b) => a[0].localeCompare(b[0]))
                .map(([iso, arr]) => {
                    const ts = new Date(iso + "T00:00:00").getTime();
                    const avg = arr.reduce((a, b) => a + b, 0) / arr.length;
                    return `${Math.round(xOf(ts))},${Math.round(yOf(avg))}`;
                })
                .join(" ");

            series.push({ key: "trend", color: "#94a3b8", coords, dashed: false });
            dots = pts.map((p) => ({
                ...p,
                cx: Math.round(xOf(p.ts)),
                cy: Math.round(yOf(p.val)),
                color: colorOf(p.supplier),
                dateFmt: fmtDateShort(p.date),
                valFmt: useTon ? `${fmtNum(p.price_ton, 0)} ₽/т` : `${fmtNum(p.price_base, 2)} ₽/${d.uom}`,
            }));
            legend = supList.slice(0, 8).map((s) => ({
                name: s,
                gradeKey: "",
                color: colorOf(s),
                avgFmt: "",
                clickable: false,
            }));
        }

        const winStartTs = d.window_from ? new Date(d.window_from + "T00:00:00").getTime() : maxTs;
        const winX = Math.max(padL, Math.round(xOf(Math.max(axisMinTs, winStartTs))));
        const winW = Math.max(8, padL + plotW - winX);

        return {
            W,
            H,
            padL,
            padR,
            padT,
            plotW,
            plotH,
            useTon,
            byGradeMode,
            yTicks,
            xTicks,
            series,
            avgY: !byGradeMode && avgVal > 0 ? Math.round(yOf(avgVal)) : null,
            avgLabel: useTon ? `${fmtNum(avgVal, 0)} ₽/т` : `${fmtNum(avgVal, 2)} ₽`,
            winX,
            winW,
            dots,
            legend,
        };
    }
}

registry.category("view_widgets").add("pmk_product_price_chart", {
    component: PmkProductPriceChart,
});
