/** @odoo-module **/
/**
 * Шапка документа — разбор UX, шаг 48 (06.10.2026).
 *
 * Разметка — xml/form_head.xml, стили — scss/forms_nexus.scss и dark.scss,
 * раздел «Шаг 48». Правила без Odoo — js/form_head_rules.js (их гоняет node).
 *
 * 1. КНОПКИ И ЭТАП — В СТРОКУ ПУТИ (только формы с меткой o_pmk_header_up:
 *    сделка и лид, расчёт, доборка — views/step48_header_up.xml). Строка
 *    кнопок <header> занимала под строкой пути ещё 50 px. Ядро уже переносит
 *    в строку пути кнопки-счётчики: разбирает блок button_box отдельно и
 *    рисует его в слоте layout-actions (form_controller.js/xml ядра). Тем же
 *    приёмом разбираем копию <header> на две части — кнопки и этап (та же
 *    раскладка, что в FormCompiler.compileHeader) — и рисуем кнопки перед
 *    счётчиками, этап — перед стрелками листалки. В листе шапка убирается
 *    условием t-if (патч compileHeader по метке формы), а не стилем: копия
 *    одна — нет двойных горячих клавиш и одинаковых id полей.
 *    От 1200 px (SIZES.XL; почему не 992 — form_head_rules.js,
 *    HEADER_UP_MIN_SIZE). Уже — шапка в листе, как раньше; в окне (лид из
 *    почты) — тоже. Смена ширины: контроллер перерисовывается по
 *    ui.bus «resize», лист — своим onResize (до 200 мс).
 *    XML форм не меняется: xpath наследников и тесты, которые ищут кнопки в
 *    <header>, целы.
 * 2. «СОХРАНИТЬ» И «ОТМЕНИТЬ» — подсказки с клавишей (Alt+S, Alt+J; на Mac
 *    Control). Сами кнопки — xml/form_head.xml.
 * 3. «⚙ ДЕЙСТВИЯ ▾» — подсказка с клавишей Alt+U.
 * 4. ЛИСТАЛКА ФОРМЫ без счётчика «1 / 2»: в подсказке стрелки —
 *    «Следующая — Control+N (2 из 6)». Листалки списков и канбана не
 *    тронуты: подсказка штатная.
 * 5. СТРОКА ПУТИ: номер документа с датой («СД-00001 от 27.09.2026») — тоже
 *    «короткое» звено, не сжимается (xml/breadcrumbs.xml).
 *
 * ⚠️ ПАТЧ ВНУТРЕННОСТЕЙ ЯДРА (FormController.setup и components,
 * FormCompiler.compileHeader, шаблоны web.FormView, FormStatusIndicator,
 * FormCogMenu, Breadcrumbs, Pager) — перепроверять при обновлении Odoo.
 * Узлы ядра, на которые опираемся, сверяет tests/test_step48_header.py.
 */
import { useEffect, useState, useSubEnv } from "@odoo/owl";
import { isMacOS } from "@web/core/browser/feature_detection";
import { _t } from "@web/core/l10n/translation";
import { Pager } from "@web/core/pager/pager";
import { SIZES } from "@web/core/ui/ui_service";
import { patch } from "@web/core/utils/patch";
import { Breadcrumbs } from "@web/search/breadcrumbs/breadcrumbs";
import { FormCogMenu } from "@web/views/form/form_cog_menu/form_cog_menu";
import { FormCompiler } from "@web/views/form/form_compiler";
import { FormController } from "@web/views/form/form_controller";
import { FormStatusIndicator } from "@web/views/form/form_status_indicator/form_status_indicator";
import { StatusBarButtons } from "@web/views/form/status_bar_buttons/status_bar_buttons";
import { useViewCompiler } from "@web/views/view_compiler";
import {
    HEAD_A_CLASS,
    HEADER_UP_CLASS,
    INLINE_HEAD_CLASS,
    backTooltip,
    headButtonFlags,
    headerUpAt,
    hotkeyLabel,
    isAlwaysHidden,
    isShortCrumb,
    isStatusNode,
    pagerTooltip,
    splitHeadSlots,
} from "@pmk_theme/js/form_head_rules";

let pmkInlineSeq = 0;

// Скомпилированная шапка в строке пути ищет компонент строки кнопок у
// контроллера (как ButtonBox у счётчиков). Наследники без своего static
// components (сделка — pmk_deal, расчёт — pmk_calc) берут его отсюда же.
FormController.components = { ...FormController.components, StatusBarButtons, Pager };

/** Верхняя шапка формы — прямой ребёнок <form> (не шапка вложенного вида). */
function topHeader(formEl) {
    for (const child of formEl?.children || []) {
        if (child.tagName.toLowerCase() === "header") {
            return child;
        }
    }
    return null;
}

/** Копия шапки, разобранная на кнопки и этап; пустая часть — null. */
function splitHeader(header) {
    const buttons = header.cloneNode(false);
    const status = header.cloneNode(false);
    for (const child of header.children) {
        if (isAlwaysHidden(child.getAttribute("invisible"))) {
            continue;
        }
        const target = isStatusNode(child.tagName, child.classList) ? status : buttons;
        target.append(child.cloneNode(true));
    }
    return {
        buttons: buttons.children.length ? buttons : null,
        status: status.children.length ? status : null,
    };
}

patch(FormController.prototype, {
    setup() {
        // Наследники со своим static components, объявленным до нашего бандла
        // (задача и проект — ProjectTaskFormController, ProjectFormController),
        // не видят StatusBarButtons, добавленный FormController выше: строка
        // кнопок в строке пути падала «Cannot find the definition of component».
        const Ctrl = this.constructor;
        if (Ctrl.components && (!Ctrl.components.StatusBarButtons || !Ctrl.components.Pager)) {
            Ctrl.components = { ...Ctrl.components, StatusBarButtons, Pager };
        }
        super.setup(...arguments);
        this.pmkHeaderButtonsTemplate = null;
        this.pmkHeaderStatusTemplate = null;
        const formEl = this.archInfo.xmlDoc;
        const marked = Boolean(formEl?.classList?.contains(HEADER_UP_CLASS));
        const header =
            marked && !this.env.inDialog && this.display.controlPanel ? topHeader(formEl) : null;
        if (header) {
            const parts = splitHeader(header);
            const templates = {};
            if (parts.buttons) {
                templates.PmkHeaderButtons = parts.buttons;
            }
            if (parts.status) {
                templates.PmkHeaderStatus = parts.status;
            }
            if (Object.keys(templates).length) {
                const compiled = useViewCompiler(this.props.Compiler || FormCompiler, templates, {
                    isSubView: true,
                });
                this.pmkHeaderButtonsTemplate = compiled.PmkHeaderButtons || null;
                this.pmkHeaderStatusTemplate = compiled.PmkHeaderStatus || null;
            }
        }
        // Флаг для листа (compileHeader ниже): шапка сейчас в строке пути.
        // Без шапки наверху — null, и вложенная форма не унаследует флаг
        // внешней.
        const up = Boolean(this.pmkHeaderButtonsTemplate || this.pmkHeaderStatusTemplate);
        // Шапка «вариант А» (Антон 25.10.2026): метка o_pmk_head_a у формы.
        this.pmkHeadA = up && Boolean(formEl.classList.contains(HEAD_A_CLASS));
        // Инлайн-шапка в заголовке документа (09.12.2026): включается на всех
        // формах «варианта А», если у них есть .pmk-doc-top > .oe_title
        // (выключатель при необходимости — класс o_pmk_no_inline_head).
        this.pmkInlineHead =
            this.pmkHeadA && !formEl.classList.contains("o_pmk_no_inline_head");
        this.pmkInlineUid = `pmk_ih_${++pmkInlineSeq}`;
        this.pmkInlineState = useState({ ready: false });
        if (this.pmkInlineHead) {
            useEffect(
                (active) => {
                    const root = this.rootRef?.el;
                    if (!root) {
                        return;
                    }
                    const title = root.querySelector(".pmk-doc-top > .oe_title");
                    if (!active || !title) {
                        root.classList.remove("o_pmk_inline_head_active");
                        if (this.pmkInlineState.ready) {
                            this.pmkInlineState.ready = false;
                        }
                        return;
                    }
                    root.classList.add("o_pmk_inline_head_active");
                    title.classList.add("o_pmk_inline_title");
                    let backSlot = title.querySelector(":scope > .o_pmk_inline_back_slot");
                    if (!backSlot) {
                        backSlot = document.createElement("div");
                        backSlot.className = "o_pmk_inline_back_slot";
                        backSlot.dataset.pmkInlineBack = this.pmkInlineUid;
                        title.prepend(backSlot);
                    }
                    let actionsSlot = title.querySelector(":scope > .o_pmk_inline_actions_slot");
                    if (!actionsSlot) {
                        actionsSlot = document.createElement("div");
                        actionsSlot.className = "o_pmk_inline_actions_slot";
                        actionsSlot.dataset.pmkInlineActions = this.pmkInlineUid;
                        title.append(actionsSlot);
                    }
                    if (!this.pmkInlineState.ready) {
                        this.pmkInlineState.ready = true;
                    }
                    return () => {
                        root.classList.remove("o_pmk_inline_head_active");
                        title.classList.remove("o_pmk_inline_title");
                        backSlot?.remove();
                        actionsSlot?.remove();
                        if (this.pmkInlineState.ready) {
                            this.pmkInlineState.ready = false;
                        }
                    };
                },
                () => [this.pmkInlineHeadOn]
            );
        }
        // Кнопки-счётчики уходят во вкладку «Связи · N» — только если она есть;
        // «Печать» из «⚙» — только если у документа меню «🖶» (Создать / Печать).
        this.pmkFlowTab = Boolean(formEl?.querySelector?.("page[name='pmk_flow']"));
        this.pmkDocMenu = Boolean(header?.querySelector?.("widget[name='pmk_deal_doc_menu']"));
        useSubEnv({
            pmkHeaderUp: up ? () => this.pmkHeaderInPanel() : null,
            pmkHeadA: this.pmkHeadA ? () => this.pmkHeaderInPanel() : null,
        });
    },

    /**
     * «⚙» шапки «вариант А» — без «Печати» (Антон 25.10.2026: «зачем в
     * шестерёнке печать?»): печать у документа — меню «🖶» в строке.
     */
    get cogMenuProps() {
        const props = super.cogMenuProps;
        if (this.pmkHeadA && this.pmkDocMenu && props.items?.print) {
            return { ...props, items: { ...props.items, print: [] } };
        }
        return props;
    },

    /** Шапка «вариант А» сейчас в строке пути (экран от 1200 px). */
    get pmkHeadAOn() {
        return this.pmkHeadA && this.pmkHeaderInPanel();
    },

    /** Инлайн-шапка включена на текущем размере экрана (>= 1200 px). */
    get pmkInlineHeadOn() {
        return this.pmkInlineHead && this.pmkHeaderInPanel();
    },

    /** Инлайн-шапка активна и якоря в .oe_title смонтированы. */
    get pmkInlineHeadActive() {
        return this.pmkInlineHeadOn && Boolean(this.pmkInlineState?.ready);
    },

    /** Display для Layout: скрывает 3-ю строку ControlPanel при активной инлайн-шапке. */
    get pmkLayoutDisplay() {
        return this.pmkInlineHeadActive ? { ...this.display, controlPanel: false } : this.display;
    },

    get pmkInlineBackSelector() {
        return `[data-pmk-inline-back="${this.pmkInlineUid}"]`;
    },

    get pmkInlineActionsSelector() {
        return `[data-pmk-inline-actions="${this.pmkInlineUid}"]`;
    },

    get pmkBackCrumb() {
        const crumbs = this.env.config?.breadcrumbs || [];
        return crumbs.length > 1 ? crumbs[crumbs.length - 2] : null;
    },

    get pmkBackTip() {
        return backTooltip(this.pmkBackCrumb?.name);
    },

    onPmkBackClick() {
        this.pmkBackCrumb?.onSelected?.();
    },

    get pmkInlinePagerProps() {
        if (!this.model?.root || this.model.root.isNew) {
            return null;
        }
        const resIds = this.model.root.resIds || [];
        if (!resIds.length) {
            return null;
        }
        return {
            offset: resIds.indexOf(this.model.root.resId),
            limit: 1,
            total: resIds.length,
            withAccessKey: true,
            onUpdate: ({ offset }) => this.onPagerUpdate({ offset, resIds }),
        };
    },

    /** Счётчики связей — не в шапке: их число во вкладке «Связи · N». */
    get pmkCountersInTab() {
        return this.pmkHeadAOn && this.pmkFlowTab;
    },

    /**
     * Статус у номера документа — выключено (Антон 25.10.2026: «статус сдвинем
     * вправо, чтоб не кучковать 3 кнопки в одном месте»): у варианта А статус
     * справа, перед «⚙ · ↺ · ‹ ›», как у остальных форм.
     */
    get pmkStatusAtTitle() {
        return false;
    },

    /** Шапка рисуется в строке пути: она разобрана и экран от 1200 px. */
    pmkHeaderInPanel() {
        return (
            Boolean(this.pmkHeaderButtonsTemplate || this.pmkHeaderStatusTemplate) &&
            headerUpAt(this.ui.size, SIZES.XL)
        );
    },
});

patch(FormCompiler.prototype, {
    /**
     * Шапка формы с меткой — в листе только когда она не в строке пути.
     * Части шапки для строки пути компилируются отдельно, без формы-предка
     * (el.closest("form") пусто) — им условие не ставится. Своё invisible
     * шапки ядро потом сложит с этим условием (applyInvisible).
     */
    compileHeader(el, params) {
        const compiled = super.compileHeader(...arguments);
        // Вариант А: флаги кнопок для раскладки «главная / Ещё ▾ / в ряду»
        // (StatusBarButtons ниже) — параметрами слотов, как isVisible ядра.
        // Часть строки кнопок (вариант А): «left» — у номера только «Создать ▾ /
        // Печать», «right» — главная и остальные; без части — вся строка.
        const bar = compiled?.querySelector?.("StatusBarButtons");
        if (bar) {
            bar.setAttribute("pmkPart", "__comp__.pmkPart");
        }
        for (const slot of compiled?.querySelectorAll?.("StatusBarButtons > t[t-set-slot]") || []) {
            const node = slot.firstElementChild;
            const isButton = node?.tagName === "ViewButton";
            const isWidget = node?.tagName === "Widget";
            const flags = headButtonFlags(
                isButton ? node.getAttribute("className") : "", isWidget, !isButton && !isWidget);
            slot.setAttribute("pmkPrimary", String(flags.primary));
            slot.setAttribute("pmkMore", String(flags.more));
            slot.setAttribute("pmkKeep", String(flags.keep));
            slot.setAttribute("pmkSkip", String(flags.skip));
            slot.setAttribute("pmkPin", String(flags.pin));
        }
        if (compiled && el.closest?.("form")?.classList.contains(HEADER_UP_CLASS)) {
            compiled.setAttribute(
                "t-if",
                "!(__comp__.env.pmkHeaderUp and __comp__.env.pmkHeaderUp())"
            );
        }
        return compiled;
    },
});

StatusBarButtons.props = { ...StatusBarButtons.props, pmkPart: { type: String, optional: true } };

patch(StatusBarButtons.prototype, {
    /** Вариант А: видимые кнопки — главная, «Ещё ▾» и оставшиеся в ряду. */
    pmkSplitSlots() {
        const slots = this.props.slots || {};
        return splitHeadSlots(
            this.visibleSlotNames.map((name) => ({
                name,
                primary: Boolean(slots[name].pmkPrimary),
                more: Boolean(slots[name].pmkMore),
                keep: Boolean(slots[name].pmkKeep),
                skip: Boolean(slots[name].pmkSkip),
                pin: Boolean(slots[name].pmkPin),
            }))
        );
    },
});

patch(FormStatusIndicator.prototype, {
    get pmkSaveTip() {
        return `Сохранить — ${hotkeyLabel("s", isMacOS())}`;
    },
    get pmkDiscardTip() {
        return `Отменить изменения — ${hotkeyLabel("j", isMacOS())}`;
    },
});

patch(FormCogMenu.prototype, {
    get pmkCogTip() {
        return `Действия — ${hotkeyLabel("u", isMacOS())}`;
    },
});

patch(Pager.prototype, {
    /** Подсказка стрелки: у листалки формы — клавиша и «N из M». */
    pmkTooltip(dir) {
        const { limit, withAccessKey, offset, total } = this.props;
        if (limit === 1 && withAccessKey) {
            return pagerTooltip(dir, offset, total, isMacOS());
        }
        return dir > 0 ? _t("Next") : _t("Previous");
    },
});

patch(Breadcrumbs.prototype, {
    pmkShortCrumb(name) {
        return isShortCrumb(name);
    },
});
