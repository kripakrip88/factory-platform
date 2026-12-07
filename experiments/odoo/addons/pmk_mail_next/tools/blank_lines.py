"""Пустые строки письма для окна новой почты (pmk_mail_next).

Mail.ru и Outlook пишут пустую строку блоком без текста: <div><br></div>,
<p>&nbsp;</p>. Подряд их бывает по три-четыре, и в окне между текстом,
«▸ Подписью» и «··· Показать цитату» стояли пустые полосы по 50–70 px
(осмотр Антона 07.12.2026: «вообще не похоже на прототип»).

Правило (только показ; тело письма в базе не меняется):
  - несколько пустых строк подряд — одна;
  - пустые строки прямо перед свёрнутой подписью или цитатой (details) и в
    самом конце письма — убираем: отступ там даёт сама кнопка.
Пустой блок — div или p без видимого текста (пробелы и &nbsp; не в счёт),
без картинок, таблиц и вложенных блоков, кроме br. Сомнение — не трогаем.

Чистая функция над строкой. Ничего не изменили — возвращается та же строка.
"""
from lxml import etree
from lxml import html as lxml_html

MAX_CHARS = 1024 * 1024
_BLANK_TAGS = frozenset({"div", "p"})
_SPACE = "   ​ \t\r\n"


def _is_blank(node):
    if not isinstance(node.tag, str) or node.tag not in _BLANK_TAGS:
        return False
    if any(child.tag != "br" for child in node.iterdescendants() if isinstance(child.tag, str)):
        return False
    return not (node.text_content() or "").strip(_SPACE)


def _is_fold(node):
    return isinstance(node.tag, str) and node.tag == "details"


def squeeze(html_text):
    """-> разметка без лишних пустых строк (или та же строка)."""
    if not html_text or len(html_text) > MAX_CHARS:
        return html_text
    try:
        root = lxml_html.fragment_fromstring(html_text, create_parent="div")
        removed = False
        for parent in [root, *root.iterdescendants()]:
            if not isinstance(parent.tag, str):
                continue
            children = list(parent)
            for index, node in enumerate(children):
                if not _is_blank(node) or (node.tail or "").strip(_SPACE):
                    continue
                following = children[index + 1:]
                nxt = next((n for n in following if not _is_blank(n)), None)
                prev_blank = index > 0 and _is_blank(children[index - 1]) and not (
                    children[index - 1].tail or "").strip(_SPACE)
                # Пустая перед «складкой» или в конце родителя — лишняя;
                # подряд с предыдущей пустой — лишняя.
                drop = prev_blank or nxt is None and parent is root or (
                    nxt is not None and _is_fold(nxt))
                if drop:
                    parent.remove(node)
                    removed = True
        if not removed:
            return html_text
        rendered = etree.tostring(root, method="html", encoding="unicode")
        if rendered.startswith("<div>") and rendered.endswith("</div>"):
            return rendered[5:-6]
        return html_text
    except (etree.LxmlError, ValueError, TypeError, RecursionError):
        return html_text
