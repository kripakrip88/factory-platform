/**
 * Правила новой почты без Odoo — чистые функции (проверка:
 * static/tests/next_rules.test.mjs, node --test).
 */

// Что открывает окно просмотра вложения (mail_client, attachment preview:
// таблицы, PDF, картинки, архивы списком, чертёж DXF). Остальное плашка
// сразу скачивает — окно с «просмотра нет» лишний щелчок.
const PREVIEW_EXT = new Set([
    "xls", "xlsx", "xlsm", "ods", "csv", "htm", "html",
    "pdf",
    "png", "jpg", "jpeg", "gif", "bmp", "webp", "tif", "tiff",
    "zip", "rar", "7z",
    "dxf",
]);

export function fileExt(name) {
    const match = /\.([A-Za-z0-9]{1,8})$/.exec(String(name || "").trim());
    return match ? match[1].toLowerCase() : "";
}

export function canPreview(name) {
    return PREVIEW_EXT.has(fileExt(name));
}

/** Значок Font Awesome 4 (он в Odoo 19) по расширению. */
export function attachmentIcon(name, contentType = "") {
    const ext = fileExt(name);
    const type = String(contentType || "").toLowerCase();
    if (ext === "pdf") {
        return "fa-file-pdf-o";
    }
    if (["xls", "xlsx", "xlsm", "ods", "csv"].includes(ext)) {
        return "fa-file-excel-o";
    }
    if (["doc", "docx", "odt", "rtf"].includes(ext)) {
        return "fa-file-word-o";
    }
    if (["png", "jpg", "jpeg", "gif", "bmp", "webp", "tif", "tiff", "heic"].includes(ext) || type.startsWith("image/")) {
        return "fa-file-image-o";
    }
    if (["zip", "rar", "7z", "gz", "tar"].includes(ext)) {
        return "fa-file-archive-o";
    }
    if (["dxf", "dwg", "lxds", "step", "stp", "igs"].includes(ext)) {
        return "fa-object-group";
    }
    return "fa-file-o";
}

/**
 * Текст пузыря: своё начало письма (сервер срезал цитату и подпись —
 * pmk_preview). Пусто, а файлов нет — исходное превью: лучше старая
 * переписка, чем пустой пузырь. Пусто и есть файлы — пузырь из плашек.
 */
export function bubbleText(item) {
    const own = (item.pmk_preview ?? "").trim();
    if (own) {
        return own;
    }
    if (item.attachment_count) {
        return "";
    }
    return (item.preview || "").trim();
}

/** Плашки пузыря: не больше двух, остальное — «ещё N». */
export function bubbleFiles(item, limit = 2) {
    const names = item.attachment_names || [];
    const total = Math.max(item.attachment_count || 0, names.length);
    const shown = names.slice(0, limit);
    return { shown, more: Math.max(0, total - shown.length) };
}
