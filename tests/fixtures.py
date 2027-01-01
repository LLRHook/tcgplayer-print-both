"""Build only fictional TCGplayer-shaped PDFs; never load a customer order."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent / 'generated'
OID = 'TEST0001-ABCDEF-12345'
OTHER = 'TEST0002-ABCDEF-12345'


class TextDocument:
    """Independent, deterministic PDF fixture writer. Only Helvetica text runs."""
    def __init__(self, path):
        self.path = Path(path)
        self.pages = []
        self.runs = []

    @staticmethod
    def stringWidth(text):
        from pdfminer.fontmetrics import FONT_METRICS
        return sum(FONT_METRICS['Helvetica'][1][c] for c in text) / 100

    def drawString(self, x, y, text):
        literal = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
        self.runs.append(f'BT /H 10 Tf {x} {y} Td ({literal}) Tj ET\n'.encode('cp1252'))

    def showPage(self):
        self.pages.append(b''.join(self.runs))
        self.runs.clear()

    def save(self):
        kids = ' '.join(f'{4 + 2*i} 0 R' for i in range(len(self.pages)))
        objects = [
            b'<< /Type /Catalog /Pages 2 0 R >>',
            f'<< /Type /Pages /Count {len(self.pages)} /Kids [{kids}] >>'.encode(),
            b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
        ]
        for runs in self.pages:
            objects.append(b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] '
                           b'/Resources << /Font << /H 3 0 R >> >> '
                           + f'/Contents {len(objects)+2} 0 R >>'.encode())
            objects.append(f'<< /Length {len(runs)} >>\nstream\n'.encode() + runs + b'endstream')
        with self.path.open('wb') as out:
            out.write(b'%PDF-1.4\n')
            offsets = []
            for number, obj in enumerate(objects, 1):
                offsets.append(out.tell())
                out.write(f'{number} 0 obj\n'.encode() + obj + b'\nendobj\n')
            start = out.tell()
            out.write(f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode())
            for offset in offsets:
                out.write(f'{offset:010} 00000 n \n'.encode())
            out.write(f'trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode())


def make_pdf(path, oid=OID, pages=1, layout='default', page_numbers=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = TextDocument(path)
    for index in range(pages):
        number = page_numbers[index] if page_numbers else index + 1
        document.drawString(30, 755, 'Order Number: ' + oid)
        document.drawString(470, 755, f'Page {number} of {pages}')
        if number == 1:
            if layout == 'default':
                document.drawString(30, 720, 'Ship To:')
                document.drawString(30, 704, 'Example Customer')
                document.drawString(30, 690, '123 Example Street')
                document.drawString(30, 676, 'Example City, VA 00000')
                document.drawString(30, 660, 'Order Details')
            elif layout == 'shipping':
                document.drawString(30, 610, 'Shipping Address:')
                document.drawString(30, 594, 'Example Customer')
                document.drawString(30, 580, '123 Example Street')
                document.drawString(30, 566, 'Example City, VA 00000')
            elif layout == 'window':
                document.drawString(95, 630, 'Example Customer')
                document.drawString(95, 616, '123 Example Street')
                document.drawString(95, 602, 'Example City, VA 00000')
                document.drawString(30, 545, 'Fold Line')
        y = 475
        for item in range(24):
            document.drawString(30, y, f'{index * 24 + item + 1}. Example Trading Card | Near Mint | Quantity 1')
            y -= 15
        document.showPage()
    document.save()
    return path


def ensure_fixtures():
    make_pdf(ROOT / 'native-default.pdf')
    make_pdf(ROOT / 'other-order.pdf', OTHER)
    make_pdf(ROOT / 'native-multiple.pdf', pages=3)
    make_pdf(ROOT / 'native-shipping.pdf', layout='shipping')
    make_pdf(ROOT / 'native-window.pdf', layout='window')
    return ROOT


if __name__ == '__main__':
    print('Generated fictional fixtures:', ensure_fixtures())
