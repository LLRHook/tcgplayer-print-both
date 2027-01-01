"""Synthetic read, pairing, and vector label contracts."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter, Transformation
from fixtures import make_pdf, TextDocument, OID, OTHER

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'native'))
import tcgprint as core

RETURN = ['Example Store', '1 Example St', 'Example City, VA 00000']
ADDRESS = ['Example Customer', '123 Example Street', 'Example City, VA 00000']


class SlipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def slip(self, extra=(), pagination='Page 1 of 1'):
        path = self.root / 'test.pdf'
        doc = TextDocument(path)
        for x, y, text in [
            (30, 755, 'Order Number: ' + OID), (470, 755, pagination),
            (30, 720, 'Ship To:'), (30, 704, 'Zoë (Test)'),
            (30, 690, '123 Example St'), (30, 676, 'Example City, VA 00000'),
            (30, 662, 'United States'), (30, 648, 'Order Details'), *extra,
        ]:
            doc.drawString(x, y, text)
        doc.showPage()
        doc.save()
        return path

    def test_address_geometry_country_and_literal_characters(self):
        path = self.slip([(305, 704, 'Quantity'), (305, 690, 'Not an address')])
        self.assertEqual(core.parse(path)[0]['address'],
                         ['Zoë (Test)', '123 Example St', 'Example City, VA 00000', 'United States'])

    def test_ambiguous_markers_are_refused(self):
        for extra in [' '.join('Order Number: ' + OTHER), 'P a g e  1  o f  2', 'Ship To:']:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                core.parse(self.slip([(310, 720, extra)]))

    def both_blocks(self, second, *extra):
        return self.slip([(30, 560, 'Shipping Address:'), (320, 560, 'Order Date:'),
                          (320, 546, 'Shipping Method: Standard'),
                          *((30, 546 - 14 * i, line) for i, line in enumerate(second)), *extra])

    def test_repeated_shipping_address_for_the_same_place_is_accepted(self):
        same = ['Zoë (Test)', '123 Example St', 'Example City, VA 00000']
        for second in [same, [s.upper() for s in same], [*same, 'United States']]:
            with self.subTest(second=second):
                self.assertEqual(core.parse(self.both_blocks(second))[0]['address'], [*same, 'United States'])

    def test_two_different_addresses_are_refused(self):
        name, street, city = 'Zoë (Test)', '123 Example St', 'Example City, VA 00000'
        for second in [['Someone Else', street, city], [name, '124 Example St', city],
                       [name, street + ' Apt 3', city], [name, street, 'Apt 3', city],
                       [name, street, 'Example City, VA 00001'], [name, street], []]:
            with self.subTest(second=second), self.assertRaisesRegex(ValueError, 'Ambiguous'):
                core.parse(self.both_blocks(second))
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            core.parse(self.both_blocks([name, street, city], (310, 600, 'Shipping Address:')))

    def unreadable(self, path):
        # 0x81 has no WinAnsi character, like a symbol glyph without a text map.
        path.write_bytes(path.read_bytes().replace(b'~', b'\x81'))
        return path

    def test_unreadable_glyph_is_allowed_only_outside_the_facts_we_print(self):
        groups = core.parse(self.unreadable(self.slip([(30, 475, '1. Card ~ | Near Mint')])))
        self.assertEqual(groups[0]['address'][0], 'Zoë (Test)')
        with self.assertRaisesRegex(ValueError, 'characters'):
            core.parse(self.unreadable(self.slip([(100, 690, '~')])))
        with self.assertRaisesRegex(ValueError, 'exactly one order'):
            core.parse(self.unreadable(self.slip([(30, 475, 'Order Number: ~' + OTHER[1:])])))

    def test_second_city_and_unresolved_pagination_digit_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'Address'):
            core.parse(self.slip([(30, 652, 'Another City, VA 00000')]))
        with self.assertRaisesRegex(ValueError, 'page count'):
            core.parse(self.slip(pagination='Page 1 of 1 2'))
        self.assertEqual(core.parse(self.slip(pagination='Page 1 of 1 7 items'))[0]['pages'], [0])

    def test_unsupported_page_boxes_and_page_count(self):
        path = self.slip()
        writer = PdfWriter()
        page = writer.add_page(PdfReader(path).pages[0])
        page.cropbox.upper_right = (300, 500)
        writer.write(path)
        with self.assertRaisesRegex(ValueError, 'geometry'):
            core.parse(path)
        with self.assertRaisesRegex(ValueError, '64'):
            core.parse(make_pdf(path, pages=65))

    def test_unreasonable_page_total_is_rejected_without_expanding_it(self):
        def bounded_range(*args):
            self.assertLessEqual(len(range(*args)), 64)
            return range(*args)
        with patch.object(core, 'range', bounded_range, create=True), \
                self.assertRaisesRegex(ValueError, 'continuation'):
            core.parse(self.slip(pagination='Page 1 of 999999999'))

    def test_interleaved_exports_preserve_order_and_pairing(self):
        first = PdfReader(make_pdf(self.root / 'a.pdf', pages=2))
        second = PdfReader(make_pdf(self.root / 'b.pdf', OTHER))
        source = self.root / 'export.pdf'
        writer = PdfWriter()
        for p in [first.pages[0], second.pages[0], first.pages[1]]:
            writer.add_page(p)
        writer.write(source)
        with core.open_parsed(source) as (groups, reader):
            self.assertEqual([(g['id'], g['pages']) for g in groups], [(OID, [0, 2]), (OTHER, [1])])
            out = core.build(source, self.root / 'out.pdf', groups, {'return_address': RETURN}, reader=reader)
        texts = [p.extract_text() for p in PdfReader(out).pages]
        self.assertEqual(len(texts), 5)
        for text, oid in zip(texts, [OID, OID, OID, OTHER, OTHER]):
            self.assertIn(oid, text)
        self.assertIn('Page 2 of 2', texts[1])
        self.assertIn('AFFIX STAMP', texts[2])
        self.assertIn('AFFIX STAMP', texts[4])

    def test_rotation_requires_visually_upright_text_and_keeps_source_intact(self):
        src = make_pdf(self.root / 'original.pdf')
        for rotation, tx, ty in [(90, 792, 0), (180, 612, 792), (270, 0, 612)]:
            with self.subTest(rotation=rotation):
                doc = PdfWriter()
                page = doc.add_page(PdfReader(src).pages[0])
                page.rotate(rotation)
                path = self.root / 'rotated.pdf'
                doc.write(path)
                with self.assertRaises(ValueError):
                    core.parse(path)
                if rotation != 180:
                    page.mediabox.upper_right = (792, 612)
                page.add_transformation(Transformation().rotate(rotation).translate(tx, ty))
                doc.write(path)
                with core.open_parsed(path) as (groups, reader):
                    self.assertEqual(groups[0]['address'], ADDRESS)
                    out = core.build(path, self.root / 'pair.pdf', groups, {'return_address': RETURN}, reader=reader)
                    self.assertEqual(reader.pages[0].rotation, rotation)
                slip, label = PdfReader(out).pages
                self.assertEqual((slip.rotation, label.rotation), (0, 0))
                self.assertIn(OID, slip.extract_text())
                self.assertIn(OID, label.extract_text())


class LabelTests(unittest.TestCase):
    def test_label_media_fonts_orientation_positions_and_winansi(self):
        lines = ['Zoë (A) \\ € – “TEST”', '123 Example St', 'Test City, VA 00000']
        writer = PdfWriter()
        writer.add_page(core.label(lines, RETURN, OID))
        buf = io.BytesIO()
        writer.write(buf)
        page = PdfReader(buf).pages[0]
        self.assertEqual(tuple(page.mediabox), (0, 0, 288, 432))
        self.assertEqual(page.rotation, 0)
        self.assertNotIn('/XObject', page['/Resources'])
        ops = page.get_contents().operations
        self.assertIn(([0, 1, -1, 0, 288, 0], b'cm'), ops)
        self.assertIn(([350, 217, 64, 53], b're'), ops)
        self.assertIn(([0.5], b'w'), ops)
        self.assertIn(([], b'S'), ops)
        runs = []
        def collect(text, cm, tm, font, size):
            if text.strip():
                runs.append((text.strip(), tm[4:], font['/BaseFont'], size))
        page.extract_text(visitor_text=collect)
        self.assertEqual([r[0] for r in runs], [*RETURN, 'AFFIX STAMP', *lines, 'Order ' + OID])
        self.assertEqual([r[1] for r in runs], [[18, 266], [18, 252], [18, 238], [355.772, 241],
                                                [22, 153], [22, 128], [22, 103], [22, 15]])
        self.assertEqual([r[2] for r in runs], ['/Helvetica-Bold' if i in (0, 4) else '/Helvetica'
                                                for i in range(8)])
        self.assertEqual([r[3] for r in runs], [11, 11, 11, 8, 20, 20, 20, 7])

    def test_size_floor_half_points_and_fit_limits(self):
        for n, expected in [(20, 20), (21, 19.5), (37, 11)]:
            page = core.label(['W' * n, *ADDRESS[1:]], RETURN, OID)
            fonts = [args[1] for args, op in page.get_contents().operations if op == b'Tf']
            self.assertEqual(fonts[-4:-1], [expected] * 3)
        with self.assertRaisesRegex(ValueError, 'width'):
            core.label(['W' * 38, *ADDRESS[1:]], RETURN, OID)
        core.label(ADDRESS, ['W' * 30, *RETURN[1:]], OID)
        with self.assertRaisesRegex(ValueError, 'Return address'):
            core.label(ADDRESS, ['W' * 31, *RETURN[1:]], OID)
        with self.assertRaisesRegex(ValueError, 'height'):
            core.label(ADDRESS * 2, RETURN, OID)
        for invalid in ['北', 'x\nBT', 'a\x00b']:
            with self.assertRaisesRegex(ValueError, 'Unsupported'):
                core.label([invalid, *ADDRESS[1:]], RETURN, OID)
