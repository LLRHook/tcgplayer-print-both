#!/usr/bin/env python3
"""Native TCGplayer slip + matched address label, with unattended CUPS submission."""
import argparse, collections, contextlib, datetime, hashlib, http.client, json, os, re, socket, sqlite3, struct, subprocess, sys, time, uuid
from pathlib import Path

APP = Path(__file__).resolve().parent
from settings import DEFAULT_STATE, validate_config
from printer import health as printer_health, PrinterUnavailable, submission_options
ORDER = re.compile(r'Order\s*Number\s*:\s*([A-Z0-9]{8}-[A-Z0-9]{6}-[A-Z0-9]{5})', re.I)
PAGINATION = re.compile(r'Page\s*(\d+)\s*of\s*(\d+)', re.I)
CITY = re.compile(r'^.+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?$')
MAX_IPP_RESPONSE = 65536
_HASH_CHUNK = 65536
COLUMN_GAP = 12  # Points. Wider than a space between words, narrower than between columns.

def _pypdf():
    from pypdf import PdfReader, PdfWriter, Transformation
    return PdfReader, PdfWriter, Transformation

def __getattr__(name):
    # Keep ping and status independent of PDF startup.
    if name in {'PdfReader', 'PdfWriter', 'Transformation'}:
        PdfReader, PdfWriter, Transformation = _pypdf()
        globals().update(PdfReader=PdfReader, PdfWriter=PdfWriter, Transformation=Transformation)
        return globals()[name]
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')

def log(event, **fields):
    print(json.dumps(dict(time=datetime.datetime.now().isoformat(timespec='seconds'), event=event, **fields)), flush=True)

def digest(path):
    hasher = hashlib.sha256()
    with open(path, 'rb') as stream:
        while chunk := stream.read(_HASH_CHUNK):
            hasher.update(chunk)
    return hasher.hexdigest()

def connection(state):
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(state, 0o700)
    db = sqlite3.connect(state/'ledger.sqlite3', timeout=30)
    os.chmod(state/'ledger.sqlite3', 0o600)
    db.execute('create table if not exists orders (id text primary key, state text, hash text, job text, output text)')
    db.execute('create table if not exists files (hash text primary key, state text)')
    db.execute('create table if not exists print_requests (request_id text primary key, order_id text, state text, hash text, job text, output text, created_at text)')
    db.execute('create table if not exists print_history (order_id text, job text, state text, hash text, output text, recorded_at text, primary key(order_id,job))')
    return db

@contextlib.contextmanager
def locked(state):
    import fcntl
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(state/'process.lock', 'a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield

def _left_block(page, heading, count):
    """Read `count` lines in the column under a heading, without its neighbors."""
    from slip_text import text_rows
    lines = []
    for row in text_rows([w for w in page.words if w.top > heading.top + 3]):
        start = next((i for i, w in enumerate(row) if abs(w.left - heading.left) <= 5), None)
        if start is None:
            continue
        line = [row[start]]
        for word in row[start + 1:]:
            if word.left - line[-1].right > COLUMN_GAP:
                break
            line.append(word)
        lines.append(' '.join(w.text for w in line))
        if len(lines) == count:
            break
    return lines

def address(page):
    words = page.words
    ships = [w for w in words if w.text == 'Ship' and w.top < 120]
    headings = [w for w in words if w.text == 'Shipping' and 120 < w.top < 300
                and any(a.text == 'Address:' and abs(a.top - w.top) < 2 for a in words)]
    if len(ships) > 1 or len(headings) > 1:
        raise ValueError('Ambiguous address layout; use native Print Default')
    if ships:
        y = ships[0].bottom + 2
        stop = min((w.top for w in words if w.text == 'Order' and w.top > y), default=None)
        if stop is None or stop - 2 <= y:
            raise ValueError('Unsupported address layout; use native Print Default')
        raw = page.crop_text(30, y, 280, stop - 2)
    elif headings:
        raw = page.crop_text(30, headings[0].bottom + 1, 280, 285)
    elif any(w.text == 'Line' and 220 < w.top < 300 for w in words):
        raw = page.crop_text(95, 145, 400, 240)
    else:
        raise ValueError('Unsupported address layout; use native Print Default')
    lines = [s.strip() for s in (raw or '').splitlines() if s.strip()]
    # Stop precisely at the city line and retain an optional country line.
    cities = [i for i, line in enumerate(lines) if CITY.fullmatch(line)]
    if len(cities) != 1 or not 2 <= cities[0] <= 5:
        raise ValueError('Address must contain recipient, street and US city/state/ZIP')
    city = cities[0]
    result = lines[:city+1]
    # A slip can repeat the address under "Shipping Address:". Accept it only
    # when both blocks name the same place.
    if ships and headings and ([' '.join(s.split()).casefold() for s in result]
                               != [s.casefold() for s in _left_block(page, headings[0], len(result))]):
        raise ValueError('Ambiguous address layout; use native Print Default')
    for line in result:
        try: line.encode('cp1252')
        except UnicodeEncodeError: raise ValueError('Unsupported address characters; nothing was printed')
    if len(lines)>city+1 and lines[city+1].upper() in {'UNITED STATES','UNITED STATES OF AMERICA','USA','US'}:
        result.append(lines[city+1])
    if any(ORDER.search(s) or 'Quantity' in s or 'Shipping Method' in s for s in result):
        raise ValueError('Address block contains non-address text')
    return result

def _reader_page_id(page):
    ref = getattr(page, 'indirect_reference', None)
    if ref is None:
        return None
    idnum, generation = getattr(ref, 'idnum', None), getattr(ref, 'generation', None)
    if type(idnum) is not int or idnum <= 0 or type(generation) is not int or generation < 0:
        return None
    return (idnum, generation)

def _miner_page_id(doc, page):
    pid = getattr(page, 'pageid', None)
    if type(pid) is not int or pid <= 0:
        return None
    # PDFPage exposes only the number. Check the generation pdfminer
    # actually resolved, and fail closed if that information is unavailable.
    cached = getattr(doc, '_cached_objs', {}).get(pid)
    if cached is not None and len(cached) >= 2 and type(cached[1]) is int and cached[1] >= 0:
        return (pid, cached[1])
    return None

def _parse_pdf(reader):
    from itertools import islice
    from pdfminer.pdfdocument import PDFDocument
    from pdfminer.pdfinterp import PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser
    from slip_text import SlipPage, UNREADABLE

    if reader.is_encrypted:
        raise ValueError('Encrypted PDFs are unsupported')
    if not 1 <= len(reader.pages) <= 64:
        raise ValueError('PDF must contain between 1 and 64 native pages')
    reader_ids = [_reader_page_id(page) for page in reader.pages]
    if any(rid is None for rid in reader_ids):
        raise ValueError('PDF contains inline or ambiguous page objects')
    if len(set(reader_ids)) != len(reader_ids):
        raise ValueError('PDF contains duplicate or ambiguous page references')
    # Read the same open file through both parsers. Compare every indirect
    # reference before associating any extracted address with a writer page.
    reader.stream.seek(0)
    doc = PDFDocument(PDFParser(reader.stream))
    pages = list(islice(PDFPage.create_pages(doc), 65))
    if len(pages) != len(reader_ids):
        raise ValueError('PDF page count mismatch between parser and renderer')
    miner_ids = [_miner_page_id(doc, page) for page in pages]
    if None in miner_ids:
        raise ValueError('PDF contains inline or ambiguous page objects')
    if len(set(miner_ids)) != len(miner_ids):
        raise ValueError('PDF contains duplicate or ambiguous page references')
    if miner_ids != reader_ids:
        raise ValueError('PDF page order or identity mismatch between parser and renderer')

    groups = collections.OrderedDict()
    resources = PDFResourceManager()
    for index, native in enumerate(pages):
        rendered = reader.pages[index]
        if (native.rotate not in (0, 90, 180, 270) or native.rotate != rendered.rotation % 360
                or native.mediabox[:2] != (0, 0) or native.mediabox != tuple(rendered.mediabox)
                or native.cropbox != native.mediabox or tuple(rendered.cropbox) != native.mediabox):
            raise ValueError('Unsupported PDF page geometry')
        page = SlipPage(native, resources, index + 1)
        text = page.text
        ids = set(ORDER.findall(text))
        if len(ids) != 1:
            raise ValueError(f'Page {index+1} does not identify exactly one order')
        oid = ids.pop().upper()
        # A second, letter-spaced header must never disappear into body text.
        compact = ''.join(text.split())
        if {v.upper() for v in ORDER.findall(compact)} != {oid}:
            raise ValueError(f'Page {index+1} does not identify exactly one order')
        # An unreadable glyph must not hide the number of a second order.
        if UNREADABLE in text and len(re.findall(r'OrderNumber:', compact, re.I)) != len(ORDER.findall(compact)):
            raise ValueError(f'Page {index+1} does not identify exactly one order')
        pg = list(PAGINATION.finditer(text))
        if (len(pg) != 1 or len(PAGINATION.findall(compact)) != 1
                or re.match(r'[ \t]+\d+[ \t]*(?:\n|$)', text[pg[0].end():])):
            raise ValueError(f'Page {index+1} does not identify its native page count')
        n, total = map(int, pg[0].groups())
        group = groups.setdefault(oid, dict(id=oid, pages=[], pagination=[], address=None))
        group['pages'].append(index)
        group['pagination'].append((n, total))
        if n == 1:
            if group['address'] is not None:
                raise ValueError('Duplicate order first page in export')
            group['address'] = address(page)
        del page  # Drop glyphs before interpreting the next page.
    for g in groups.values():
        nums = g['pagination']
        total = nums[0][1]
        if (total != len(nums) or g['address'] is None
                or any(pair != (i, total) for i, pair in enumerate(nums, 1))):
            raise ValueError('Missing, repeated or out-of-order native continuation page')
    return list(groups.values())

@contextlib.contextmanager
def open_parsed(path):
    """Validate and parse a source PDF once, yielding (groups, PdfReader) for build reuse."""
    with open(path, 'rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        stream.seek(max(0, size - 1024))
        if b'%%EOF' not in stream.read():
            raise ValueError('Download is incomplete: missing PDF end marker')
        stream.seek(0)
        PdfReader, _, _ = _pypdf()
        reader = PdfReader(stream)
        yield _parse_pdf(reader), reader

def parse(path):
    with open_parsed(path) as (groups, _):
        return groups

def slip_plan(path):
    """Return counts in first-appearance order. No identifiers or addresses."""
    groups = parse(path)
    counts = [len(group['pages']) for group in groups]
    pages = sum(counts)
    original = (page for group in groups for page in group['pages'])
    interleaved = any(index != page for index, page in enumerate(original))
    return {
        'format': 'tcg-slip-plan/v1',
        'slips': counts,
        'interleaved': interleaved,
        'inputPages': pages,
        'outputPages': pages + len(counts),
    }


def write_plan(source, destination=None):
    """CLI only. Do not emit parser warnings, filenames or customer data."""
    try:
        with open(os.devnull, 'w') as quiet, contextlib.redirect_stderr(quiet), contextlib.redirect_stdout(quiet):
            report = slip_plan(source)
    except Exception:
        print('Cannot plan this export. Use 1 to 64 native PDF pages with complete orders and no encryption.', file=sys.stderr)
        return 1

    text = json.dumps(report, separators=(',', ':')) + '\n'
    if destination is None:
        sys.stdout.write(text)
        return 0
    if destination.suffix.lower() != '.json':
        print('Choose a new .json destination.', file=sys.stderr)
        return 1
    try:
        with destination.open('x', encoding='utf-8', newline='\n') as output:
            output.write(text)
    except OSError:
        print('Could not save. Choose a new, writable .json destination.', file=sys.stderr)
        return 1
    return 0


def label(lines, return_lines, oid, *, writer=None):
    from labels import label as draw_label
    return draw_label(lines, return_lines, oid, writer=writer)

def build(source, output, groups, config, *, reader=None):
    PdfReader, PdfWriter, Transformation = _pypdf()
    stream_in = None
    if reader is None:
        stream_in = open(source, 'rb')
        reader = PdfReader(stream_in)
    try:
        writer=PdfWriter()
        for g in groups:
            for index in g['pages']:
                p=reader.pages[index]
                if p.rotation:
                    # pypdf 7 requires a writer-owned page for content changes.
                    p = PdfWriter().add_page(p)
                    p.transfer_rotation_to_content()
                w,h=float(p.mediabox.width),float(p.mediabox.height)
                scale=min(282/w,426/h)
                x,y=(288-w*scale)/2,(432-h*scale)/2
                blank=writer.add_blank_page(width=288,height=432)
                blank.merge_transformed_page(p,Transformation().scale(scale).translate(x,y))
            label(g['address'], config['return_address'], g['id'], writer=writer)
        output=Path(output); output.parent.mkdir(parents=True,exist_ok=True, mode=0o700)
        os.chmod(output.parent, 0o700)
        temp=output.with_name(f'.{output.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp')
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd,'wb') as stream: writer.write(stream)
            os.replace(temp,output)
            os.chmod(output,0o600)
        finally:
            if temp.exists(): temp.unlink()
        return output
    finally:
        if stream_in is not None:
            stream_in.close()

def load_config(state):
    conf=json.loads((state/'config.json').read_text())
    return validate_config(conf)

class PrintGuardError(ValueError): pass

def mark_job_state(db,job,newstate):
    db.execute('update orders set state=? where job=?',(newstate,job))
    db.execute('update print_requests set state=? where job=?',(newstate,job))
    db.execute('update print_history set state=? where job=?',(newstate,job))

def update_job_state(state,job,newstate):
    with locked(state),connection(state) as db:
        mark_job_state(db,job,newstate);db.commit()

def require_finished_prior_jobs(db,oid):
    # New explicit clicks may repeat completed orders, but cannot start a
    # second job while any prior submission for that order is unresolved.
    rows=db.execute('select state,job from orders where id=?',(oid,)).fetchall()
    rows+=db.execute("select state,job from print_requests where order_id=? and state in ('submitting','uncertain','submitted','printer_error')",(oid,)).fetchall()
    for oldstate,job in set(rows):
        if oldstate in {'completed','baseline','resolved'}: continue
        if oldstate=='submitted' and job:
            try: status=job_status(job)
            except Exception: raise PrintGuardError('PREVIOUS_SUBMISSION_NEEDS_QUEUE_CHECK')
            if status.get('job-state')==9:
                mark_job_state(db,job,'completed');continue
        raise PrintGuardError('PREVIOUS_SUBMISSION_NEEDS_QUEUE_CHECK')

def process(source,state,output=None,reprint=False,expect=None,prepare=False,request_id=None,*,parsed=None,reader=None,source_hash=None):
    if reprint and request_id is None:
        if not expect: raise PrintGuardError('EXPLICIT_REQUEST_REQUIRES_ONE_EXPECTED_ORDER')
        request_id=str(uuid.uuid4())
    source=Path(source); sha=source_hash if source_hash is not None else digest(source)
    if request_id is not None:
        try: request_id=str(uuid.UUID(request_id))
        except (ValueError,TypeError,AttributeError): raise PrintGuardError('INVALID_PRINT_REQUEST')
    with contextlib.ExitStack() as stack:
        stack.enter_context(locked(state))
        db = stack.enter_context(connection(state))
        conf = load_config(state)
        if parsed is not None:
            groups = parsed
            active_reader = reader
        else:
            groups, active_reader = stack.enter_context(open_parsed(source))
        if expect and [g['id'] for g in groups]!=[expect.upper()]:
            raise ValueError('Source order does not match explicitly expected order')
        if request_id and not prepare:
            if len(groups)!=1 or not expect: raise PrintGuardError('EXPLICIT_REQUEST_REQUIRES_ONE_EXPECTED_ORDER')
            oid=groups[0]['id']
            existing=db.execute('select order_id from print_requests where request_id=?',(request_id,)).fetchone()
            if existing:
                if existing[0]!=oid: raise PrintGuardError('REQUEST_ID_ORDER_MISMATCH')
                log('request_replay_skipped',request_id=request_id[:8]);return None
            require_finished_prior_jobs(db,oid)
        elif not reprint and not prepare:
            groups=[g for g in groups if db.execute('select 1 from orders where id=?',(g['id'],)).fetchone() is None]
        if not groups:
            log('duplicate_skipped',source_hash=sha[:16]); return None
        out=Path(output) if output else state/'generated'/f'{sha[:20]}-paired.pdf'
        build(source,out,groups,conf,reader=active_reader)
        if prepare:
            log('prepared',order_count=len(groups),pages=sum(len(g['pages'])+1 for g in groups)); return out
        printer_health(conf)
        now=datetime.datetime.now().isoformat(timespec='seconds')
        # Archive each prior known job before replacing the latest-order row.
        # Existing order records and historical jobs are never cleared.
        for g in groups:
            old=db.execute('select state,hash,job,output from orders where id=?',(g['id'],)).fetchone()
            if old and old[2]:
                db.execute('insert or ignore into print_history values (?,?,?,?,?,?)',(g['id'],old[2],old[0],old[1],old[3],now))
            db.execute('insert or replace into orders values (?,?,?,?,?)',(g['id'],'submitting',sha,None,str(out)))
        if request_id:
            db.execute('insert into print_requests values (?,?,?,?,?,?,?)',(request_id,groups[0]['id'],'submitting',sha,None,str(out),now))
        # Intent for both the order and request is durable BEFORE invoking LP.
        db.commit()
        title='TCGplayer '+','.join(g['id'] for g in groups)
        if request_id: title+=' request '+request_id[:8]
        args=['/usr/bin/lp','-d',conf['printer'],'-t',title,'-n','1', *submission_options(conf, sum(len(g['pages'])+1 for g in groups)), str(out)]
        try:
            result=subprocess.run(args,capture_output=True,text=True,timeout=45,env={**os.environ,'LC_ALL':'C'})
            match=re.search(r'request id is (\S+)',result.stdout)
            if result.returncode or not match: raise RuntimeError('CUPS did not confirm a job handle')
            job=match.group(1)
            for g in groups:
                db.execute('update orders set state=?,job=? where id=?',('submitted',job,g['id']))
                db.execute('insert or ignore into print_history values (?,?,?,?,?,?)',(g['id'],job,'submitted',sha,str(out),now))
            if request_id:db.execute('update print_requests set state=?,job=? where request_id=?',('submitted',job,request_id))
            db.execute('insert or replace into files values (?,?)',(sha,'submitted')); db.commit()
            log('submitted',job=job,order_count=len(groups),pages=sum(len(g['pages'])+1 for g in groups))
            return job
        except Exception:
            for g in groups: db.execute('update orders set state=? where id=?',('uncertain',g['id']))
            if request_id:db.execute('update print_requests set state=? where request_id=?',('uncertain',request_id))
            db.commit(); log('submission_uncertain',source_hash=sha[:16])
            raise

def job_status(job):
    # Read-only IPP query distinguishes a genuinely completed job from
    # cancelled/aborted jobs that also appear in lpstat's completed listing.
    number=int(job.rsplit('-',1)[1])
    def attr(tag,name,value):
        n=name.encode();v=value.encode()
        return bytes([tag])+struct.pack('!H',len(n))+n+struct.pack('!H',len(v))+v
    request=struct.pack('!BBHI',2,0,9,1)+b'\x01'
    request+=attr(0x47,'attributes-charset','utf-8')+attr(0x48,'attributes-natural-language','en')
    request+=attr(0x45,'job-uri',f'ipp://localhost/jobs/{number}')+b'\x03'
    class CupsConnection(http.client.HTTPConnection):
        def connect(self):
            self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
            self.sock.settimeout(self.timeout)
            self.sock.connect('/private/var/run/cupsd')
    conn=CupsConnection('localhost',631,timeout=10)
    try:
        conn.request('POST',f'/jobs/{number}',request,{'Content-Type':'application/ipp'})
        response=conn.getresponse();data=response.read(MAX_IPP_RESPONSE+1)
        if response.status!=200 or len(data)<8 or len(data)>MAX_IPP_RESPONSE or struct.unpack('!H',data[2:4])[0]>255:
            raise RuntimeError('CUPS job attributes unavailable')
    finally: conn.close()
    i=8;name='';result={}
    while i<len(data):
        tag=data[i];i+=1
        if tag==3: break
        if tag<16: continue
        if i+2>len(data): raise RuntimeError('CUPS job attributes truncated')
        n=struct.unpack('!H',data[i:i+2])[0];i+=2
        if i+n+2>len(data): raise RuntimeError('CUPS job attributes truncated')
        if n:name=data[i:i+n].decode()
        i+=n;length=struct.unpack('!H',data[i:i+2])[0];i+=2
        if i+length>len(data): raise RuntimeError('CUPS job attributes truncated')
        value=data[i:i+length];i+=length
        if name in {'job-state','job-impressions-completed','job-media-sheets-completed'}:
            result[name]=int.from_bytes(value,'big')
    return result

def reconcile(state):
    with connection(state) as db:
        jobs=[r[0] for r in db.execute("select distinct job from orders where state='submitted' and job is not null")]
        for job in jobs:
            status=job_status(job)
            if status.get('job-state')==9:
                mark_job_state(db,job,'completed')
                log('completed',job=job,sheets=status.get('job-media-sheets-completed'))
            elif status.get('job-state') in {7,8}:
                mark_job_state(db,job,'printer_error');log('printer_error',job=job)
        db.commit()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',type=Path,default=DEFAULT_STATE)
    sub=parser.add_subparsers(dest='command',required=True)
    p = sub.add_parser('plan', help='Count packing slips without printing or reading printer settings')
    p.add_argument('source', type=Path)
    p.add_argument('--save', type=Path, metavar='NEW.json', help='Write the counts to a new file')
    for verb in ['print','prepare','reprint']:
        p=sub.add_parser(verb); p.add_argument('source',type=Path); p.add_argument('--output',type=Path); p.add_argument('--expect-order')
    sub.add_parser('status')
    sub.add_parser('doctor')
    sub.add_parser('cleanup')
    p=sub.add_parser('resolve');p.add_argument('order_id');p.add_argument('--acknowledge-queue-inspected',action='store_true')
    args=parser.parse_args()
    if args.command == 'plan':
        return write_plan(args.source, args.save)
    if args.command in ['print','prepare','reprint']:
        process(args.source,args.state,args.output,False,args.expect_order,args.command=='prepare',
                request_id=str(uuid.uuid4()) if args.command=='reprint' else None)
    elif args.command=='doctor':
        print(json.dumps(printer_health(load_config(args.state))))
    elif args.command=='cleanup':
        from maintenance import cleanup
        print(json.dumps(cleanup(sys.modules[__name__],args.state,load_config(args.state)['retention_days'])))
    elif args.command=='resolve':
        from maintenance import resolve
        print(json.dumps(resolve(sys.modules[__name__],args.state,args.order_id,args.acknowledge_queue_inspected)))
    else:
        reconcile(args.state)
        with connection(args.state) as db:
            print(json.dumps(dict(orders=[dict(id=i,state=s,job=j) for i,s,j in db.execute('select id,state,job from orders where state != "baseline"')]),indent=2))

if __name__=='__main__':
    try: sys.exit(main())
    except Exception as error:
        log('error',reason=type(error).__name__,detail=str(error)); sys.exit(1)
