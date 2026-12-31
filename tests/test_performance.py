"""Offline synthetic regression tests for bounded parsing, imports, buffering, and review findings."""
import base64
import contextlib
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'native'))
import maintenance
import tcgprint as core
import native_host as host
from fixtures import make_pdf, OID, OTHER


def _draw_ship_block(doc, name='Example Customer'):
    for y, line in [
        (720, 'Ship To:'),
        (704, name),
        (690, '123 Example Street'),
        (676, 'Example City, VA 00000'),
        (660, 'Order Details'),
    ]:
        doc.drawString(30, y, line)


class BoundedPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.config = {
            'printer': 'Mock_Queue',
            'media': '4x6',
            'return_address': ['Example Store', '123 Example Street', 'Example City, VA 00000'],
        }
        (self.state / 'config.json').write_text(json.dumps(self.config))

    def tearDown(self):
        self.tmp.cleanup()

    def test_host_print_parses_once_closes_pages_and_reloads_config_under_lock(self):
        import pdfplumber
        import pdfplumber.page
        import pypdf

        source = make_pdf(self.state / 'multi-12.pdf', pages=12)
        payload = {
            'command': 'print',
            'orderId': OID,
            'requestId': '2112e9fa-35c3-4f84-8812-a4b69f8918b7',
            'pdfBase64': base64.b64encode(source.read_bytes()).decode('ascii'),
        }
        counts = {'plumber_open': 0, 'plumber_pages': set(), 'page_closes': 0, 'reader_source': 0, 'digest': 0, 'load_config': 0}

        orig_open = pdfplumber.open
        orig_text = pdfplumber.page.Page.extract_text
        orig_close = pdfplumber.page.Page.close
        orig_reader = pypdf.PdfReader
        orig_digest = core.digest
        orig_load = core.load_config

        def count_open(*a, **kw):
            counts['plumber_open'] += 1
            return orig_open(*a, **kw)

        def count_text(page, *a, **kw):
            counts['plumber_pages'].add(page.page_number)
            return orig_text(page, *a, **kw)

        def count_close(page, *a, **kw):
            counts['page_closes'] += 1
            return orig_close(page, *a, **kw)

        def count_reader(stream, *a, **kw):
            if isinstance(stream, (str, Path)) or hasattr(stream, 'name'):
                counts['reader_source'] += 1
            return orig_reader(stream, *a, **kw)

        def count_digest(*a, **kw):
            counts['digest'] += 1
            return orig_digest(*a, **kw)

        def count_load(*a, **kw):
            counts['load_config'] += 1
            return orig_load(*a, **kw)

        fake_lp = SimpleNamespace(returncode=0, stdout='request id is Mock_Queue-401 (1 file(s))', stderr='')
        with patch.object(host, 'STATE', self.state), \
             patch.object(core, 'printer_health', return_value={'ok': True, 'state': 'ready', 'printer': 'Mock_Queue'}), \
             patch.object(core.subprocess, 'run', return_value=fake_lp) as submit, \
             patch.object(core, 'job_status', return_value={'job-state': 9, 'job-media-sheets-completed': 13}), \
             patch.object(pdfplumber, 'open', side_effect=count_open), \
             patch.object(pdfplumber.page.Page, 'extract_text', count_text), \
             patch.object(pdfplumber.page.Page, 'close', count_close), \
             patch.object(pypdf, 'PdfReader', side_effect=count_reader), \
             patch.object(core, 'digest', side_effect=count_digest), \
             patch.object(core, 'load_config', side_effect=count_load), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = host.handle(payload)
            self.assertEqual((result['state'], result['pages']), ('completed', 13))
            paired = orig_reader(submit.call_args.args[0][-1])
            self.assertEqual(len(paired.pages), 13)
            self.assertIn(OID, paired.pages[-1].extract_text())

        self.assertEqual(counts['plumber_open'], 1)
        self.assertEqual(counts['plumber_pages'], set(range(1, 13)))
        self.assertGreaterEqual(counts['page_closes'], 12)
        self.assertEqual(counts['reader_source'], 1)
        self.assertEqual(counts['digest'], 0)
        # host.handle loads config once for retention/prepare; process reloads under lock.
        self.assertEqual(counts['load_config'], 2)

    def test_host_prepare_reuses_single_reader_and_closes_plumber_pages(self):
        import pdfplumber.page
        import pypdf

        source = make_pdf(self.state / 'prep-8.pdf', pages=8)
        payload = {
            'command': 'prepare',
            'orderId': OID,
            'requestId': '3112e9fa-35c3-4f84-8812-a4b69f8918b7',
            'pdfBase64': base64.b64encode(source.read_bytes()).decode('ascii'),
        }
        closes = 0
        reader_opens = 0
        orig_close = pdfplumber.page.Page.close
        orig_reader = pypdf.PdfReader

        def count_close(page, *a, **kw):
            nonlocal closes
            closes += 1
            return orig_close(page, *a, **kw)

        def count_reader(stream, *a, **kw):
            nonlocal reader_opens
            if isinstance(stream, (str, Path)) or hasattr(stream, 'name'):
                reader_opens += 1
            return orig_reader(stream, *a, **kw)

        with patch.object(host, 'STATE', self.state), \
             patch.object(pdfplumber.page.Page, 'close', count_close), \
             patch.object(pypdf, 'PdfReader', side_effect=count_reader):
            result = host.handle(payload)
            self.assertEqual((result['state'], result['pages']), ('prepared', 9))
        self.assertEqual(reader_opens, 1)
        self.assertGreaterEqual(closes, 8)

    def test_f1_stream_order_cannot_mix_orders_across_visual_positions(self):
        from reportlab.pdfgen import canvas

        mixed = self.state / 'stream-vs-visual.pdf'
        doc = canvas.Canvas(str(mixed), pagesize=(612, 792), invariant=True)
        doc.setFont('Helvetica', 10)
        # Visual top line reads "Order Number: TEST0001-...", while OTHER is drawn
        # earlier in the content stream at y=430.
        doc.drawString(30, 755, 'Order Number:')
        doc.drawString(30, 430, OTHER)
        doc.drawString(100, 755, OID)
        doc.drawString(470, 755, 'Page 1 of 1')
        _draw_ship_block(doc, 'Customer A')
        doc.showPage()
        doc.save()

        self.assertEqual(core.parse(mixed)[0]['id'], OID)
        raw_b64 = base64.b64encode(mixed.read_bytes()).decode('ascii')
        fake_lp = SimpleNamespace(returncode=0, stdout='request id is Mock_Queue-411 (1 file(s))', stderr='')
        with patch.object(host, 'STATE', self.state), \
             patch.object(core, 'printer_health', return_value={'ok': True, 'state': 'ready', 'printer': 'Mock_Queue'}), \
             patch.object(core.subprocess, 'run', return_value=fake_lp) as submit, \
             patch.object(core, 'job_status', return_value={'job-state': 9, 'job-media-sheets-completed': 2}), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(host.Rejected, 'PDF_ORDER_MISMATCH'):
                host.handle({'command': 'print', 'orderId': OTHER, 'requestId': '5112e9fa-35c3-4f84-8812-a4b69f8918b7', 'pdfBase64': raw_b64})
            submit.assert_not_called()
            ok = host.handle({'command': 'print', 'orderId': OID, 'requestId': '5212e9fa-35c3-4f84-8812-a4b69f8918b7', 'pdfBase64': raw_b64})
            self.assertEqual((ok['state'], ok['orderId']), ('completed', OID))
            submit.assert_called_once()

    def test_f1_split_pagination_runs_refuse_truncated_slips(self):
        from reportlab.pdfgen import canvas

        for name, reverse_digit in [('split-forward.pdf', False), ('split-reverse.pdf', True)]:
            path = self.state / name
            doc = canvas.Canvas(str(path), pagesize=(612, 792), invariant=True)
            doc.setFont('Helvetica', 10)
            doc.drawString(30, 755, 'Order Number: ' + OID)
            w = doc.stringWidth('Page 1 of 1', 'Helvetica', 10)
            if reverse_digit:
                doc.drawString(470 + w, 755, '2')
                doc.drawString(470, 755, 'Page 1 of 1')
            else:
                doc.drawString(470, 755, 'Page 1 of 1')
                doc.drawString(470 + w, 755, '2')
            _draw_ship_block(doc)
            doc.showPage()
            doc.save()
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'continuation'):
                core.parse(path)

    def test_f1_second_order_in_reordered_or_per_glyph_runs_is_refused_on_any_page(self):
        from reportlab.pdfgen import canvas

        def draw_reordered_second_order(doc):
            doc.drawString(100, 400, OTHER)
            doc.drawString(30, 400, 'Order Number:')

        def draw_separated_second_order(doc):
            doc.drawString(30, 400, 'Order Number:')
            doc.drawString(30, 380, 'Note')
            doc.drawString(100, 400, OTHER)

        def draw_per_glyph_second_order(doc):
            x = 30
            for ch in 'Order Number: ' + OTHER:
                doc.drawString(x, 400, ch)
                x += doc.stringWidth(ch, 'Helvetica', 10)

        for label, drawer, pages in [
            ('value-first', draw_reordered_second_order, 1),
            ('value-later', draw_separated_second_order, 1),
            ('per-glyph', draw_per_glyph_second_order, 1),
            ('continuation-value-first', draw_reordered_second_order, 2),
        ]:
            path = self.state / f'{label}.pdf'
            doc = canvas.Canvas(str(path), pagesize=(612, 792), invariant=True)
            for pno in range(1, pages + 1):
                doc.setFont('Helvetica', 10)
                doc.drawString(30, 755, 'Order Number: ' + OID)
                doc.drawString(470, 755, f'Page {pno} of {pages}')
                if pno == 1:
                    _draw_ship_block(doc)
                if pno == pages:
                    drawer(doc)
                doc.showPage()
            doc.save()
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'exactly one order'):
                core.parse(path)

    def test_f1_malformed_page_tree_disagreement_is_refused(self):
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import NameObject

        base = make_pdf(self.state / 'base-2.pdf', pages=2)
        broken = self.state / 'missing-type.pdf'
        writer = PdfWriter()
        for page in PdfReader(base).pages:
            writer.add_page(page)
        del writer.pages[0][NameObject('/Type')]
        with open(broken, 'wb') as out:
            writer.write(out)

        with self.assertRaisesRegex(ValueError, 'page count mismatch'):
            core.parse(broken)

    def test_u1_reordered_page_tree_without_root_type_cannot_swap_labels(self):
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import ArrayObject, NameObject

        a = make_pdf(self.state / 'u1-a.pdf', oid=OID)
        b = make_pdf(self.state / 'u1-b.pdf', oid=OTHER)

        def build_tree(name, *, strip_root, reverse):
            writer = PdfWriter()
            for src in (a, b):
                for page in PdfReader(src).pages:
                    writer.add_page(page)
            tree = writer._root_object['/Pages'].get_object()
            if reverse:
                tree[NameObject('/Kids')] = ArrayObject(list(tree['/Kids'])[::-1])
            if strip_root:
                del tree[NameObject('/Type')]
            path = self.state / name
            with open(path, 'wb') as out:
                writer.write(out)
            return path

        def which(text):
            return 'A' if OID in text else 'B' if OTHER in text else '?'

        # Normal and legitimately reversed trees still pair each slip with its own label.
        for name, expected in [
            ('u1-normal.pdf', [('A', 'A'), ('B', 'B')]),
            ('u1-reversed.pdf', [('B', 'B'), ('A', 'A')]),
        ]:
            src = build_tree(name, strip_root=False, reverse=(name == 'u1-reversed.pdf'))
            out = core.build(src, self.state / f'out-{name}', core.parse(src), self.config)
            texts = [page.extract_text() for page in PdfReader(out).pages]
            pairs = [(which(texts[i]), which(texts[i + 1])) for i in range(0, len(texts), 2)]
            self.assertEqual(pairs, expected)

        # Malformed reversed tree lacking /Type on /Pages disagrees between parsers and must fail closed.
        swapped = build_tree('u1-reversed-no-type.pdf', strip_root=True, reverse=True)
        with self.assertRaisesRegex(ValueError, 'page order or identity mismatch'):
            core.parse(swapped)

    def test_u1_inline_duplicate_and_ambiguous_page_objects_fail_closed(self):
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import ArrayObject, DictionaryObject, NameObject

        a = make_pdf(self.state / 'amb-a.pdf', oid=OID)
        b = make_pdf(self.state / 'amb-b.pdf', oid=OTHER)

        # 1. Inline /Page dictionary (both with valid /Pages /Type and with /Pages lacking /Type).
        for strip_root in (False, True):
            writer = PdfWriter()
            for src in (a, b):
                for page in PdfReader(src).pages:
                    writer.add_page(page)
            tree = writer._root_object['/Pages'].get_object()
            kids = list(tree['/Kids'])
            tree[NameObject('/Kids')] = ArrayObject([DictionaryObject(kids[0].get_object()), kids[1]])
            if strip_root:
                del tree[NameObject('/Type')]
            path = self.state / f'inline-strip-{strip_root}.pdf'
            with open(path, 'wb') as out:
                writer.write(out)
            with self.subTest(case='inline', strip_root=strip_root), \
                 self.assertRaisesRegex(ValueError, 'inline or ambiguous'):
                core.parse(path)

        # 2. Duplicate indirect /Page reference in /Kids.
        writer = PdfWriter()
        for src in (a, b):
            for page in PdfReader(src).pages:
                writer.add_page(page)
        tree = writer._root_object['/Pages'].get_object()
        kids = list(tree['/Kids'])
        tree[NameObject('/Kids')] = ArrayObject([kids[0], kids[0]])
        dup_path = self.state / 'duplicate-page-ref.pdf'
        with open(dup_path, 'wb') as out:
            writer.write(out)
        with self.assertRaisesRegex(ValueError, 'duplicate or ambiguous'):
            core.parse(dup_path)

        # 3. Ambiguous pdfplumber pageid (missing/non-int or mismatched generation) fails closed.
        with patch.object(core, '_plumber_page_id', return_value=None):
            with self.assertRaisesRegex(ValueError, 'inline or ambiguous'):
                core.parse(a)
        with patch.object(core, '_plumber_page_id', return_value=(3, 1)):
            with self.assertRaisesRegex(ValueError, 'page order or identity mismatch'):
                core.parse(a)

    def test_f2_config_change_while_waiting_on_lock_takes_effect(self):
        from pypdf import PdfReader

        source = make_pdf(self.state / 'cfg-race.pdf', pages=1)
        payload = {
            'command': 'print',
            'orderId': OID,
            'requestId': '6112e9fa-35c3-4f84-8812-a4b69f8918b7',
            'pdfBase64': base64.b64encode(source.read_bytes()).decode('ascii'),
        }
        real_locked = core.locked
        lock_calls = 0

        @contextlib.contextmanager
        def mutate_before_process_lock(state):
            nonlocal lock_calls
            with real_locked(state):
                lock_calls += 1
                if lock_calls == 2:
                    updated = {
                        'printer': 'Updated_Queue',
                        'media': '4x6',
                        'return_address': ['Updated Store', '999 New Road', 'Example City, VA 00000'],
                    }
                    (self.state / 'config.json').write_text(json.dumps(updated))
                yield

        fake_lp = SimpleNamespace(returncode=0, stdout='request id is Updated_Queue-99 (1 file(s))', stderr='')
        with patch.object(host, 'STATE', self.state), \
             patch.object(core, 'locked', mutate_before_process_lock), \
             patch.object(core, 'printer_health', return_value={'ok': True, 'state': 'ready', 'printer': 'Updated_Queue'}), \
             patch.object(core.subprocess, 'run', return_value=fake_lp) as submit, \
             patch.object(core, 'job_status', return_value={'job-state': 9, 'job-media-sheets-completed': 2}), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = host.handle(payload)
            self.assertEqual(result['state'], 'completed')
            lp_args = submit.call_args.args[0]
            self.assertEqual(lp_args[2], 'Updated_Queue')
            label_text = PdfReader(lp_args[-1]).pages[-1].extract_text()
            self.assertIn('Updated Store', label_text)

    def test_f4_cleanup_snapshots_directory_and_deletes_all_expired_pdfs(self):
        folder = self.state / 'browser-inputs'
        folder.mkdir()
        expired = []
        for idx in range(12):
            p = folder / f'expired-{idx}.pdf'
            p.write_bytes(b'%PDF-1.4\n%%EOF\n')
            os.utime(p, (0, 0))
            expired.append(p)
        fresh = folder / 'fresh.pdf'
        fresh.write_bytes(b'%PDF-1.4\n%%EOF\n')
        res = maintenance.cleanup(core, self.state, 30)
        self.assertEqual(res, {'ok': True, 'deleted': 12, 'deferred': False})
        self.assertTrue(all(not p.exists() for p in expired))
        self.assertTrue(fresh.exists())

    def test_non_pdf_host_startup_and_ping_do_not_import_heavy_pdf_libraries(self):
        script = f"""
import json, sys, tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, {str(ROOT / 'native')!r})
import native_host as host
with tempfile.TemporaryDirectory() as folder:
    state = Path(folder)
    (state / 'config.json').write_text(json.dumps({{
        'printer': 'Mock_Queue', 'media': '4x6',
        'return_address': ['Example Store', '123 Example Street', 'Example City, VA 00000']
    }}))
    with patch.object(host, 'STATE', state), \\
         patch.object(host.core, 'printer_health', return_value={{'ok': True, 'state': 'ready', 'printer': 'Mock_Queue'}}):
        ping = host.handle({{'command': 'ping'}})
loaded = [m for m in ('pdfplumber', 'pdfminer', 'pypdf', 'reportlab', 'PIL', 'pypdfium2') if m in sys.modules]
print(json.dumps({{'pingOk': ping['ok'], 'loaded': loaded}}))
"""
        raw = subprocess.check_output([sys.executable, '-c', script], text=True)
        result = json.loads(raw)
        self.assertTrue(result['pingOk'])
        self.assertEqual(result['loaded'], [])

    def test_digest_streams_without_read_bytes_and_matches_sha256(self):
        sample = self.state / 'streamed.bin'
        data = b'0123456789abcdef' * 16384  # 256 KiB (multiple 64 KiB chunks)
        sample.write_bytes(data)
        expected = hashlib.sha256(data).hexdigest()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('digest must stream chunks')):
            self.assertEqual(core.digest(sample), expected)

    def test_oversized_base64_rejected_before_decoding_buffer(self):
        oversized = 'A' * (((host.MAX_PDF + 12) // 3) * 4)
        with patch.object(host, 'STATE', self.state), \
             patch.object(host.base64, 'b64decode', side_effect=AssertionError('must reject before b64decode')):
            with self.assertRaisesRegex(host.Rejected, 'INVALID_OR_INCOMPLETE_PDF'):
                host.handle({
                    'command': 'prepare',
                    'orderId': OID,
                    'requestId': '4112e9fa-35c3-4f84-8812-a4b69f8918b7',
                    'pdfBase64': oversized,
                })

    def test_missing_order_stop_word_raises_clear_layout_error(self):
        from reportlab.pdfgen import canvas

        malformed = self.state / 'missing-order-stop.pdf'
        doc = canvas.Canvas(str(malformed), pagesize=(612, 792))
        doc.setFont('Helvetica', 10)
        doc.drawString(30, 755, 'Order Number: ' + OID)
        doc.drawString(470, 755, 'Page 1 of 1')
        doc.drawString(30, 720, 'Ship To:')
        doc.drawString(30, 704, 'Example Customer')
        doc.drawString(30, 690, '123 Example Street')
        doc.drawString(30, 676, 'Example City, VA 00000')
        doc.showPage()
        doc.save()
        with self.assertRaisesRegex(ValueError, 'Unsupported address layout'):
            core.parse(malformed)

    def test_job_status_bounds_oversized_and_truncated_ipp_responses(self):
        class FakeResponse:
            def __init__(self, payload):
                self.status = 200
                self._payload = payload

            def read(self, n=-1):
                return self._payload if n < 0 else self._payload[:n]

        header = struct.pack('!BBHI', 2, 0, 0, 1)
        oversized = header + b'\x01' + b'\x00' * (core.MAX_IPP_RESPONSE + 64)
        truncated = header + b'\x01\x21\x00\x09job-state\x00\x04\x00\x00'
        for payload in (oversized, truncated):
            with self.subTest(length=len(payload)), \
                 patch.object(core.http.client.HTTPConnection, 'request', lambda self, *a, **kw: None), \
                 patch.object(core.http.client.HTTPConnection, 'getresponse', lambda self: FakeResponse(payload)), \
                 patch.object(core.http.client.HTTPConnection, 'close', lambda self: None):
                with self.assertRaises(RuntimeError):
                    core.job_status('Mock_Queue-42')


if __name__ == '__main__':
    unittest.main()
