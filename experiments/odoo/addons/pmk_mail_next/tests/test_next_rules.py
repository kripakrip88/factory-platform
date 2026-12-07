"""Правила новой почты без базы: превью, подпись, цитата Outlook.

Запуск без Odoo-базы: python3 -m unittest (через odoo.addons, см. README)."""
import unittest

from odoo.addons.pmk_mail_next.tools.blank_lines import squeeze
from odoo.addons.pmk_mail_next.tools.preview import clean_preview
from odoo.addons.pmk_mail_next.tools.quote_fold import fold_quotes
from odoo.addons.pmk_mail_next.tools.signature_fold import fold_for_display


class TestPreview(unittest.TestCase):

    def test_outlook_header_is_cut(self):
        self.assertEqual(
            clean_preview("Жду спец. срочно From: Владимир Голубенко Sent: Friday, October 9"),
            "Жду спец. срочно")

    def test_gmail_and_mailru_headers_are_cut(self):
        self.assertEqual(clean_preview(
            "Добрый день, счёт получили. пн, 5 окт. 2026 г. в 11:19, Антон <a@b.ru>:"),
            "Добрый день, счёт получили")
        self.assertEqual(clean_preview("Ок, принято. 05.10.2026, 11:19, Антон написал: ..."),
                         "Ок, принято")

    def test_signature_is_cut(self):
        self.assertEqual(clean_preview(
            "Александр добрый день, направляю счёт С Уважением, Руководитель проектов"),
            "Александр добрый день, направляю счёт")

    def test_only_quote_gives_empty(self):
        self.assertEqual(clean_preview("From: Гуль Sent: Monday"), "")
        self.assertEqual(clean_preview(""), "")
        self.assertEqual(clean_preview(None), "")

    def test_plain_text_kept_and_dates_in_text_kept(self):
        self.assertEqual(clean_preview("Дата поставки: 12.12, лист 8 мм"), "Дата поставки: 12.12, лист 8 мм")

    def test_long_text_is_clipped_by_word(self):
        out = clean_preview("слово " * 100)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(len(out), 241)


class TestOutlookWithDocument(unittest.TestCase):
    BODY = (
        '<p>&nbsp;</p><div style="border-top:solid #E1E1E1 1pt">'
        '<p><b>From:</b> seller@example.org<br><b>Sent:</b> Monday, 10:00<br>'
        '<b>To:</b> buyer@example.org<br><b>Subject:</b> Quote</p></div>'
        '<p>Here is our earlier quote.</p>'
    )

    def test_folded_only_with_document(self):
        folded, rule = fold_quotes(self.BODY, "Re: Quote", has_document=True)
        self.assertEqual(rule, "outlook")
        self.assertLess(folded.index("<details"), folded.index("Here is our earlier quote."))
        self.assertEqual(fold_quotes(self.BODY, "Re: Quote"), (self.BODY, None))
        self.assertEqual(fold_quotes(self.BODY, "Fwd: Quote", has_document=True), (self.BODY, None))


class TestSignatureFold(unittest.TestCase):

    def test_marked_signature_folds(self):
        body = '<p>Добрый день, счёт во вложении.</p><div class="gmail_signature">Иван, +7 914 000-00-00</div>'
        out = fold_for_display(body, "Подпись")
        self.assertIn('<details class="pmk-signature">', out)
        self.assertLess(out.index("Добрый день"), out.index("<details"))

    def test_signature_only_letter_is_kept(self):
        body = '<div class="gmail_signature">Иван, +7 914 000-00-00</div>'
        self.assertIs(fold_for_display(body, "Подпись"), body)

    def test_unmarked_client_signature_is_kept(self):
        body = "<p>Добрый день</p><p>С уважением, Иван</p>"
        self.assertIs(fold_for_display(body, "Подпись"), body)


class TestBlankLines(unittest.TestCase):

    def test_run_of_blanks_becomes_one(self):
        body = "<div>Текст</div><div><br></div><div><br></div><div><br></div><div>Ещё</div>"
        self.assertEqual(squeeze(body), "<div>Текст</div><div><br></div><div>Ещё</div>")

    def test_blanks_before_fold_and_at_end_go(self):
        body = ('<div>Текст</div><div><br></div><p>&nbsp;</p>'
                '<details class="pmk-signature"><summary>Подпись</summary>x</details>'
                "<div><br></div>")
        out = squeeze(body)
        self.assertTrue(out.startswith("<div>Текст</div><details"))
        self.assertTrue(out.endswith("</details>"))

    def test_text_with_br_is_not_blank(self):
        body = "<div>Строка<br></div><div><br></div><div>Конец</div>"
        self.assertIs(squeeze(body), body)

    def test_images_and_tables_are_kept(self):
        body = '<div>Т</div><div><img src="data:x"></div><div><br></div><div>К</div>'
        self.assertIs(squeeze(body), body)

    def test_bare_br_before_block_go(self):
        body = ('<div>Александр, счёт во вложении<br><br><br>'
                '<div><details class="pmk-signature"><summary>Подпись</summary>x</details></div>'
                '<br><details class="pmk-quote"><summary>···</summary>q</details></div>')
        out = squeeze(body)
        self.assertNotIn("<br>", out)
        self.assertIn("во вложении<div>", out)

    def test_bare_br_in_text_keeps_one_blank_line(self):
        body = "<div>Строка 1<br><br><br><br>Строка 2</div>"
        self.assertEqual(squeeze(body), "<div>Строка 1<br><br>Строка 2</div>")

    def test_single_br_in_text_kept(self):
        body = "<div>Строка 1<br>Строка 2</div>"
        self.assertIs(squeeze(body), body)
