/** @odoo-module **/
/**
 * Кеш + тихий фоновый прогрев для маленьких справочников Many2one (2026-12-12).
 *
 * Убирает мигание «Загрузка…» при клике на «Металл», «Цвет / покрытие»,
 * «Организация», «Нормативы», «Тариф резки», «Срок оплаты», «Ед. изм.».
 *
 * Безопасность:
 *   • Только белый список маленьких справочников (< 100 записей).
 *     Большие живые модели (Контрагенты, Номенклатура, Сделки, Счета) не кешируются.
 *   • TTL = 5 минут + мгновенный сброс кеша модели при create/write/unlink в этой вкладке.
 */
import { patch } from "@web/core/utils/patch";
import { registry } from "@web/core/registry";
import { ORM } from "@web/core/orm_service";
import { Many2XAutocomplete } from "@web/views/fields/relational_utils";

const TTL_MS = 5 * 60 * 1000;

const CACHED_MODELS = new Set([
    "pmk.dobor.coating",
    "pmk.metal.sheet",
    "pmk.org",
    "pmk.vent.settings",
    "pmk.laser.tariff",
    "pmk.fence.settings",
    "pmk.ebk.settings",
    "pmk.gutter.settings",
    "uom.uom",
    "account.payment.term",
]);

const PREFETCH_SPECS = [
    { model: "pmk.dobor.coating", domain: [] },
    { model: "pmk.metal.sheet", domain: [["sheet_type", "=", "Оцинкованный"]] },
    { model: "pmk.metal.sheet", domain: [["sheet_type", "=", "Гладкий"]] },
    { model: "pmk.org", domain: [] },
    { model: "pmk.vent.settings", domain: [] },
    { model: "pmk.laser.tariff", domain: [] },
    { model: "pmk.fence.settings", domain: [] },
    { model: "pmk.ebk.settings", domain: [] },
    { model: "pmk.gutter.settings", domain: [] },
];

// key -> { ts, records, limit }
const cache = new Map();

function makeKey(model, domain, limit) {
    return `${model}|${JSON.stringify(domain || [])}|${limit}`;
}

function invalidateModel(model) {
    const prefix = `${model}|`;
    for (const k of cache.keys()) {
        if (k.startsWith(prefix)) {
            cache.delete(k);
        }
    }
}

patch(ORM.prototype, {
    async create(model, ...args) {
        if (CACHED_MODELS.has(model)) invalidateModel(model);
        return super.create(model, ...args);
    },
    async write(model, ...args) {
        if (CACHED_MODELS.has(model)) invalidateModel(model);
        return super.write(model, ...args);
    },
    async unlink(model, ...args) {
        if (CACHED_MODELS.has(model)) invalidateModel(model);
        return super.unlink(model, ...args);
    },
});

patch(Many2XAutocomplete.prototype, {
    async search(name) {
        const model = this.props.resModel;
        if (!CACHED_MODELS.has(model) || this.props.preventMemoization) {
            return super.search(name);
        }
        const domain = this.props.getDomain();
        const limit = (this.props.searchLimit || 7) + 1;
        const key = makeKey(model, domain, limit);
        const now = Date.now();
        const entry = cache.get(key);

        if (!name && entry && now - entry.ts < TTL_MS) {
            return entry.records;
        }

        const records = await super.search(name);
        if (!name) {
            cache.set(key, { ts: now, records, limit });
        }
        return records;
    },
});

// Тихий фоновый прогрев через 1.5 сек после старта клиента
registry.category("services").add("pmk_m2o_prefetch", {
    dependencies: ["orm"],
    start(env, { orm }) {
        const limit = 8; // стандартный searchLimit (7) + 1
        setTimeout(() => {
            for (const spec of PREFETCH_SPECS) {
                const key = makeKey(spec.model, spec.domain, limit);
                if (cache.has(key)) continue;
                orm.call(spec.model, "web_name_search", [], {
                    name: "",
                    operator: "ilike",
                    domain: spec.domain,
                    limit,
                    specification: { display_name: {} },
                })
                    .then((records) => {
                        if (Array.isArray(records)) {
                            cache.set(key, { ts: Date.now(), records, limit });
                        }
                    })
                    .catch(() => {});
            }
        }, 1500);
    },
});
