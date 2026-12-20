/** @odoo-module **/
/**
 * Переключатель «Режим обучения» в меню аватарки (Антон 14.12.2026).
 *
 * Когда режим обучения ВЫКЛЮЧЕН (body.o_pmk_hints_off):
 *   — скрываются все обучающие подсказки и шпаргалки по горячим клавишам
 *     в счёте, расчёте, таблицах калькуляторов и справочниках;
 *   — подсказки в пустых экранах (empty-state, когда позиций ещё нет) остаются.
 * Состояние сохраняется в localStorage и применяется мгновенно без перезагрузки.
 */
import { registry } from "@web/core/registry";

const STORAGE_KEY = "pmk_training_mode";

function isTrainingEnabled() {
    try {
        const val = window.localStorage.getItem(STORAGE_KEY);
        // По умолчанию включено для новых пользователей; выключил один раз — запомнилось навсегда
        return val === null ? true : val === "1";
    } catch {
        return true;
    }
}

function applyTrainingClass(enabled) {
    const apply = () => {
        if (document.body) {
            document.body.classList.toggle("o_pmk_hints_off", !enabled);
        }
    };
    if (document.body) {
        apply();
    } else {
        document.addEventListener("DOMContentLoaded", apply, { once: true });
    }
}

applyTrainingClass(isTrainingEnabled());

registry.category("user_menuitems").add(
    "pmk_training_mode",
    () => {
        const enabled = isTrainingEnabled();
        return {
            type: "switch",
            id: "pmk_training_mode",
            description: "Режим обучения",
            isChecked: enabled,
            callback: () => {
                const next = !isTrainingEnabled();
                try {
                    window.localStorage.setItem(STORAGE_KEY, next ? "1" : "0");
                } catch {
                    // ignore storage quota errors
                }
                applyTrainingClass(next);
            },
            sequence: 19,
        };
    },
    { force: true }
);
