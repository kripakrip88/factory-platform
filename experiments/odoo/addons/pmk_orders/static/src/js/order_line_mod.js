/** @odoo-module **/
/**
 * Мгновенный клиентский выбор строк счёта (0 мс, без RPC на клик):
 *  • чекбокс «выбрать все / снять все» в шапке слева + чекбокс в каждой строке (внутри handle-ячейки, без лишней колонки);
 *  • миниатюрная кнопка 🎛 (Модификация) прямо в шапке таблицы над иконкой калькулятора;
 *  • клик по заголовку столбца «±%» открывает мини-поповер массовой скидки / наценки (к выбранным или ко всему счёту).
 */
import { onMounted, onPatched, onWillUnmount } from "@odoo/owl";
import { patch } from "@web/core/utils/patch";
import { ListRenderer } from "@web/views/list/list_renderer";

// Храним выбранные lineId по orderId в памяти (переживает перерисовки Owl)
const _selectedByOrder = new Map();

function _getSet(orderId) {
    if (!_selectedByOrder.has(orderId)) {
        _selectedByOrder.set(orderId, new Set());
    }
    return _selectedByOrder.get(orderId);
}

let _activePopover = null;
function _closePopover() {
    if (_activePopover) {
        _activePopover.remove();
        _activePopover = null;
    }
}

patch(ListRenderer.prototype, {
    setup() {
        super.setup();
        onMounted(() => this._pmkEnhanceOrderLines());
        onPatched(() => this._pmkEnhanceOrderLines());
        onWillUnmount(() => _closePopover());
    },

    _pmkOrderContext() {
        const list = this.props.list;
        if (!list || list.resModel !== "sale.order.line") return null;
        const parent = list._parent || list.model?.root;
        if (!parent || parent.resModel !== "sale.order") return null;
        const orderId = parent.resId;
        if (!orderId) return null;
        const data = parent.data || {};
        if (data.state === "cancel" || data.state === "sent" || data.locked || data.pmk_is_revision) {
            return null;
        }
        return { list, parent, orderId };
    },

    _pmkEnhanceOrderLines() {
        const ctx = this._pmkOrderContext();
        if (!ctx) return;
        const table = this.tableRef?.el;
        if (!table) return;

        const { list, parent, orderId } = ctx;
        const selected = _getSet(orderId);
        const records = (list.records || []).filter(
            (r) => r.resId && !r.data.display_type && !r.data.is_downpayment
        );
        const validIds = new Set(records.map((r) => r.resId));
        for (const id of Array.from(selected)) {
            if (!validIds.has(id)) selected.delete(id);
        }

        const theadRow = table.querySelector("thead tr");
        if (!theadRow) return;
        table._pmkSelCtx = { orderId, records, selected, parent };

        // 1. Чекбоксы в строках (внутри handle-ячейки, 0 лишних столбцов, 0 мс отклик)
        const dataRows = Array.from(table.querySelectorAll("tbody tr.o_data_row"));
        const recByDataId = new Map((list.records || []).map((r) => [r.id, r]));

        for (const tr of dataRows) {
            const rec = recByDataId.get(tr.dataset.id);
            const handleTd = tr.querySelector("td.o_handle_cell");
            if (!handleTd || !rec || !rec.resId || rec.data.display_type || rec.data.is_downpayment) continue;

            let cb = handleTd.querySelector("input.pmk-row-sel-cb");
            if (!cb) {
                cb = document.createElement("input");
                cb.type = "checkbox";
                cb.className = "form-check-input pmk-row-sel-cb";
                cb.title = "Выбрать позицию";
                cb.addEventListener("click", (ev) => {
                    ev.stopPropagation();
                });
                cb.addEventListener("change", (ev) => {
                    ev.stopPropagation();
                    const ctx = table._pmkSelCtx || { orderId, records, selected };
                    const rid = Number(cb.dataset.resId);
                    if (cb.checked) ctx.selected.add(rid);
                    else ctx.selected.delete(rid);
                    tr.classList.toggle("pmk-row-selected", cb.checked);
                    this._pmkSyncModHeader(table, ctx.orderId, ctx.records, ctx.selected);
                });
                handleTd.insertBefore(cb, handleTd.firstChild);
            }
            cb.dataset.resId = String(rec.resId);
            const isSel = selected.has(rec.resId);
            cb.checked = isSel;
            tr.classList.toggle("pmk-row-selected", isSel);
        }

        // 2. Чекбокс «Выбрать все / снять все» в шапке над handle-колонкой
        const handleTh = theadRow.querySelector("th.o_handle_cell") || theadRow.children[0];
        if (handleTh) {
            handleTh.style.width = "54px";
            handleTh.style.minWidth = "54px";
            let allCb = handleTh.querySelector("input.pmk-all-sel-cb");
            if (!allCb) {
                allCb = document.createElement("input");
                allCb.type = "checkbox";
                allCb.className = "form-check-input pmk-all-sel-cb";
                allCb.title = "Выбрать все / снять выделение";
                allCb.addEventListener("click", (ev) => ev.stopPropagation());
                allCb.addEventListener("change", (ev) => {
                    ev.stopPropagation();
                    const ctx = table._pmkSelCtx || { orderId, records, selected };
                    if (allCb.checked) {
                        for (const r of ctx.records) ctx.selected.add(r.resId);
                    } else {
                        ctx.selected.clear();
                    }
                    for (const tr of table.querySelectorAll("tbody tr.o_data_row")) {
                        const c = tr.querySelector("input.pmk-row-sel-cb");
                        if (!c) continue;
                        const rid = Number(c.dataset.resId);
                        const on = ctx.selected.has(rid);
                        c.checked = on;
                        tr.classList.toggle("pmk-row-selected", on);
                    }
                    this._pmkSyncModHeader(table, ctx.orderId, ctx.records, ctx.selected);
                });
                handleTh.appendChild(allCb);
            }
        }

        // 3. Миниатюрная кнопка 🎛 (Модификация) прямо в шапке над иконкой калькулятора
        const firstCalcBtn = table.querySelector('tbody button[name="action_pmk_open_line_picker"]');
        let calcColIdx = -1;
        if (firstCalcBtn) {
            const calcTd = firstCalcBtn.closest("td");
            if (calcTd && calcTd.parentElement) {
                calcColIdx = Array.from(calcTd.parentElement.children).indexOf(calcTd);
            }
        }
        const calcTh = calcColIdx >= 0 ? theadRow.children[calcColIdx] : theadRow.children[1];
        if (calcTh) {
            let modBtn = calcTh.querySelector("button.pmk-hdr-mod-btn");
            if (!modBtn) {
                modBtn = document.createElement("button");
                modBtn.type = "button";
                modBtn.className = "pmk-hdr-mod-btn";
                modBtn.innerHTML = '<i class="fa fa-sliders"></i><span class="pmk-hdr-mod-cnt"></span>';
                modBtn.title = "Модификация выбранных позиций (покраска, гибка)";
                modBtn.addEventListener("click", async (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const ids = Array.from(_getSet(orderId));
                    if (!ids.length) {
                        this.env.services.notification.add(
                            "Отметьте квадратиками позиции слева, к которым нужно добавить покраску или гибку.",
                            { type: "warning" }
                        );
                        return;
                    }
                    try {
                        const action = await this.env.services.orm.call(
                            "sale.order",
                            "action_pmk_open_modification",
                            [[orderId]],
                            { line_ids: ids }
                        );
                        if (action) {
                            if (action.type === "ir.actions.act_window" && !action.views) {
                                action.views = [[false, "form"]];
                            }
                            await this.env.services.action.doAction(action, {
                                onClose: async () => {
                                    _getSet(orderId).clear();
                                    await parent.load();
                                },
                            });
                        }
                    } catch (err) {
                        console.error("pmk_open_modification error", err);
                    }
                });
                calcTh.style.textAlign = "center";
                calcTh.appendChild(modBtn);
            }
        }

        // 3.5. Кнопка «Удалить выбранные» в шапке над колонкой корзин строк
        const firstDelTd = table.querySelector("tbody td.o_list_record_remove");
        let delColIdx = -1;
        if (firstDelTd && firstDelTd.parentElement) {
            delColIdx = Array.from(firstDelTd.parentElement.children).indexOf(firstDelTd);
        }
        const lastTh = delColIdx >= 0 ? theadRow.children[delColIdx] : theadRow.lastElementChild;
        if (lastTh) {
            let delBtn = lastTh.querySelector("button.pmk-hdr-del-btn");
            if (!delBtn) {
                delBtn = document.createElement("button");
                delBtn.type = "button";
                delBtn.className = "pmk-hdr-del-btn";
                delBtn.innerHTML = '<i class="fa fa-trash-o"></i><span class="pmk-hdr-del-cnt"></span>';
                delBtn.title = "Удалить выбранные позиции";
                delBtn.addEventListener("click", async (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const ctx = table._pmkSelCtx || { orderId, parent };
                    const ids = Array.from(_getSet(ctx.orderId));
                    if (!ids.length) {
                        this.env.services.notification.add(
                            "Отметьте позиции слева, которые нужно удалить.",
                            { type: "warning" }
                        );
                        return;
                    }
                    if (!window.confirm(`Удалить выбранные позиции (${ids.length} шт.)?`)) {
                        return;
                    }
                    try {
                        await this.env.services.orm.unlink("sale.order.line", ids);
                        _getSet(ctx.orderId).clear();
                        await ctx.parent.load();
                    } catch (err) {
                        console.error("pmk_delete_lines error", err);
                        this.env.services.notification.add(
                            "Не удалось удалить позиции (возможно, счёт уже подтверждён).",
                            { type: "danger" }
                        );
                    }
                });
                lastTh.style.textAlign = "center";
                lastTh.appendChild(delBtn);
            }
        }

        // 3.8. Выпадашка ₽/т | ₽/кг прямо в заголовке столбца веса
        const wTh = table.querySelector('thead th[data-name="pmk_price_per_ton"], thead th[data-name="pmk_price_per_kg"]');
        if (wTh && !wTh.querySelector("select.pmk-hdr-weight-sel")) {
            const labelSpan = wTh.querySelector("span.text-truncate, span.d-block");
            if (labelSpan) {
                const curMode = ctx.parent.data?.pmk_weight_price_unit || "ton";
                const sel = document.createElement("select");
                sel.className = "pmk-hdr-weight-sel";
                sel.title = "Единица расчёта по весу";
                sel.innerHTML = '<option value="ton">₽/т</option><option value="kg">₽/кг</option>';
                sel.value = curMode;
                sel.addEventListener("click", (ev) => ev.stopPropagation());
                sel.addEventListener("pointerdown", (ev) => ev.stopPropagation());
                sel.addEventListener("change", async (ev) => {
                    ev.stopPropagation();
                    await ctx.parent.update({ pmk_weight_price_unit: sel.value });
                });
                labelSpan.textContent = "";
                labelSpan.appendChild(sel);
            }
        } else if (wTh) {
            const sel = wTh.querySelector("select.pmk-hdr-weight-sel");
            const curMode = ctx.parent.data?.pmk_weight_price_unit || "ton";
            if (sel && sel.value !== curMode) sel.value = curMode;
        }

        // 4. Клик по заголовку столбца «±%» → мини-поповер массовой скидки / наценки
        const pctTh = theadRow.querySelector('th[data-name="pmk_adj_pct"]');
        if (pctTh && !pctTh.dataset.pmkPctBound) {
            pctTh.dataset.pmkPctBound = "1";
            pctTh.classList.add("pmk-pct-hdr");
            pctTh.title = "Нажмите, чтобы задать скидку (−%) или наценку (+%) на выбранные позиции или весь счёт";
            pctTh.addEventListener("click", (ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                this._pmkOpenPctPopover(pctTh, orderId, parent);
            });
        }

        this._pmkSyncModHeader(table, orderId, records, selected);
    },

    _pmkSyncModHeader(table, orderId, records, selected) {
        const cnt = selected.size;
        const allCb = table.querySelector("thead input.pmk-all-sel-cb");
        if (allCb) {
            allCb.checked = records.length > 0 && cnt === records.length;
            allCb.indeterminate = cnt > 0 && cnt < records.length;
        }
        const modBtn = table.querySelector("thead button.pmk-hdr-mod-btn");
        if (modBtn) {
            modBtn.classList.toggle("is-active", cnt > 0);
            const badge = modBtn.querySelector(".pmk-hdr-mod-cnt");
            if (badge) badge.textContent = cnt > 0 ? String(cnt) : "";
        }
        const delBtn = table.querySelector("thead button.pmk-hdr-del-btn");
        if (delBtn) {
            delBtn.classList.toggle("is-active", cnt > 0);
            const dbadge = delBtn.querySelector(".pmk-hdr-del-cnt");
            if (dbadge) dbadge.textContent = cnt > 0 ? String(cnt) : "";
        }
        const wrap = table.closest(".o_list_renderer");
        if (wrap) {
            let barBtn = wrap.querySelector(":scope > button.pmk-bulk-del-bar");
            if (!barBtn && cnt > 0) {
                barBtn = document.createElement("button");
                barBtn.type = "button";
                barBtn.className = "pmk-bulk-del-bar";
                barBtn.addEventListener("click", (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const hDel = table.querySelector("thead button.pmk-hdr-del-btn");
                    if (hDel) hDel.click();
                });
                wrap.insertBefore(barBtn, wrap.firstChild);
            }
            if (barBtn) {
                barBtn.style.display = cnt > 0 ? "inline-flex" : "none";
                barBtn.innerHTML = `<i class="fa fa-trash-o"></i> Удалить выбранные (${cnt})`;
            }
            let grpBtn = wrap.querySelector(":scope > button.pmk-bulk-group-bar");
            if (!grpBtn && cnt >= 2) {
                grpBtn = document.createElement("button");
                grpBtn.type = "button";
                grpBtn.className = "pmk-bulk-del-bar pmk-bulk-group-bar";
                grpBtn.style.marginLeft = "8px";
                grpBtn.addEventListener("click", async (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    const ids = Array.from(table.querySelectorAll("tbody input.pmk-row-sel-cb:checked"))
                        .map((cb) => Number(cb.dataset.solId || 0))
                        .filter((n) => n > 0);
                    const recId = this.props.record?.resId || 0;
                    if (!recId || ids.length < 2) return;
                    try {
                        const res = await this.orm.call("sale.order", "action_pmk_group_dobor_lines", [recId, ids]);
                        this.notification.add(
                            `Объединено в ${res.group_name} (${res.count} поз.), цены пересчитаны`,
                            { type: "success" }
                        );
                        await this.props.record.load();
                    } catch (e) {
                        this.notification.add(e?.data?.message || e?.message || "Ошибка объединения", { type: "danger" });
                    }
                });
                wrap.insertBefore(grpBtn, barBtn ? barBtn.nextSibling : wrap.firstChild);
            }
            if (grpBtn) {
                grpBtn.style.display = cnt >= 2 ? "inline-flex" : "none";
                grpBtn.innerHTML = `<i class="fa fa-object-group"></i> Объединить в партию (${cnt})`;
            }
        }
        // Точное выравнивание кнопок шапки по фактическим координатам первой строки (0.0 px)
        requestAnimationFrame(() => {
            const firstRowCb = table.querySelector("tbody input.pmk-row-sel-cb");
            if (allCb && firstRowCb) {
                allCb.style.transform = "";
                const dx = firstRowCb.getBoundingClientRect().left - allCb.getBoundingClientRect().left;
                if (Math.abs(dx) > 0.25 && Math.abs(dx) < 24) {
                    allCb.style.transform = `translateX(${dx.toFixed(1)}px)`;
                }
            }
            const firstCalc = table.querySelector('tbody button[name="action_pmk_open_line_picker"]');
            if (modBtn && firstCalc) {
                modBtn.style.transform = "";
                const rM = modBtn.getBoundingClientRect();
                const rC = firstCalc.getBoundingClientRect();
                const dx = (rC.left + rC.width / 2) - (rM.left + rM.width / 2);
                if (Math.abs(dx) > 0.25 && Math.abs(dx) < 24) {
                    modBtn.style.transform = `translateX(${dx.toFixed(1)}px)`;
                }
            }
        });
    },

    _pmkOpenPctPopover(anchorEl, orderId, parent) {
        _closePopover();
        const ids = Array.from(_getSet(orderId));
        const rect = anchorEl.getBoundingClientRect();

        const pop = document.createElement("div");
        pop.className = "pmk-pct-popover";
        pop.innerHTML = `
            <div class="pmk-pct-pop-title">Скидка (−%) / Наценка (+%)</div>
            <div class="pmk-pct-pop-row">
                <input type="number" step="0.5" class="form-control form-control-sm pmk-pct-input" placeholder="Напр. -5 или 10" value="0"/>
                <span class="pmk-pct-unit">%</span>
            </div>
            <div class="pmk-pct-pop-presets">
                <button type="button" data-v="-10">−10%</button>
                <button type="button" data-v="-5">−5%</button>
                <button type="button" data-v="0">0%</button>
                <button type="button" data-v="5">+5%</button>
                <button type="button" data-v="10">+10%</button>
            </div>
            <div class="pmk-pct-pop-actions">
                <button type="button" class="btn btn-sm btn-primary pmk-pct-apply-sel" ${ids.length ? "" : "disabled"}>
                    К выбранным (${ids.length})
                </button>
                <button type="button" class="btn btn-sm btn-outline-secondary pmk-pct-apply-all">
                    На весь счёт
                </button>
            </div>
        `;
        document.body.appendChild(pop);
        _activePopover = pop;

        const left = Math.min(window.innerWidth - 260, Math.max(12, rect.left - 120));
        pop.style.top = `${rect.bottom + 6}px`;
        pop.style.left = `${left}px`;

        const inp = pop.querySelector(".pmk-pct-input");
        inp.focus();
        inp.select();

        pop.querySelectorAll(".pmk-pct-pop-presets button").forEach((b) => {
            b.addEventListener("click", () => {
                inp.value = b.dataset.v;
                inp.focus();
            });
        });

        const applyPct = async (useSelected) => {
            const val = parseFloat((inp.value || "0").replace(",", ".")) || 0;
            _closePopover();
            await this.env.services.orm.call(
                "sale.order",
                "pmk_apply_adj_pct",
                [[orderId], val],
                { line_ids: useSelected ? ids : null }
            );
            await parent.load();
        };

        pop.querySelector(".pmk-pct-apply-sel").addEventListener("click", () => applyPct(true));
        pop.querySelector(".pmk-pct-apply-all").addEventListener("click", () => applyPct(false));

        const onOutside = (e) => {
            if (!pop.contains(e.target) && !anchorEl.contains(e.target)) {
                _closePopover();
                document.removeEventListener("mousedown", onOutside);
            }
        };
        setTimeout(() => document.addEventListener("mousedown", onOutside), 0);
    },
});
