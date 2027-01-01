"""Test the publication boundary with generated, fictional failure inputs."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from check_release import ROOT, check_lock, scan


class PublicationTests(unittest.TestCase):
    def test_lock_requires_all_pins_correct_markers_and_individual_hashes(self):
        lock = (ROOT / 'requirements.lock').read_text()
        direct = (ROOT / 'requirements.txt').read_text()
        check_lock(lock, direct)
        lines = lock.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith('pypdf=='))
        end = next(i + 1 for i in range(start, len(lines)) if not lines[i].endswith('\\'))
        pin = lines[start].split()[0]
        for invalid in [
            lines[:start] + lines[end:],
            lines[:start] + [pin] + lines[end:],
            lines + lines[start:end],
            lines + ['unexpected==1 --hash=sha256:' + 'a' * 64],
            lock.replace('python_version <', 'python_version >').splitlines(),
            lock.replace('--hash=sha256:', '--hash=sha256:x', 1).splitlines(),
        ]:
            with self.assertRaises(ValueError):
                check_lock('\n'.join(invalid), direct)
        with self.assertRaises(ValueError):
            check_lock(lock, direct + 'extra==1\n')

    def test_rejects_private_artifacts_without_showing_contents(self):
        for name in ['customer.pdf', 'config.json', 'ledger.sqlite3', 'browser-inputs/example.txt']:
            with self.subTest(name=name), self.assertRaises(ValueError) as caught:
                scan(name, b'private fixture contents')
            self.assertNotIn('private fixture contents', str(caught.exception))

    def test_rejects_secret_and_live_order_patterns(self):
        examples = [b'ghp_' + b'x' * 36, b'-----BEGIN ' + b'PRIVATE KEY-----', b'/Users/' + b'example/private/', b'LIVE0001' + b'-ABCDEF-12345']
        for data in examples:
            with self.subTest(kind=len(data)), self.assertRaises(ValueError):
                scan('example.txt', data)

    def test_allows_fictional_fixture_and_public_metadata(self):
        scan('example.txt', b'Order Number: TEST0001-ABCDEF-12345\nExample Customer\n123 Example Street\nExample City, VA 00000')
        scan('LICENSE', b'Copyright Victor Ivanov')


if __name__ == '__main__': unittest.main()
