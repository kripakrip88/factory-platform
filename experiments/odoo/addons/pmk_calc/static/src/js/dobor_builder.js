/**
 * Построитель профиля доборного элемента.
 *
 * Перенос редактора с ERPNext. Геометрия перенесена ДОСЛОВНО: по этим
 * развёрткам режут металл, и расхождение в формуле означало бы брак в цеху.
 * Менялась только оболочка — вместо страницы Frappe компонент Odoo, вместо
 * frappe.call запись прямо в поле записи.
 *
 * Модель профиля: start — точка начала, segs — полки [{len, dir}], где len в
 * миллиметрах, dir — направление в градусах. Из них считаются вершины, а из
 * вершин — всё остальное: углы гибов, развёртка, контур.
 *
 * Почему координаты рисуются в «мире», а не сразу в пикселях: полки задаются
 * в миллиметрах и могут быть и 20 мм, и 2000 мм. Чертёж вписывается в холст
 * отдельным шагом (computeFit), поэтому масштаб не протекает в геометрию.
 */

import { registry } from "@web/core/registry";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { useService } from "@web/core/utils/hooks";
import { FloatField, floatField } from "@web/views/fields/float/float_field";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { Component, useRef, useState, onMounted, onPatched, onWillUnmount } from "@odoo/owl";

const SVGNS = "http://www.w3.org/2000/svg";
const GRAB = 14;        // радиус захвата вершины, px
// Наименьшая рамка вписывания, мм. Без неё пустой чертёж (одна точка, рамка
// 1×1) вписывался с масштабом ~340: любой клик по холсту превращался в полку
// короче 5 мм, addPoint её отбрасывал — новая доборка «не рисовалась», точка
// стояла на месте (найдено Антоном 01.10.2026; началось с правки 22.09
// «масштаб без потолка», когда сняли Math.min(1.8, k)). Настоящие профили шире
// 40 мм по обеим сторонам — их вписывание не меняется. То же число в
// models/dobor_report.py (sketch_svg): экран и печать вписывают одинаково.
const MIN_BOX = 40;
const FOLD_GAP = 8;     // условный зазор между слоями эскиза
const HEM_RADIUS = 4.5; // условный радиус завальцовки на эскизе
// Прилипание углов при рисовании, градусы (задача 258, 12.10.2026). Угол между
// соседними полками в пределах SNAP_DEG от кратного 45° становится ровно им,
// почти сложенные полки (больше 170°, как в isFold) — ровно подгибом 180°.
// Мышью ровно не нарисуешь: в ДОБ-18 вышли 91°, 89°, 179° — полки шли с
// перекосом, а подписи «91°» у соседних стенок налезали друг на друга.
const SNAP_DEG = 5;
// Порог свободного вращения: пока курсор ближе ROT_FREE_R к центру ручки,
// это ещё клик, а не «кручу». Радиус, а не пройденный путь, потому что он
// закрывает сразу две беды:
//   1) дрожание руки при клике — это 1-3 px, до 24 px ему далеко (а на
//      планшете палец гуляет заметно сильнее мыши);
//   2) угол вокруг центра ручки у самого центра считается неустойчиво: на
//      8 px от центра сдвиг на один пиксель — это уже ~7°, планку швыряет.
//      На 24 px тот же пиксель даёт ~2.4° — так ей можно управлять.
// Сама ручка 42 px в поперечнике (scss .pmk-dobor__rot), её радиус 21, то есть
// порог — это «палец ушёл с ручки». Внутри порога вращение не применяется.
const ROT_FREE_R = 24;
const VIEW_W = 760;
const DIMENSION_FORMAT = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const dimensionValue = (value) => Math.round(value * 100) / 100;
const VIEW_H = 440;
const LABEL_CLEARANCE = 4;
const LABEL_LEADER_DISTANCE = 30;
// Сначала сдвигаем подпись ближе к детали, затем пробуем дальний вынос.
const LABEL_OFFSETS = [
    [16, 0], [-16, 0], [24, 0], [-24, 0],
    [20, 14], [20, -14], [-20, 14], [-20, -14],
    [34, 0], [-34, 0], [28, 18], [28, -18], [-28, 18], [-28, -18],
    [46, 0], [-46, 0], [46, 26], [46, -26], [-46, 26], [-46, -26],
    [32, 38], [32, -38], [-32, 38], [-32, -38],
    [62, 0], [-62, 0], [62, 42], [62, -42], [-62, 42], [-62, -42],
    [42, 62], [42, -62], [-42, 62], [-42, -62],
    [82, 0], [-82, 0], [82, 54], [82, -54], [-82, 54], [-82, -54],
];
// Шаг ручки вращения, в градусах dir. Минус здесь не опечатка: в verts()
// y = cur.y - len*sin(dir), то есть с ростом dir точка уходит ВВЕРХ по экрану
// (ось Y в SVG направлена вниз). Значит рост dir — это поворот ПРОТИВ часовой
// стрелки, а глиф ⟳ на ручке обещает ПО часовой — отсюда отрицательный шаг.
// В построителе ERPNext та же ручка делала ровно это же (s.dir -= 5).
const ROT_STEP = -5;
// Полоса внизу холста под знак замка. Отдавать её знаку обязательно: без
// резерва контур вписывается во всю высоту, и нижняя полка вместе с подписью
// размера ложится прямо на плашку. Серверный генератор эскиза резервирует
// такую же полосу (dobor_report.LOCK_BAND) — само ПРАВИЛО обязано совпадать,
// иначе на экране и в печати профиль вписан по-разному. Числа при этом разные
// и совпадать не могут: холсты разного размера (здесь 760x440, там 470x300).
// 100 = 68 (от низа холста до центра знака) + 22 (полвысоты плашки) + 10 воздуха.
const LOCK_BAND = 100;
// Цвет слоя краски, когда покрытие у позиции не выбрано. Служебный, а не
// «какой-нибудь металлический»: по нему сразу видно, что цвет НЕ выбран, и
// никто не примет его за покрытие. В серверном эскизе для того же случая свой
// цвет (dobor_report.NO_COATING_STROKE) — совпадать они не обязаны, совпадать
// должны настоящие цвета покрытий.
const PAINT_NO_COATING = "#f08fb0";
// Ниже этой яркости (0-255) цвет на тёмном холсте не читается — см.
// liftForDarkCanvas.
const PAINT_MIN_LUMA = 110;

/**
 * Разбор цвета покрытия. Зеркало серверного normalize_hex.
 *
 * ЕДИНСТВЕННОЕ правило разбора описано и реализовано в models/dobor.py,
 * функция normalize_hex — там же написано, почему оно обязано быть одно.
 * Здесь не второе правило, а его повторение: холст читает справочник
 * покрытий напрямую (иначе не перекрасится до сохранения), а серверный эскиз
 * получает уже нормализованный hex из снимка профиля. Пока правил было два,
 * значение без решётки («b9c2cc») красило печать и НЕ красило холст — тот
 * рисовал служебный «покрытие не выбрано». Правите здесь — правьте и там.
 *
 * Правило: срезать пробелы, дописать решётку если её нет, принять только
 * шесть hex-цифр, всё остальное — null, то есть «цвета нет».
 */
function normalizeHex(value) {
    let text = (value || "").trim();
    if (!text) {
        return null;
    }
    if (!text.startsWith("#")) {
        text = "#" + text;
    }
    return /^#[0-9a-f]{6}$/i.test(text) ? text : null;
}

/**
 * Поднять тёмный цвет покрытия до различимого на тёмном холсте.
 *
 * Холст построителя тёмный, и тёмные покрытия на нём пропадают: у RAL 8017
 * «Шоколад» это #3a2419, яркость 40 из 255 — тонкий пунктир сливается с фоном.
 * Тон сохраняем, подмешивая белый ровно до порога; светлые покрытия (Цинк
 * #b9c2cc, RAL 9003 #f1f0ea) не трогаем вовсе.
 *
 * В печати задача обратная — там лист белый, и цвет наоборот притушается
 * (dobor_report._darken, множитель из ERPNext). Один и тот же цвет, разные
 * фоны: подгонять их под одно число нельзя, иначе одна из сторон ослепнет.
 */
function liftForDarkCanvas(hex) {
    const rgb = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    const luma = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
    if (luma >= PAINT_MIN_LUMA) {
        return hex;
    }
    const t = (PAINT_MIN_LUMA - luma) / (255 - luma);
    return "#" + rgb
        .map((c) => Math.round(c + (255 - c) * t).toString(16).padStart(2, "0"))
        .join("");
}

function segmentHitsBox(a, b, box) {
    let enter = 0, exit = 1;
    for (const [start, end, min, max] of [
        [a.x, b.x, box.left, box.right],
        [a.y, b.y, box.top, box.bottom],
    ]) {
        const delta = end - start;
        if (delta === 0) {
            if (start < min || start > max) {
                return false;
            }
            continue;
        }
        const t1 = (min - start) / delta, t2 = (max - start) / delta;
        enter = Math.max(enter, Math.min(t1, t2));
        exit = Math.min(exit, Math.max(t1, t2));
        if (exit < enter) {
            return false;
        }
    }
    return true;
}

function boxesOverlap(a, b) {
    return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
}

export class DoborBuilder extends Component {
    static template = "pmk_calc.DoborBuilder";
    static props = { ...standardFieldProps };

    setup() {
        this.svgRef = useRef("svg");
        this.wrapRef = useRef("wrap");
        this.editRef = useRef("edit");
        this.rotRef = useRef("rot");
        this.dialog = useService("dialog");

        this.state = useState({
            hemLeft: false, hemRight: false, hemLen: 15,
            lock: false, growEnd: true, paintOn: false,
            developed: 0, bends: 0, flanges: 0,
            dimensions: [], selected: null,
        });

        // Состояние профиля живёт вне реактивности: оно меняется по десять раз
        // за секунду при перетаскивании, и на каждое движение мыши
        // перерисовывать весь компонент незачем — SVG обновляется напрямую.
        this.geom = {
            start: { x: 180, y: 300 },
            segs: [],
            hemLeftDir: 1, hemRightDir: -1,
            paintSide: 1,
        };
        this.view = { k: 1, cx: VIEW_W / 2, cy: VIEW_H / 2, areaH: VIEW_H };
        this.dragIdx = -1;
        this.zoom = 1;
        this.editKind = null;
        this.editIdx = -1;
        // Ключи снимка, которых построитель не знает (их пишет сервер).
        // Заполняется в loadFromField, переносится в saveToField.
        this.snapExtra = {};
        // Состояние свободного вращения: {cx, cy, prev, free} или null.
        // Тоже вне реактивности — меняется на каждое движение указателя.
        this.rot = null;

        onMounted(() => {
            this.loadFromField();
            this.redraw();
        });
        onPatched(() => {
            // Покрытие выбирают НЕ в построителе, а в карточке позиции справа.
            // OWL перерисует шаблон, но SVG мы строим руками, и сам он не
            // обновится — перерисовываем, когда цвет приехал новый. Сравнение
            // с уже нарисованным отсекает все прочие перерисовки формы: их
            // много, а холст тяжёлый.
            if (this.paintDrawn !== this.paintStroke()) {
                this.redraw();
            }
        });
        onWillUnmount(() => this.flushEdit());
    }

    // ── обмен с полем записи ───────────────────────────────────────────────

    loadFromField() {
        let snap = null;
        try {
            snap = JSON.parse(this.props.record.data[this.props.name] || "null");
        } catch {
            snap = null;
        }
        // Снимок несёт ключи, которых построитель не знает: paintHex туда
        // пишет сервер (DoborOrderLine._sync_snapshot_coating), а печатный
        // лист читает из снимка ещё и comment — его клал построитель ERPNext.
        // Держим исходный объект,
        // чтобы saveToField() не стирал чужое — см. там же. Старый формат
        // (голый массив полок) не берём: складывать в него ключи некуда.
        this.snapExtra = snap && !Array.isArray(snap) && typeof snap === "object" ? snap : {};
        if (!snap || !Array.isArray(snap.segs)) {
            return;
        }
        this.geom.start = snap.start || { x: 180, y: 300 };
        this.geom.segs = snap.segs.map((s) => ({ ...s }));
        this.geom.hemLeftDir = snap.hemLeftDir ?? 1;
        this.geom.hemRightDir = snap.hemRightDir ?? -1;
        this.geom.paintSide = snap.paintSide ?? 1;
        this.state.hemLeft = !!snap.hemLeft;
        this.state.hemRight = !!snap.hemRight;
        this.state.hemLen = snap.hemLen ?? 15;
        this.state.lock = !!snap.lock;
        this.state.paintOn = !!snap.paintOn;
    }

    saveToField() {
        const snap = {
            // Чужие ключи снимка — первыми, чтобы свои их перекрывали.
            // Собирать снимок с нуля нельзя: он терял paintHex, сервер в том же
            // write() вписывал цвет обратно — лишняя запись в базу и мигание
            // цвета на холсте, пока запись перечитывается.
            ...this.snapExtra,
            start: { ...this.geom.start },
            segs: this.geom.segs.map((s) => ({ ...s })),
            hemLeft: this.state.hemLeft,
            hemRight: this.state.hemRight,
            hemLeftDir: this.geom.hemLeftDir,
            hemRightDir: this.geom.hemRightDir,
            hemLen: this.state.hemLen,
            lock: this.state.lock,
            paintOn: this.state.paintOn,
            paintSide: this.geom.paintSide,
        };
        this.snapExtra = snap;  // следующее сохранение опять унесёт чужие ключи
        this.props.record.update({ [this.props.name]: JSON.stringify(snap) });
    }

    // ── геометрия (перенесена без изменений) ───────────────────────────────

    verts() {
        const v = [{ ...this.geom.start }];
        let cur = { ...this.geom.start };
        for (const s of this.geom.segs) {
            const r = (s.dir * Math.PI) / 180;
            cur = { x: cur.x + s.len * Math.cos(r), y: cur.y - s.len * Math.sin(r) };
            v.push({ x: cur.x, y: cur.y });
        }
        return v;
    }

    /** Знаковое отклонение направления на гибе i. */
    bendAngle(i) {
        let d = this.geom.segs[i].dir - this.geom.segs[i - 1].dir;
        while (d > 180) d -= 360;
        while (d < -180) d += 360;
        return d;
    }

    /** Угол МЕЖДУ полками, 0..180 — то, что понимает человек. */
    flangeAngle(i) {
        return 180 - Math.abs(this.bendAngle(i));
    }

    /** Задать угол между полками: поворачиваем весь хвост профиля. */
    applyFlangeAngle(i, want) {
        want = Math.max(0, Math.min(180, want));
        const cur = this.bendAngle(i);
        const sign = cur < 0 ? -1 : 1;
        const delta = sign * (180 - want) - cur;
        for (let k = i; k < this.geom.segs.length; k++) {
            this.geom.segs[k].dir += delta;
        }
    }

    /** Подгиб 180°: полки почти сложены. Наша доработка, порог тот же. */
    isFold(s) {
        return s >= 1 && s < this.geom.segs.length && Math.abs(this.bendAngle(s)) > 170;
    }

    /**
     * Куда ложится слой подгиба 180° в вершине s: +1 — влево от входящей полки
     * (против часовой), -1 — вправо. Двойник dobor_report._fold_rot.
     *
     * Знак самого угла не опора: полки подгиба рисуют почти по одной линии, и
     * 179° против 181° — шум руки, а ровно 180° стороны не несёт. Поэтому:
     * подгиб сразу за подгибом — тот же поворот (слой возвращается: двойной
     * кант H-профиля, ДОБ-18); иначе — от стенки наружу, против поворота в
     * предыдущей вершине; опоры нет — как нарисовано. Не так — foldFlip
     * (щелчок по значку подгиба).
     */
    foldRot(s) {
        let rot;
        if (s >= 2 && this.isFold(s - 1)) {
            rot = this.foldRot(s - 1);
        } else if (s >= 2 && Math.abs(this.bendAngle(s - 1)) >= 1) {
            rot = this.bendAngle(s - 1) > 0 ? -1 : 1;
        } else {
            rot = this.bendAngle(s) >= 0 ? 1 : -1;
        }
        return this.geom.segs[s].foldFlip ? -rot : rot;
    }

    /** Прилипание угла поворота (dir новой полки минус dir соседней). */
    snapBend(b) {
        while (b > 180) b -= 360;
        while (b < -180) b += 360;
        if (Math.abs(b) > 170) {
            return 180;
        }
        const near = Math.round(b / 45) * 45;
        return Math.abs(b - near) <= SNAP_DEG ? near : Math.round(b);
    }

    /** Направление полки после прилипания: к соседней полке или, без неё, к осям. */
    snapDir(raw, neighbourDir, neighbourIsNext) {
        if (neighbourDir === undefined) {
            const near = Math.round(raw / 45) * 45;
            return Math.abs(raw - near) <= SNAP_DEG ? near : Math.round(raw);
        }
        return neighbourIsNext
            ? neighbourDir - this.snapBend(neighbourDir - raw)
            : neighbourDir + this.snapBend(raw - neighbourDir);
    }

    computeFit() {
        const v = this.verts();
        if (!v.length) {
            this.view = { k: 1, cx: VIEW_W / 2, cy: VIEW_H / 2, areaH: VIEW_H };
            return;
        }
        let minx = 1e9, miny = 1e9, maxx = -1e9, maxy = -1e9;
        for (const p of v) {
            minx = Math.min(minx, p.x); maxx = Math.max(maxx, p.x);
            miny = Math.min(miny, p.y); maxy = Math.max(maxy, p.y);
        }
        // При включённом замке низ холста занят знаком, и вписывать контур
        // нужно в высоту НАД ним. Условие ровно то же, что на сервере
        // (dobor_report: band = LOCK_BAND if lock else 0) — иначе экран и
        // печать расходятся по вписыванию, как расходились до этой правки.
        const areaH = VIEW_H - (this.state.lock ? LOCK_BAND : 0);
        const bw = Math.max(MIN_BOX, maxx - minx), bh = Math.max(MIN_BOX, maxy - miny), pad = 100;
        let k = Math.min((VIEW_W - pad) / bw, (areaH - pad) / bh);
        // Масштаб ограничен ТОЛЬКО снизу. Раньше здесь стоял ещё и потолок
        // Math.min(1.8, k) — он приехал из построителя ERPNext (metal_calculator,
        // page/dobor_builder/dobor_builder.js, computeFit) без пояснений. Там
        // холст был высотой 440 px во всю страницу, единица viewBox равнялась
        // пикселю, и 1.8 px на миллиметр хватало: профиль 85×61 занимал
        // 153×110 px. Здесь холст живёт в диалоге и вписывается в остаток
        // высоты: на форме владельца (замер 21.09.2026) это 269 px, масштаб
        // экрана 269/440 = 0.61, и тот же профиль сжимался до 93×67 px —
        // подписи размеров не читались. Потолок отменял вписывание для любого
        // профиля мельче ~370×190 мм, то есть почти для всех доборок. Без него
        // 85×61 занимает 334×240 единиц viewBox — весь холст, как и большой
        // профиль. Серверный эскиз (dobor_report.sketch_svg) потолка не имел
        // никогда: экран и печать теперь вписывают контур по одному правилу.
        //
        // Нижний зажим остаётся: k делит в W() (холст → мир) при
        // перетаскивании, и 0.05 не даёт ему уйти в ноль на ошибочно
        // огромной длине (k < 0.05 — это контур шире 13 м).
        k = Math.max(0.05, k) * this.zoom;
        this.view = { k, cx: (minx + maxx) / 2, cy: (miny + maxy) / 2, areaH };
    }

    /** Мир → холст. */
    D(p) {
        return {
            x: VIEW_W / 2 + (p.x - this.view.cx) * this.view.k,
            // По вертикали центр — середина ОСТАВШЕЙСЯ площади, а не всего
            // холста: иначе резерв под замок съедался бы поровну сверху и
            // снизу и знак снова оказался бы под контуром. Так же в
            // dobor_report (там центрируют по area_h / 2).
            y: this.view.areaH / 2 + (p.y - this.view.cy) * this.view.k,
        };
    }

    /** Холст → мир: обратное преобразование, нужно при перетаскивании. */
    W(p) {
        return {
            x: this.view.cx + (p.x - VIEW_W / 2) / this.view.k,
            y: this.view.cy + (p.y - this.view.areaH / 2) / this.view.k,
        };
    }

    svgPoint(ev) {
        const svg = this.svgRef.el;
        const pt = svg.createSVGPoint();
        pt.x = ev.clientX;
        pt.y = ev.clientY;
        const ctm = svg.getScreenCTM();
        if (!ctm) {
            return { x: 0, y: 0 };
        }
        const inv = pt.matrixTransform(ctm.inverse());
        return { x: inv.x, y: inv.y };
    }

    // ── расчёт для панели результатов ──────────────────────────────────────

    recompute() {
        const segs = this.geom.segs;
        const flangeSum = segs.reduce((a, s) => a + (s.len || 0), 0);
        const hemCount = (this.state.hemLeft ? 1 : 0) + (this.state.hemRight ? 1 : 0);
        this.state.developed = Math.round((flangeSum + hemCount * this.state.hemLen) * 100) / 100;
        // Завальцовка — это подгиб 180°, то есть тоже гиб: на П-образном
        // профиле из трёх полок выходит 4 гиба, два угла и две завальцовки.
        this.state.bends = Math.max(0, segs.length - 1) + hemCount + (this.state.lock ? 2 : 0);
        this.state.flanges = segs.length;
        if (this.dragIdx < 0) {
            const dimensions = segs.flatMap((seg, index) => {
                const length = { key: `len-${index}`, kind: "len", index, value: dimensionValue(seg.len) };
                if (!index) {
                    return [length];
                }
                return [{
                    key: `bend-${index}`, kind: "bend", index,
                    value: dimensionValue(this.flangeAngle(index)),
                }, length];
            });
            const previous = this.state.dimensions;
            if (previous.length !== dimensions.length ||
                dimensions.some((row, i) => row.value !== previous[i].value)) {
                this.state.dimensions = dimensions;
            }
        }
    }

    get hemWarning() {
        const rows = this.state.dimensions;
        if (!rows.length) {
            return "";
        }
        const edges = [
            [this.state.hemLeft, "слева", rows[0].value],
            [this.state.hemRight, "справа", rows[rows.length - 1].value],
        ];
        return edges.filter(([enabled, , length]) => enabled && this.state.hemLen > length)
            .map(([, side, length]) =>
                `${side} ${DIMENSION_FORMAT.format(this.state.hemLen)} мм при полке ${DIMENSION_FORMAT.format(length)} мм`)
            .join("; ");
    }

    // ── рисование ──────────────────────────────────────────────────────────

    /**
     * Цвет слоя краски — цвет выбранного покрытия.
     *
     * Hex берём из записи (coating_hex → coating_id.hex_color), а не из снимка
     * профиля: покрытие меняют в колонке справа, и холст должен перекраситься
     * сразу, не дожидаясь сохранения. В снимок тот же цвет вписывает сервер
     * (DoborOrderLine._sync_snapshot_coating) — так у ключа один писатель, а
     * печатный лист и список рисуют ровно то, что было выбрано.
     *
     * Формат разбираем общей функцией normalizeHex — справочник покрытий
     * открыт на правку, и в поле цвета может оказаться что угодно, но принять
     * или отвергнуть значение холст и печать обязаны ОДИНАКОВО.
     */
    paintStroke() {
        const hex = normalizeHex(this.props.record.data.coating_hex);
        if (!hex) {
            return PAINT_NO_COATING;
        }
        return liftForDarkCanvas(hex);
    }

    mk(tag, attrs) {
        const el = document.createElementNS(SVGNS, tag);
        for (const k in attrs) {
            el.setAttribute(k, attrs[k]);
        }
        return el;
    }

    drawLabels(svg, labels, strokes, obstacles) {
        if (!labels.length) {
            return;
        }
        const leaders = this.mk("g", {
            "pointer-events": "none", stroke: "var(--pmk-dobor-muted)",
            "stroke-width": 1, opacity: 0.64,
        });
        const textLayer = this.mk("g", { visibility: "hidden" });
        svg.appendChild(leaders);
        svg.appendChild(textLayer);
        for (const { element } of labels) {
            textLayer.appendChild(element);
        }
        // Сначала измеряем весь текст, затем двигаем его. Это учитывает
        // реальный шрифт, запятую, «мм», знак градуса и обводку.
        const boxes = labels.map(({ element }) => element.getBBox());
        const placed = [];
        const leaderSegments = [];
        for (let i = 0; i < labels.length; i++) {
            const { element, anchor, direction } = labels[i];
            const { x, y, width, height } = boxes[i];
            const centerX = x + width / 2, centerY = y + height / 2;
            let placement;
            for (const [away, along] of LABEL_OFFSETS) {
                const cx = anchor.x + direction.x * away - direction.y * along;
                const cy = anchor.y + direction.y * away + direction.x * along;
                const box = {
                    left: cx - width / 2 - LABEL_CLEARANCE, right: cx + width / 2 + LABEL_CLEARANCE,
                    top: cy - height / 2 - LABEL_CLEARANCE, bottom: cy + height / 2 + LABEL_CLEARANCE,
                };
                const outOfView = box.left < 4 || box.right > VIEW_W - 4
                    || box.top < 4 || box.bottom > this.view.areaH - 4;
                if (outOfView || obstacles.some((other) => boxesOverlap(box, other))
                    || placed.some((other) => boxesOverlap(box, other))
                    || strokes.some(([a, b]) => segmentHitsBox(a, b, box))
                    || leaderSegments.some(([a, b]) => segmentHitsBox(a, b, box))) {
                    continue;
                }
                const end = {
                    x: Math.max(box.left, Math.min(anchor.x, box.right)),
                    y: Math.max(box.top, Math.min(anchor.y, box.bottom)),
                };
                const showLeader = Math.abs(along) >= 14 || Math.abs(away) >= LABEL_LEADER_DISTANCE;
                if (showLeader && placed.some((other) => segmentHitsBox(anchor, end, other))) {
                    continue;
                }
                placement = { box, cx, cy, end, showLeader };
                break;
            }
            if (!placement) {
                // В тесном месте размер доступен в панели «Полки и гибы».
                element.remove();
                continue;
            }
            const { box, cx, cy, end, showLeader } = placement;
            element.setAttribute("x", cx - centerX);
            element.setAttribute("y", cy - centerY);
            placed.push(box);
            if (showLeader) {
                leaderSegments.push([anchor, end]);
                leaders.appendChild(this.mk("line", { x1: anchor.x, y1: anchor.y, x2: end.x, y2: end.y }));
            }
        }
        textLayer.removeAttribute("visibility");
    }

    redraw() {
        const svg = this.svgRef.el;
        if (!svg) {
            return;
        }
        if (this.dragIdx < 0) {
            this.computeFit();
        }
        while (svg.firstChild) {
            svg.removeChild(svg.firstChild);
        }

        const segs = this.geom.segs;
        const v = this.verts().map((p) => this.D(p));
        const INK = "var(--pmk-dobor-ink)";
        const ACCENT = "var(--pmk-dobor-accent)";
        const ANGLE = "var(--pmk-dobor-angle)";
        // Считаем цвет краски всегда, даже когда слой выключен: по нему
        // onPatched понимает, что покрытие сменили и холст пора перерисовать.
        const paint = this.paintStroke();
        this.paintDrawn = paint;

        const lengthLabels = [], bendLabels = [], hemLabels = [], strokes = [], obstacles = [];
        const reserveBox = (points, pad) => {
            const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
            obstacles.push({
                left: Math.min(...xs) - pad, right: Math.max(...xs) + pad,
                top: Math.min(...ys) - pad, bottom: Math.max(...ys) + pad,
            });
        };
        const label = (value, attrs, anchor, direction) => {
            const element = this.mk("text", { "text-anchor": "middle", "font-weight": "700", ...attrs });
            element.textContent = value;
            return { element, anchor, direction };
        };

        const drawn = [];
        const grips = [v[0]];
        if (v.length >= 2) {
            const unitv = (a, b) => {
                const dx = b.x - a.x, dy = b.y - a.y, l = Math.hypot(dx, dy) || 1;
                return { x: dx / l, y: dy / l };
            };

            // Слой краски: пунктир, отведённый по нормали в сторону покрытия.
            // Рисуем ДО контура, чтобы линия профиля осталась главной.
            if (this.state.paintOn) {
                const off = v.map((p, i) => {
                    let nx = 0, ny = 0;
                    if (i < v.length - 1) {
                        const d = unitv(p, v[i + 1]); nx += -d.y; ny += d.x;
                    }
                    if (i > 0) {
                        const d = unitv(v[i - 1], p); nx += -d.y; ny += d.x;
                    }
                    const l = Math.hypot(nx, ny) || 1;
                    return { x: p.x + (nx / l) * 6 * this.geom.paintSide, y: p.y + (ny / l) * 6 * this.geom.paintSide };
                });
                for (let i = 1; i < off.length; i++) {
                    strokes.push([off[i - 1], off[i]]);
                }
                svg.appendChild(this.mk("polyline", {
                    points: off.map(({ x, y }) => `${x},${y}`).join(" "), fill: "none", stroke: paint,
                    "stroke-width": "1.8", "stroke-dasharray": "4 3", "stroke-linejoin": "round",
                }));
            }

            // Контур. У подгиба 180° рисуется параллельная линия с разворотом,
            // а смещение НАКОПИТЕЛЬНОЕ — иначе при нескольких подгибах подряд
            // полки накладываются друг на друга и пропадают.
            let shift = { x: 0, y: 0 };
            let selectedLine = null;
            let d = `M ${v[0].x} ${v[0].y}`;
            for (let s = 0; s < segs.length; s++) {
                if (this.isFold(s)) {
                    const a = { x: v[s].x + shift.x, y: v[s].y + shift.y };
                    // Слой — влево/вправо от входящей полки (ось Y вниз: «влево» =
                    // (u.y, -u.x)). До задачи 258 знак был перевёрнут: при повороте
                    // против часовой слой уходил внутрь профиля через стенку.
                    const uin = unitv(v[s - 1], v[s]);
                    const rot = this.foldRot(s);
                    // Если крайняя полка подогнута, её завальцовке может
                    // понадобиться место между слоями. Разводим линии только на эскизе.
                    const edges = Number(s === 1 && this.state.hemLeft)
                        + Number(s === segs.length - 1 && this.state.hemRight);
                    const gap = FOLD_GAP + edges * 2 * HEM_RADIUS;
                    shift = { x: shift.x + uin.y * rot * gap, y: shift.y - uin.x * rot * gap };
                    const aOff = { x: v[s].x + shift.x, y: v[s].y + shift.y };
                    const cross = (aOff.x - a.x) * uin.y - (aOff.y - a.y) * uin.x;
                    const sweep = cross > 0 ? 0 : 1;
                    d += ` A ${gap / 2} ${gap / 2} 0 0 ${sweep} ${aOff.x} ${aOff.y}`;
                    reserveBox([a, aOff, {
                        x: (a.x + aOff.x + uin.x * gap) / 2,
                        y: (a.y + aOff.y + uin.y * gap) / 2,
                    }], 2);
                }
                const a = { x: v[s].x + shift.x, y: v[s].y + shift.y };
                const b = { x: v[s + 1].x + shift.x, y: v[s + 1].y + shift.y };
                drawn.push([a, b]);
                strokes.push([a, b]);
                grips.push(b);
                d += ` L ${b.x} ${b.y}`;
                if (this.state.selected === `len-${s}`) {
                    selectedLine = { x1: a.x, y1: a.y, x2: b.x, y2: b.y };
                }
            }
            svg.appendChild(this.mk("path", {
                d, fill: "none", stroke: INK, "stroke-width": "3.2",
                "stroke-linejoin": "round", "stroke-linecap": "round",
            }));

            if (selectedLine) {
                svg.appendChild(this.mk("line", {
                    ...selectedLine, stroke: ACCENT, "stroke-width": "5", "stroke-linecap": "round",
                    "pointer-events": "none",
                }));
            }

            // Значок у каждого подгиба 180°: щелчок кладёт слой на другую
            // сторону (foldFlip). Сторону построитель выводит сам (foldRot), но
            // бывает и иначе — S-образный кант вместо возврата слоя.
            for (let s = 1; s < segs.length; s++) {
                if (!this.isFold(s)) { continue; }
                const uin = unitv(v[s - 1], v[s]);
                const cx = grips[s].x + uin.x * 20, cy = grips[s].y + uin.y * 20;
                reserveBox([{ x: cx, y: cy }], 10);
                const g = this.mk("g", { class: "pmk-dobor-fold", "data-idx": s, cursor: "pointer" });
                const title = this.mk("title", {});
                title.textContent = "Подгиб на другую сторону";
                g.appendChild(title);
                g.appendChild(this.mk("circle", { cx, cy, r: 9, fill: "#2a3140", stroke: "#8ab4f8", "stroke-width": "1.2" }));
                const t = this.mk("text", {
                    x: cx, y: cy + 4, "text-anchor": "middle", "font-size": "11",
                    "font-weight": "700", fill: "#8ab4f8",
                });
                t.textContent = "⇅";
                g.appendChild(t);
                svg.appendChild(g);
            }

            // Край и направление берём с одной нарисованной полки.
            // Номинальные координаты не учитывают зазоры подогнутых слоёв.
            const drawHem = (edge, inner, flip) => {
                const u = unitv(edge, inner);
                const nx = -u.y * flip, ny = u.x * flip;
                const length = Math.min(16, Math.hypot(inner.x - edge.x, inner.y - edge.y) * 0.65);
                const sx = edge.x, sy = edge.y;
                const bx = sx + nx * 2 * HEM_RADIUS, by = sy + ny * 2 * HEM_RADIUS;
                const ex = bx + u.x * length, ey = by + u.y * length, k = (HEM_RADIUS * 4) / 3;
                const startControl = { x: sx - u.x * k, y: sy - u.y * k };
                const endControl = { x: bx - u.x * k, y: by - u.y * k };
                reserveBox([edge, startControl, endControl, { x: bx, y: by }], 2);
                strokes.push([{ x: bx, y: by }, { x: ex, y: ey }]);
                svg.appendChild(this.mk("path", {
                    d: `M ${sx} ${sy} C ${startControl.x} ${startControl.y} ${endControl.x} ${endControl.y} ${bx} ${by} L ${ex} ${ey}`,
                    fill: "none", stroke: INK, "stroke-width": "3.2",
                    "stroke-linecap": "round", "stroke-linejoin": "round",
                }));
                hemLabels.push(label(`завальц. ${DIMENSION_FORMAT.format(this.state.hemLen)} мм`, {
                    "font-size": "10", fill: "var(--pmk-dobor-muted)", class: "pmk-dobor-hem-label",
                }, { x: (bx + ex) / 2, y: (by + ey) / 2 }, { x: nx, y: ny }));
            };
            if (this.state.hemLeft) {
                const [edge, inner] = drawn[0];
                drawHem(edge, inner, this.geom.hemLeftDir);
            }
            if (this.state.hemRight) {
                const [inner, edge] = drawn[drawn.length - 1];
                drawHem(edge, inner, this.geom.hemRightDir);
            }

            // Замок — знак в фиксированной зоне снизу по центру, как в ERPNext:
            // на самом контуре его не нарисовать, это способ соединения планок,
            // а не элемент сечения.
            if (this.state.lock && segs.length >= 1) {
                const cx = VIEW_W / 2, cy = VIEW_H - 68;
                svg.appendChild(this.mk("rect", {
                    x: cx - 26, y: cy - 22, width: 52, height: 44, rx: 9,
                    fill: "#ffffff", stroke: "#1a1f29", "stroke-width": "1.4",
                }));
                const g = this.mk("g", {
                    transform: `translate(${cx},${cy}) scale(0.95)`,
                    stroke: "#111", "stroke-width": "2.4",
                    "stroke-linecap": "round", "stroke-linejoin": "round", fill: "none",
                });
                for (const d of ["M -20 7 L -8 -3", "M 20 7 L 8 -3",
                                 "M -3 0 l 3 5", "M 1 -1 l 3 5", "M 5 -2 l 2 5"]) {
                    g.appendChild(this.mk("path", { d }));
                }
                g.appendChild(this.mk("path", { d: "M -8 -3 Q -1 2 3 -1 Q 7 -4 9 -2", "stroke-width": "2.8" }));
                svg.appendChild(g);
                const lt = this.mk("text", {
                    x: cx, y: cy + 34, "text-anchor": "middle",
                    "font-size": "9", "font-weight": "700", fill: "#e6ebf2",
                });
                lt.textContent = "ЗАМОК";
                svg.appendChild(lt);
            }
        }

        // Подписи длин — по ним же и правят размер.
        const center = v.reduce((sum, point) => ({
            x: sum.x + point.x / v.length,
            y: sum.y + point.y / v.length,
        }), { x: 0, y: 0 });
        for (let i = 0; i < segs.length; i++) {
            const [a, b] = drawn[i];
            const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
            let nx = -(b.y - a.y), ny = b.x - a.x;
            const nl = Math.hypot(nx, ny) || 1;
            nx /= nl; ny /= nl;
            const side = (center.x - mx) * nx + (center.y - my) * ny > 0 ? -1 : 1;
            lengthLabels.push(label(DIMENSION_FORMAT.format(segs[i].len) + " мм", {
                "font-size": "13", fill: ACCENT,
                class: "pmk-dobor-len", "data-idx": i,
            }, { x: mx, y: my }, { x: nx * side, y: ny * side }));
        }

        // Углы между полками. Подпись выносится НАРУЖУ ПО БИССЕКТРИСЕ, иначе
        // она ложится прямо на линию профиля и мешает читать чертёж — в
        // ERPNext это решено так же.
        for (let i = 1; i < segs.length; i++) {
            const ba = Math.abs(this.bendAngle(i));
            // На подгибе 180° угла нет — там метка подгиба, а не градусы.
            if (ba < 1 || ba > 170) {
                continue;
            }
            const [a, p] = drawn[i - 1], [, b] = drawn[i];

            // Единичные векторы от вершины к соседям.
            let t1x = a.x - p.x, t1y = a.y - p.y;
            const l1 = Math.hypot(t1x, t1y) || 1;
            t1x /= l1; t1y /= l1;
            let t2x = b.x - p.x, t2y = b.y - p.y;
            const l2 = Math.hypot(t2x, t2y) || 1;
            t2x /= l2; t2y /= l2;

            // Внутренняя биссектриса, взятая с минусом — то есть наружу.
            let bx = t1x + t2x, by = t1y + t2y;
            const bl = Math.hypot(bx, by);
            let ox, oy;
            if (bl < 0.15) {
                // Почти развёрнутый угол: биссектриса вырождается, уходим по нормали.
                ox = -t2y; oy = t2x;
            } else {
                ox = -bx / bl; oy = -by / bl;
            }

            const radius = this.state.selected === `bend-${i}` ? 15 : 10;
            reserveBox([p], radius);
            svg.appendChild(this.mk("circle", {
                cx: p.x, cy: p.y, r: radius,
                fill: ANGLE, opacity: this.state.selected === `bend-${i}` ? 0.4 : 0.16,
            }));
            bendLabels.push(label(DIMENSION_FORMAT.format(this.flangeAngle(i)) + "°", {
                "font-size": "12", fill: ANGLE,
                class: "pmk-dobor-bend", "data-idx": i,
            }, p, { x: ox, y: oy }));
        }

        // Показываем ручку на линии, а сдвиг эскиза сохраняем отдельно от размеров.
        this.grips = grips;
        grips.forEach((p) => reserveBox([p], 6));
        // Сначала углы: их сложнее сопоставить с гибом при длинном выносе.
        this.drawLabels(svg, [...bendLabels, ...lengthLabels, ...hemLabels], strokes, obstacles);
        grips.forEach((p, i) => {
            svg.appendChild(this.mk("circle", {
                cx: p.x, cy: p.y, r: 5, fill: "var(--pmk-dobor-paper)", stroke: ACCENT,
                "stroke-width": "2", class: "pmk-dobor-vert", "data-idx": i,
            }));
        });

        this.recompute();
    }

    // ── взаимодействие ─────────────────────────────────────────────────────

    nearestVertex(pv) {
        let best = -1, bd = GRAB;
        this.grips.forEach((q, i) => {
            const dist = Math.hypot(q.x - pv.x, q.y - pv.y);
            if (dist < bd) { bd = dist; best = i; }
        });
        return best;
    }

    onCanvasPointerDown(ev) {
        this.flushEdit();
        const p = this.svgPoint(ev);

        const lenLabel = ev.target.closest?.(".pmk-dobor-len");
        if (lenLabel) {
            this.openEdit("len", +lenLabel.dataset.idx, ev);
            return;
        }
        const bendLabel = ev.target.closest?.(".pmk-dobor-bend");
        if (bendLabel) {
            this.openEdit("bend", +bendLabel.dataset.idx, ev);
            return;
        }
        const foldMark = ev.target.closest?.(".pmk-dobor-fold");
        if (foldMark) {
            const seg = this.geom.segs[+foldMark.dataset.idx];
            seg.foldFlip = !seg.foldFlip;
            this.redraw();
            this.saveToField();
            return;
        }

        const idx = this.nearestVertex(p);
        if (idx >= 0) {
            this.dragIdx = idx;
            const nominal = this.D(this.verts()[idx]);
            this.dragOffset = { x: this.grips[idx].x - nominal.x, y: this.grips[idx].y - nominal.y };
            // Захват ставим на САМ ХОЛСТ, а не на кружок вершины (ev.target).
            // Кружок живёт до первого же движения: redraw() стирает всё
            // содержимое svg и рисует заново, элемент с захватом исчезает, и
            // браузер захват снимает. Дальше палец или мышь уходят за край
            // холста — «отпустил» не приходит никуда, dragIdx остаётся
            // взведённым, полка продолжает тянуться за курсором БЕЗ нажатия,
            // а вписывание при взведённом dragIdx намеренно пропускается
            // (см. redraw). Снаружи это выглядит как «полка уехала за окно и
            // с ней ничего не сделаешь». Холст не пересоздаётся никогда,
            // поэтому захват на нём переживает любую перерисовку.
            this.svgRef.el?.setPointerCapture?.(ev.pointerId);
            return;
        }
        this.addPoint(this.W(p));
    }

    onCanvasPointerMove(ev) {
        if (this.dragIdx < 0) {
            return;
        }
        // Страховка от залипшего перетаскивания. Если кнопка уже не нажата
        // (buttons === 0), а мы всё ещё «тащим» — значит «отпустил» до нас не
        // доехало: отпустили за пределами холста, окно потеряло фокус, жест
        // отменила система. Без этой проверки полка молча ходит за курсором и
        // не вписывается обратно, потому что вписывание при взведённом dragIdx
        // пропускается. Захват на холсте (см. onCanvasPointerDown) закрывает
        // главный случай, но не все — этот выход закрывает остальные.
        if (ev.buttons === 0) {
            this.onCanvasPointerUp();
            return;
        }
        const point = this.svgPoint(ev);
        const w = this.W({ x: point.x - this.dragOffset.x, y: point.y - this.dragOffset.y });
        const segs = this.geom.segs;
        const i = this.dragIdx;

        if (i === 0) {
            // Тянем начало: двигаем точку старта, первая полка пересчитывается.
            this.geom.start = { x: w.x, y: w.y };
            if (segs.length) {
                const v = this.verts();
                const dx = v[1].x - w.x, dy = -(v[1].y - w.y);
                segs[0].len = Math.max(1, Math.round(Math.hypot(dx, dy)));
                segs[0].dir = this.snapDir((Math.atan2(dy, dx) * 180) / Math.PI, segs[1]?.dir, true);
            }
        } else {
            const v = this.verts();
            const prev = v[i - 1];
            const dx = w.x - prev.x, dy = -(w.y - prev.y);
            segs[i - 1].len = Math.max(1, Math.round(Math.hypot(dx, dy)));
            segs[i - 1].dir = this.snapDir((Math.atan2(dy, dx) * 180) / Math.PI, segs[i - 2]?.dir, false);
        }
        this.redraw();
    }

    onCanvasPointerUp(ev) {
        if (this.dragIdx >= 0) {
            this.dragIdx = -1;
            // Отпускаем захват явно. Браузер снял бы его и сам, но тогда
            // прилетит lostpointercapture и зайдёт сюда второй раз — лишняя
            // перерисовка и лишняя запись в поле. Здесь dragIdx уже сброшен,
            // поэтому повторный заход просто ничего не сделает.
            const svg = this.svgRef.el;
            if (svg && ev?.pointerId !== undefined && svg.hasPointerCapture?.(ev.pointerId)) {
                // Проверка обязательна: releasePointerCapture на незахваченном
                // указателе бросает NotFoundError, а сюда приходят и события
                // без захвата (pointerleave, наша страховка по buttons === 0).
                svg.releasePointerCapture(ev.pointerId);
            }
            // Вписывание считается именно здесь: пока тащат, оно намеренно
            // пропускается, чтобы чертёж не дёргался под рукой.
            this.redraw();
            this.saveToField();
        }
    }

    addPoint(p) {
        const v = this.verts();
        const segs = this.geom.segs;
        if (this.state.growEnd) {
            const last = v[v.length - 1];
            const dx = p.x - last.x, dy = -(p.y - last.y);
            const len = Math.round(Math.hypot(dx, dy));
            if (len < 5) { return; }
            const prev = segs[segs.length - 1];
            segs.push({ len, dir: this.snapDir((Math.atan2(dy, dx) * 180) / Math.PI, prev?.dir, false) });
        } else {
            const first = v[0];
            const dx = first.x - p.x, dy = -(first.y - p.y);
            const len = Math.round(Math.hypot(dx, dy));
            if (len < 5) { return; }
            this.geom.start = { x: p.x, y: p.y };
            segs.unshift({ len, dir: this.snapDir((Math.atan2(dy, dx) * 180) / Math.PI, segs[0]?.dir, true) });
        }
        this.redraw();
        this.saveToField();
    }

    addFlange() {
        const points = this.verts();
        const segs = this.geom.segs;
        const atEnd = this.state.growEnd;
        const end = atEnd ? points[points.length - 1] : points[0];
        const neighbour = atEnd ? segs[segs.length - 1] : segs[0];
        const dir = neighbour ? neighbour.dir + (atEnd ? -90 : 90) : 0;
        const sign = atEnd ? 1 : -1;
        const rad = dir * Math.PI / 180;
        this.state.selected = `len-${atEnd ? segs.length : 0}`;
        this.addPoint({ x: end.x + sign * 50 * Math.cos(rad), y: end.y - sign * 50 * Math.sin(rad) });
    }

    changeZoom(step) {
        this.zoom = step ? Math.min(2, Math.max(0.75, this.zoom + step)) : 1;
        this.redraw();
    }

    selectDimension(kind, index) {
        const key = `${kind}-${index}`;
        if (this.state.selected !== key) {
            this.state.selected = key;
            this.redraw();
        }
    }

    setDimension(kind, index, value) {
        if (!Number.isFinite(value) || !this.geom.segs[index]) {
            return;
        }
        if (kind === "len") {
            this.geom.segs[index].len = Math.max(1, value);
        } else {
            this.applyFlangeAngle(index, value);
        }
        this.redraw();
        this.saveToField();
    }

    onDimensionChange(row, ev) {
        this.setDimension(row.kind, row.index, ev.target.valueAsNumber);
        ev.target.value = dimensionValue(row.kind === "len" ?
            this.geom.segs[row.index].len : this.flangeAngle(row.index));
    }

    onDimensionKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            ev.target.blur();
        }
    }

    openEdit(kind, idx, ev) {
        const input = this.editRef.el;
        const wrap = this.wrapRef.el;
        if (!input || !wrap) { return; }
        const r = wrap.getBoundingClientRect();
        this.editKind = kind;
        this.editIdx = idx;
        this.selectDimension(kind, idx);
        input.value = dimensionValue(kind === "len" ? this.geom.segs[idx].len : this.flangeAngle(idx));
        input.style.left = (ev.clientX - r.left - 31) + "px";
        input.style.top = (ev.clientY - r.top - 12) + "px";
        input.style.display = "block";
        setTimeout(() => { input.focus(); input.select(); }, 0);
    }

    flushEdit() {
        const input = this.editRef.el;
        if (this.editKind == null || !input) { return; }
        const kind = this.editKind;
        const index = this.editIdx;
        const value = input.valueAsNumber;
        this.editKind = null;
        input.style.display = "none";
        this.setDimension(kind, index, value);
    }

    onEditKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.flushEdit();
        }
        if (ev.key === "Escape") {
            this.editRef.el.style.display = "none";
            this.editKind = null;
        }
    }

    // ── команды панели ─────────────────────────────────────────────────────

    undo() {
        if (!this.geom.segs.length) { return; }
        if (this.state.growEnd) {
            this.geom.segs.pop();
        } else {
            this.geom.start = this.verts()[1];
            this.geom.segs.shift();
        }
        this.state.selected = null;
        this.redraw();
        this.saveToField();
    }

    confirmClear() {
        this.dialog.add(ConfirmationDialog, {
            title: "Очистить эскиз?",
            body: "Из эскиза будут удалены все полки и гибы.",
            confirmLabel: "Очистить",
            confirm: () => this.clearAll(),
            cancel: () => {},
        });
    }

    clearAll() {
        this.state.selected = null;
        this.zoom = 1;
        this.geom.segs = [];
        this.geom.start = { x: 180, y: 300 };
        this.redraw();
        this.saveToField();
    }

    /** Зеркало: вместе с профилем разворачиваются завальцовка и сторона окраски. */
    mirror() {
        for (const s of this.geom.segs) { s.dir = -s.dir; }
        this.geom.hemLeftDir *= -1;
        this.geom.hemRightDir *= -1;
        this.geom.paintSide *= -1;
        this.redraw();
        this.saveToField();
    }

    rotate(deg) {
        for (const s of this.geom.segs) { s.dir += deg; }
        this.redraw();
        this.saveToField();
    }

    // ── вращение ──────────────────────────────────────────────────────────
    //
    // Ручка одна и работает как верньер приёмника: зажал и повёл вокруг неё —
    // планка идёт за курсором на произвольный угол, отпустил не сдвинувшись —
    // шаг ROT_STEP. Так было в построителе ERPNext, и владелец крутит эскиз
    // именно так, когда ему нужен угол «на глаз», а не кратный пяти.
    //
    // Отдельных кнопок «влево/вправо» нет намеренно: при переносе их завели, и
    // обе показывали стрелку в сторону, ПРОТИВОПОЛОЖНУЮ реальному повороту (см.
    // ROT_STEP), а клик по ручке повторял одну из них. Кнопка, которая крутит
    // не туда, куда нарисована, хуже отсутствующей кнопки.
    //
    // Указатель захватывается (setPointerCapture), поэтому вести можно куда
    // угодно — хоть за пределы окна: события всё равно придут ручке.

    /** Угол курсора относительно центра ручки, в градусах экрана. */
    rotAngle(ev) {
        return (Math.atan2(ev.clientY - this.rot.cy, ev.clientX - this.rot.cx) * 180) / Math.PI;
    }

    startRotate(ev) {
        if (!this.geom.segs.length) { return; }
        // Без preventDefault браузер начинает своё: выделение текста мышью и
        // подтаскивание страницы пальцем (прокрутку глушит ещё touch-action
        // на самой ручке, но одного CSS мало — ниже есть и pointercancel).
        ev.preventDefault();
        const el = this.rotRef.el;
        const r = el.getBoundingClientRect();
        this.rot = {
            cx: r.left + r.width / 2,
            cy: r.top + r.height / 2,
            prev: null,   // базовый угол; ставится в момент выхода за порог
            free: false,  // было ли настоящее вращение (тогда клик не считаем)
        };
        el.setPointerCapture?.(ev.pointerId);
    }

    onRotateMove(ev) {
        if (!this.rot) { return; }
        const dx = ev.clientX - this.rot.cx, dy = ev.clientY - this.rot.cy;
        if (Math.hypot(dx, dy) < ROT_FREE_R) {
            // Вернулись к центру — сбрасываем базу, чтобы при следующем выходе
            // за порог планка не прыгнула на угол, «накопленный» в мёртвой зоне.
            this.rot.prev = null;
            return;
        }
        const a = this.rotAngle(ev);
        if (this.rot.prev === null) {
            this.rot.prev = a;
            this.rot.free = true;
            return;
        }
        let d = a - this.rot.prev;
        // Через ±180° разность скачет на 360°: без нормализации один пиксель
        // движения обернулся бы полным оборотом в dir. Геометрию это не
        // испортило бы (синус с косинусом периодичны), но в снимке профиля
        // копились бы числа вида 3700°, а их потом читать людям.
        while (d > 180) { d -= 360; }
        while (d < -180) { d += 360; }
        this.rot.prev = a;
        // Экранный угол растёт по часовой стрелке (ось Y вниз), а dir — против
        // (в verts() y = cur.y - len*sin). Поэтому вычитаем: планка идёт ЗА
        // курсором, а не против него.
        for (const s of this.geom.segs) { s.dir -= d; }
        this.redraw();
    }

    endRotate() {
        const rot = this.rot;
        if (!rot) { return; }
        this.rot = null;
        if (rot.free) {
            this.saveToField();   // рисовали уже по ходу, осталось сохранить
            return;
        }
        // Зажали и отпустили на месте — обычный шаг. Направление задано
        // знаком ROT_STEP, там же разобрано, почему он отрицательный.
        this.rotate(ROT_STEP);
    }

    /** Жест перехватила система (звонок, свайп ОС) — просто закрываем сессию. */
    cancelRotate() {
        const rot = this.rot;
        this.rot = null;
        if (rot?.free) { this.saveToField(); }
    }

    /**
     * Клавиатура: Enter/Space на ручке дают click с detail === 0. У клика
     * мышью detail >= 1, и его мы игнорируем — поворот уже сделал endRotate,
     * иначе вышло бы два шага за одно нажатие. Ручка осталась <button> (а не
     * <div>, как в ERPNext) именно ради этого: с клавиатуры её тоже крутят.
     */
    onRotateClick(ev) {
        if (ev.detail === 0) { this.rotate(ROT_STEP); }
    }

    /**
     * Выравнивание: самую длинную полку — горизонтально. Перенесено из
     * построителя ERPNext (alignMinBox) вместе с особым случаем симметрии.
     */
    alignFlat() {
        const segs = this.geom.segs;
        if (!segs.length) { return; }
        let maxLen = -1;
        for (const s of segs) { maxLen = Math.max(maxLen, s.len); }
        // Допуск 0.5 мм: длины приходят и из перетаскивания (там целые), и из
        // ручного ввода (там дробные), строгое равенство ловило бы не всё.
        const long = [];
        segs.forEach((s, i) => { if (Math.abs(s.len - maxLen) < 0.5) { long.push(i); } });

        if (long.length === 2 && long[1] === long[0] + 1) {
            // Две одинаковые длинные полки подряд — это симметричный «домик»
            // (конёк). Класть его длинной полкой горизонтально бессмысленно:
            // ставим по оси симметрии — биссектриса между полками смотрит
            // вниз (-90° в dir), конёк оказывается сверху.
            const i = long[0];
            const a1 = ((segs[i].dir + 180) * Math.PI) / 180;   // первая полка — от вершины
            const a2 = (segs[i + 1].dir * Math.PI) / 180;
            const bx = Math.cos(a1) + Math.cos(a2), by = Math.sin(a1) + Math.sin(a2);
            const delta = -90 - (Math.atan2(by, bx) * 180) / Math.PI;
            for (const s of segs) { s.dir += delta; }
        } else {
            const degr = segs[long[0]].dir;
            for (const s of segs) { s.dir -= degr; }
        }
        this.redraw();
        this.saveToField();
    }

    toggle(key) {
        this.state[key] = !this.state[key];
        this.redraw();
        this.saveToField();
    }

    /** Развернуть завальцовку на другую сторону полки. */
    flipHem(side) {
        if (side === "left") {
            this.geom.hemLeftDir *= -1;
        } else {
            this.geom.hemRightDir *= -1;
        }
        this.redraw();
        this.saveToField();
    }

    /** Сторона покрытия: на какую сторону профиля лёг лак. */
    flipPaint() {
        this.geom.paintSide *= -1;
        this.redraw();
        this.saveToField();
    }

    onHemLenChange(ev) {
        this.state.hemLen = Math.max(0, parseFloat(ev.target.value) || 0);
        this.redraw();
        this.saveToField();
    }
}

registry.category("fields").add("pmk_dobor_builder", {
    component: DoborBuilder,
    supportedTypes: ["text"],
});


class DoborPriceField extends FloatField {
    get formattedValue() {
        if (!this.value) {
            return this.props.readonly ? "Цена не указана" : "";
        }
        return super.formattedValue;
    }
}

registry.category("fields").add("pmk_dobor_price", { ...floatField, component: DoborPriceField });
