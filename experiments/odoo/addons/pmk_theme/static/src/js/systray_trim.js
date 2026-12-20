/** @odoo-module **/
// Правый верхний угол: убираем то, чем завод не пользуется.
//
// Решение владельца 28.09.2026 (разбор UX, скрин 33): переключатель компаний,
// «Поддержка», «Мой аккаунт Odoo.com», «Shortcuts» и статус «в сети» из угла
// убрать. Они заняли место, из-за которого угол переехал на отдельную строку
// шапки, а пользы ноль.
//
// ⚠️ ПЕРЕКЛЮЧАТЕЛЬ КОМПАНИЙ убран совсем, а не «до второй компании». Компаний
// у завода будет несколько, но с общим складом и сотрудниками — это отдельная
// доработка, переключатель в углу её не решает (Антон, 28.09.2026). В Odoo 19
// он виден и при одной компании (просто неактивный), поэтому прятать условием
// «компаний больше одной» бессмысленно.
//
// Удаляем из реестров, а не прячем стилями: так пункты не рисуются вовсе и
// не ловят горячие клавиши (у переключателя — Shift+U).
//
// Порядок загрузки: модуль зависит от web и mail, поэтому этот файл
// выполняется ПОСЛЕ того, как они зарегистрировали свои пункты.
import { patch } from "@web/core/utils/patch";
import { registry } from "@web/core/registry";

import { Component, xml } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";

class PmkChatsSystray extends Component {
    static template = xml`
        <div class="o_nav_entry pmk-chats-systray">
            <button type="button"
                    class="btn btn-link p-0 border-0 d-flex align-items-center justify-content-center"
                    style="width: 28px; height: 28px;"
                    title="Чаты"
                    aria-label="Чаты"
                    t-on-click="openChats">
                <i class="fa fa-comments-o" style="font-size: 15px;" aria-hidden="true"/>
            </button>
        </div>
    `;
    setup() {
        this.action = useService("action");
    }
    openChats() {
        this.action.doAction(869, { clearBreadcrumbs: true });
    }
}


const systray = registry.category("systray");
systray.add("pmk.chats_systray", { Component: PmkChatsSystray }, { sequence: 2, force: true });
for (const key of ["SwitchCompanyMenu", "mail.messaging_menu", "discuss.CallMenu", "mail.activity_menu"]) {
    if (systray.contains(key)) {
        systray.remove(key);
    }
}

// Иконка часов: прямой переход на «Мои задачи» без выпадашки (Антон, 10.12.2026).
const activityEntry = systray.contains("mail.activity_menu") ? systray.get("mail.activity_menu") : null;
if (activityEntry && activityEntry.Component) {
    patch(activityEntry.Component.prototype, {
        onBeforeOpen() {
            this.openMyActivities();
            queueMicrotask(() => this.dropdown && this.dropdown.close && this.dropdown.close());
        },
    });
}

// support — «Поддержка» (ссылка на odoo.com); shortcuts — «Shortcuts»;
// odoo_account — «Мой аккаунт Odoo.com»; im_status — «Не в сети»/«В сети»
// из модуля mail; separator — черта, которая после этого отделяла бы пустоту.
// Остаются «Настройки» (для админа), «Мои предпочтения», «Установить приложение» и «Выйти».
const userMenu = registry.category("user_menuitems");
for (const key of ["support", "shortcuts", "separator", "odoo_account", "im_status"]) {
    if (userMenu.contains(key)) {
        userMenu.remove(key);
    }
}

userMenu.add(
    "pmk_settings",
    (env) => {
        const apps = (env.services.menu && env.services.menu.getApps && env.services.menu.getApps()) || [];
        const admin = apps.find((a) => a.xmlid === "base.menu_administration");
        if (!admin) {
            return { hide: true };
        }
        return {
            type: "item",
            id: "pmk_settings",
            description: "Настройки",
            callback: () => env.services.menu.selectMenu(admin),
            sequence: 15,
        };
    },
    { force: true }
);
