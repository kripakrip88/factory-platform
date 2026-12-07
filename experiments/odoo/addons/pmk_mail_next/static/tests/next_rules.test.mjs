// node --test static/tests/next_rules.test.mjs (из папки модуля)
import { test } from "node:test";
import assert from "node:assert/strict";
import { attachmentIcon, bubbleFiles, bubbleText, canPreview, fileExt } from "../src/next_rules.js";

test("расширение и просмотр", () => {
    assert.equal(fileExt("Счёт №-01142 (4).PDF"), "pdf");
    assert.equal(fileExt("без расширения"), "");
    assert.ok(canPreview("Спецификация №83.xlsx"));
    assert.ok(canPreview("узел.dxf"));
    assert.ok(!canPreview("КМД.dwg"));
    assert.ok(!canPreview("письмо.docx"));
});

test("значок по виду файла", () => {
    assert.equal(attachmentIcon("a.pdf"), "fa-file-pdf-o");
    assert.equal(attachmentIcon("a.xlsx"), "fa-file-excel-o");
    assert.equal(attachmentIcon("photo", "image/jpeg"), "fa-file-image-o");
    assert.equal(attachmentIcon("a.zip"), "fa-file-archive-o");
    assert.equal(attachmentIcon("a.bin"), "fa-file-o");
});

test("текст пузыря: своё, иначе файлы, иначе исходное превью", () => {
    assert.equal(bubbleText({ pmk_preview: "Жду спец. срочно", preview: "Жду спец. срочно From: …" }), "Жду спец. срочно");
    assert.equal(bubbleText({ pmk_preview: "", preview: "С уважением, …", attachment_count: 1 }), "");
    assert.equal(bubbleText({ pmk_preview: "", preview: "From: x" }), "From: x");
    assert.equal(bubbleText({ preview: "старое превью" }), "старое превью");
});

test("плашки пузыря: две и «ещё N»", () => {
    assert.deepEqual(bubbleFiles({ attachment_names: ["a", "b", "c"], attachment_count: 5 }), { shown: ["a", "b"], more: 3 });
    assert.deepEqual(bubbleFiles({ attachment_names: ["a"], attachment_count: 1 }), { shown: ["a"], more: 0 });
    assert.deepEqual(bubbleFiles({}), { shown: [], more: 0 });
});
