"""Money ledgers (khata): up to 10 named ledgers per shop, e.g. one per person.

Each ledger has its own plus / minus entries by date and its own total. One-date view,
full date-wise view with running balance, and a WhatsApp export.
"""
import logging
import re
import secrets
from datetime import date, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from flask import abort, flash, g, make_response, redirect, render_template, request, session, url_for
from sqlalchemy import case, func

log = logging.getLogger('rakhza')
PKT = ZoneInfo('Asia/Karachi')
KINDS = ('plus', 'minus')
MAX_RS = 999_999_999
NOTE_MAX = 80
NAME_MAX = 40
MAX_LEDGERS = 10
WA_MAX = 3500  # keep the wa.me link well under what phones and WhatsApp accept
SHARE_DAYS = 30  # how long a WhatsApp ledger link keeps working
VOICE_MAX_SECS = 60
VOICE_MAX_BYTES = 700_000  # 60 s of compressed speech is ~120-480 KB depending on the phone
VOICE_REQUEST_MAX = VOICE_MAX_BYTES + 64_000

LEDGER = {
    'en': dict(
        title='Ledgers', kicker='Money book', open='Open my ledgers',
        open_help='One ledger per person or account. Debit (−) and Credit (+), with the balance kept for you.',
        count='{n} of 10 ledgers', none_yet='No ledgers yet',
        total='Balance', total_help='− is receivable (they owe you). + is payable (you owe them).',
        receivable='Receivable', payable='Payable', settled='Settled',
        kind_help='I paid (−): you paid for them or gave them money or goods, so they owe you. I received (+): they paid for you or gave you money or goods, so you owe them.',
        choose='Ledger', go='Open', new='New ledger', new_name='Name', new_ph='e.g. Umair, Nouman, Shop cash',
        create='Create ledger', cancel='Cancel',
        voice_rec='🎤 Record voice note', voice_stop='■ Stop', voice_drop='Delete recording',
        voice_denied='Microphone is blocked. Allow it for this site in your browser settings.',
        voice_bad='The voice note could not be saved. Record it again (up to 60 seconds).', voice_note='Voice note', first_help='Give your first ledger a name. Use one ledger for each person or account.',
        rename='Rename', save_name='Save name', delete='Delete this ledger',
        delete_ask='Delete this ledger and all its entries?', deleted='Ledger deleted.',
        created='Ledger created.', renamed='Name saved.', full_10='You already have 10 ledgers. Delete one to add another.',
        bad_name='Name is required (up to 40 letters) and must be different from your other ledgers.',
        add='New entry', date='Date', amount='Amount (Rs)', note='Details (optional)', col_note='Details',
        note_ph='e.g. paid cash, goods taken', plus='− I paid (Debit)', minus='+ I received (Credit)',
        plus_short='Dr', minus_short='Cr', day_title='Entries on', pick_day='Show this date',
        today='Today', none_day='No entries on this date.', none='No entries yet. Add the first one above.',
        show='Show full ledger', back_day='Back to one date', full='Full ledger',
        day_in='Debit (Dr)', day_out='Credit (Cr)', day_net='Day net', running='Balance',
        remove='Remove', remove_ask='Remove this entry?', removed='Entry removed.',
        added_plus='Added: you paid (Debit).', added_minus='Added: you received (Credit).',
        invalid='Check the entry. Amount must be a whole number above 0, and the date cannot be in the future.',
        wa_title='Send to WhatsApp', wa_phone='WhatsApp number', wa_hint='Pakistani mobile, 03XXXXXXXXX. WhatsApp opens with the ledger ready; tap Send.',
        wa_send_day='Send this date', wa_send_all='Send full ledger', wa_bad='WhatsApp number must be 03 and 9 more digits.',
        wa_head='Ledger', wa_more='… {n} earlier entries not shown', wa_from='From', rs='Rs',
        col_date='Date', col_kind='Dr/Cr', col_amt='Amount', col_notes='Notes',
        wa_link='📋 Full table and voice notes', share_until='This link works until {d}.',
        share_gone='This ledger link has expired or was removed. Ask the shop to send it again.',
        share_note='Shared from Rakhza. Read only.',
        default_name='My ledger',
    ),
    'ur': dict(
        title='کھاتے', kicker='رقم کی کاپی', open='میرے کھاتے کھولیں',
        open_help='ہر شخص یا حساب کا الگ کھاتہ۔ نام (−) اور جمع (+)، بقایا آپ کے پاس محفوظ۔',
        count='10 میں سے {n} کھاتے', none_yet='ابھی کوئی کھاتہ نہیں',
        total='بقایا', total_help='− قابلِ وصول ہے (آپ نے لینا ہے)۔ + واجب الادا ہے (آپ نے دینا ہے)۔',
        receivable='قابلِ وصول', payable='واجب الادا', settled='حساب برابر',
        kind_help='میں نے ادا کیا (−): آپ نے ان کے لیے رقم دی یا مال دیا، وہ آپ کے مقروض ہیں۔ میں نے وصول کیا (+): انہوں نے آپ کے لیے رقم دی یا مال دیا، آپ ان کے مقروض ہیں۔',
        choose='کھاتہ', go='کھولیں', new='نیا کھاتہ', new_name='نام', new_ph='مثلاً عمیر، نعمان، دکان کا کیش',
        create='کھاتہ بنائیں', cancel='منسوخ',
        voice_rec='🎤 وائس نوٹ ریکارڈ کریں', voice_stop='■ روکیں', voice_drop='ریکارڈنگ مٹائیں',
        voice_denied='مائیک بند ہے۔ براؤزر کی سیٹنگ میں اس سائٹ کے لیے مائیک کی اجازت دیں۔',
        voice_bad='وائس نوٹ محفوظ نہیں ہو سکا۔ دوبارہ ریکارڈ کریں (زیادہ سے زیادہ 60 سیکنڈ)۔', voice_note='وائس نوٹ', first_help='اپنے پہلے کھاتے کا نام لکھیں۔ ہر شخص یا حساب کا الگ کھاتہ رکھیں۔',
        rename='نام بدلیں', save_name='نام محفوظ کریں', delete='یہ کھاتہ مٹائیں',
        delete_ask='یہ کھاتہ اور اس کے تمام اندراج مٹا دیں؟', deleted='کھاتہ مٹا دیا گیا۔',
        created='کھاتہ بن گیا۔', renamed='نام محفوظ ہو گیا۔', full_10='آپ کے 10 کھاتے ہو چکے۔ نیا بنانے کے لیے ایک مٹائیں۔',
        bad_name='نام ضروری ہے (40 حروف تک) اور آپ کے دوسرے کھاتوں سے مختلف ہو۔',
        add='نیا اندراج', date='تاریخ', amount='رقم (روپے)', note='تفصیل (اختیاری)', col_note='تفصیل',
        note_ph='مثلاً نقد دیے، مال لیا', plus='− میں نے ادا کیا (نام)', minus='+ میں نے وصول کیا (جمع)',
        plus_short='نام', minus_short='جمع', day_title='تاریخِ اندراج', pick_day='یہ تاریخ دکھائیں',
        today='آج', none_day='اس تاریخ کا کوئی اندراج نہیں۔', none='ابھی کوئی اندراج نہیں۔ اوپر پہلا اندراج کریں۔',
        show='پورا کھاتہ دکھائیں', back_day='ایک تاریخ پر واپس', full='پورا کھاتہ',
        day_in='نام (ڈیبٹ)', day_out='جمع (کریڈٹ)', day_net='دن کا خالص', running='بقایا',
        remove='ہٹائیں', remove_ask='یہ اندراج ہٹا دیں؟', removed='اندراج ہٹا دیا گیا۔',
        added_plus='لکھ دیا: آپ نے ادا کیا (نام)۔', added_minus='لکھ دیا: آپ نے وصول کیا (جمع)۔',
        invalid='اندراج چیک کریں۔ رقم صفر سے زیادہ پورا عدد ہو، اور تاریخ آنے والی نہ ہو۔',
        wa_title='واٹس ایپ پر بھیجیں', wa_phone='واٹس ایپ نمبر', wa_hint='پاکستانی موبائل نمبر، 03XXXXXXXXX۔ واٹس ایپ کھاتے کے ساتھ کھلے گا، بھیجیں دبائیں۔',
        wa_send_day='یہ تاریخ بھیجیں', wa_send_all='پورا کھاتہ بھیجیں', wa_bad='واٹس ایپ نمبر 03 سے شروع اور 11 ہندسوں کا ہو۔',
        wa_head='کھاتہ', wa_more='… {n} پرانے اندراج شامل نہیں', wa_from='از', rs='روپے',
        col_date='تاریخ', col_kind='نام/جمع', col_amt='رقم', col_notes='نوٹس',
        wa_link='📋 پورا جدول اور وائس نوٹ', share_until='یہ لنک {d} تک چلے گا۔',
        share_gone='یہ کھاتے کا لنک ختم ہو چکا ہے۔ دکان سے دوبارہ بھیجنے کو کہیں۔',
        share_note='رکھزا سے بھیجا گیا۔ صرف دیکھنے کے لیے۔',
        default_name='میرا کھاتہ',
    ),
}


def rs(value):
    return f'{int(value):,}'


def signed(value):
    value = int(value)
    return ('+' if value >= 0 else '−') + rs(abs(value))


def shown(value):
    """Stored totals are paid − received (positive = they owe you). On screen, 'I paid' is − and
    'I received' is +, so the balance shown is the plain sum of what is listed: received − paid."""
    return signed(-int(value))


def parse_amount(value):
    raw = (value or '').strip().replace(',', '')
    if not re.fullmatch(r'[0-9]{1,9}', raw):
        return None
    amount = int(raw)
    return amount if 0 < amount <= MAX_RS else None


def parse_day(value, today):
    raw = (value or '').strip()
    if not raw:
        return today
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return None
    return day if date(2000, 1, 1) <= day <= today else None


def clean_name(value):
    return re.sub(r'\s+', ' ', (value or '').strip())[:NAME_MAX + 1]


def sniff_audio(data):
    """Audio type from the file's first bytes, or None. The browser's own label is not trusted."""
    if data[:4] == b'\x1a\x45\xdf\xa3':
        return 'audio/webm'
    if data[:4] == b'OggS':
        return 'audio/ogg'
    if data[4:8] == b'ftyp':
        return 'audio/mp4'
    if data[:3] == b'ID3' or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return 'audio/mpeg'
    return None


def balance_word(total, c):
    if total > 0:
        return c['receivable']
    if total < 0:
        return c['payable']
    return c['settled']


def wa_number(value):
    raw = re.sub(r'[\s-]', '', value or '')
    if re.fullmatch(r'03[0-9]{9}', raw):
        return raw, '92' + raw[1:]
    if re.fullmatch(r'\+?923[0-9]{9}', raw):
        digits = raw.lstrip('+')
        return '0' + digits[2:], digits
    return None, None


def register_ledger(app, db, Ledger, LedgerEntry, LedgerVoice, now, LedgerShare=None):

    def copy():
        return LEDGER[getattr(g, 'lang', 'en')]

    def today():
        return now().astimezone(PKT).date()

    def shop():
        return getattr(g, 'user', None)

    def ledgers_of(user):
        adopt_loose_entries(user)
        return Ledger.query.filter_by(user_id=user.id, active=True).order_by(Ledger.id).all()

    def adopt_loose_entries(user):
        """Entries saved before ledgers had names go into one ledger, so nothing is lost."""
        loose = LedgerEntry.query.filter_by(user_id=user.id, ledger_id=None)
        if loose.limit(1).count() == 0:
            return
        book = Ledger(user_id=user.id, name=copy()['default_name'], created_at=now(), active=True)
        db.session.add(book)
        db.session.flush()
        loose.update({LedgerEntry.ledger_id: book.id}, synchronize_session=False)
        db.session.commit()

    def own_ledger(lid):
        user = shop()
        book = db.session.get(Ledger, lid) if lid else None
        if not user or not book or book.user_id != user.id or not book.active:
            abort(404)
        return book

    def form_ledger():
        raw = request.form.get('lg', '')
        return own_ledger(int(raw)) if raw.isdigit() else abort(404)

    def live(book):
        return LedgerEntry.query.filter_by(ledger_id=book.id, active=True)

    def totals(user):
        signed_sum = func.coalesce(func.sum(case(
            (LedgerEntry.kind == 'plus', LedgerEntry.amount_rs), else_=-LedgerEntry.amount_rs)), 0)
        rows = db.session.execute(
            db.select(LedgerEntry.ledger_id, signed_sum)
            .where(LedgerEntry.user_id == user.id, LedgerEntry.active.is_(True))
            .group_by(LedgerEntry.ledger_id)).all()
        return {lid: int(total or 0) for lid, total in rows}

    def name_taken(user, name, skip_id=None):
        lowered = name.lower()
        return any(b.name.lower() == lowered and b.id != skip_id
                   for b in Ledger.query.filter_by(user_id=user.id, active=True))

    def valid_name(user, name, skip_id=None):
        return 0 < len(name) <= NAME_MAX and not name_taken(user, name, skip_id)

    def ordered(q):
        rows = q.order_by(LedgerEntry.day, LedgerEntry.created_at, LedgerEntry.id).all()
        ids = [r.id for r in rows]
        voiced = set(db.session.scalars(
            db.select(LedgerVoice.entry_id).where(LedgerVoice.entry_id.in_(ids)))) if ids else set()
        for r in rows:
            r.has_voice = r.id in voiced
        return rows

    def read_voice():
        """(data, mime, secs) from the form; None when there is no recording; False when it is not acceptable."""
        upload = request.files.get('voice')
        if not upload or not upload.filename:
            return None
        data = upload.read(VOICE_MAX_BYTES + 1)
        if not data:
            return None
        mime = sniff_audio(data)
        if len(data) > VOICE_MAX_BYTES or not mime:
            return False
        raw = (request.form.get('voice_secs') or '').strip()
        secs = min(int(raw), VOICE_MAX_SECS) if raw.isdigit() else None
        return data, mime, secs

    def drop_voice(entry_ids):
        if entry_ids:
            LedgerVoice.query.filter(LedgerVoice.entry_id.in_(entry_ids)).delete(synchronize_session=False)

    def day_sums(rows):
        plus = sum(r.amount_rs for r in rows if r.kind == 'plus')
        minus = sum(r.amount_rs for r in rows if r.kind == 'minus')
        return dict(plus=plus, minus=minus, net=plus - minus)

    def group_full(rows):
        """Date-wise groups with a running balance after every entry."""
        groups, running = [], 0
        for row in rows:
            running += row.amount_rs if row.kind == 'plus' else -row.amount_rs
            row.running = running
            if not groups or groups[-1]['day'] != row.day:
                groups.append(dict(day=row.day, rows=[]))
            groups[-1]['rows'].append(row)
        for group in groups:
            group.update(day_sums(group['rows']))
        return groups

    def day_label(day):
        return day.strftime('%d %b %Y')

    def table_rows(row, c):
        """A 25-character row (fits a phone without wrapping), with the details on their own line below.

        Details go underneath so long or Urdu text can never push the columns out of line.
        """
        kind = c['plus_short'] if row.kind == 'plus' else c['minus_short']
        amount = ('−' if row.kind == 'plus' else '+') + rs(row.amount_rs)
        lines = [f"{row.day.strftime('%d/%m/%y')} {kind:<5} {amount:>10}"]
        note = ((row.note or '') + (' 🎤' if getattr(row, 'has_voice', False) else '')).strip()
        if note:
            lines.append(f'  ↳ {note}')
        return lines

    def balance_line(total, c):
        return f'*{c["total"]}: {c["rs"]} {shown(total)} ({balance_word(total, c)})*'

    def whatsapp_text(user, book, rows, day, c, link=''):
        """WhatsApp message with the entries in a monospace table.

        Balance (+ receivable / − payable) is at the top and the bottom. If the message gets too long,
        the oldest rows are dropped; totals always stay.
        """
        total = totals(user).get(book.id, 0)
        sums = day_sums(rows)
        head = [f'*{c["wa_head"]}: {book.name}*', f'{c["wa_from"]}: {user.name}',
                f'{c["date"]}: {day_label(day)}' if day else c['full'], balance_line(total, c), '']
        if link:
            head[-1:] = [f'{c["wa_link"]}:', link, '']
        header = [f"{c['col_date']:<8} {c['col_kind']:<5} {c['col_amt']:>10}", '─' * 25]
        body = [table_rows(r, c) for r in rows]
        foot = [f'{c["day_in"]}: {c["rs"]} {rs(sums["plus"])}',
                f'{c["day_out"]}: {c["rs"]} {rs(sums["minus"])}']
        if day:
            foot.append(f'{c["day_net"]}: {c["rs"]} {shown(sums["net"])}')
        foot += [balance_line(total, c), '— Rakhza']
        dropped = 0
        while True:
            more = [c['wa_more'].format(n=dropped)] if dropped else []
            table = ['```'] + header + [line for lines in body for line in lines] + ['```', ''] if body else []
            text = '\n'.join(head + more + table + foot)
            if not body or len(quote(text)) <= WA_MAX:
                return text
            body.pop(0)
            dropped += 1

    def back_to(book, day=None, full=False):
        if full:
            return url_for('ledger', lg=book.id, view='all')
        return url_for('ledger', lg=book.id, day=day.isoformat() if day else None)

    @app.context_processor
    def ledger_copy():
        user = shop()
        n = Ledger.query.filter_by(user_id=user.id, active=True).count() if user else 0
        return dict(led=copy(), ledger_n=n, ledger_signed=shown, ledger_rs=rs,
                    ledger_word=lambda total: balance_word(total, copy()))

    @app.get('/ledger')
    def ledger():
        user = shop()
        if not user:
            return redirect(url_for('login'))
        c = copy()
        books = ledgers_of(user)
        if not books:
            return render_template('ledger.html', heading=c['title'], books=[], book=None)
        want = request.args.get('lg', type=int)
        book = next((b for b in books if b.id == want), books[0])
        all_totals = totals(user)
        for b in books:
            b.total = all_totals.get(b.id, 0)
        now_day = today()
        full = request.args.get('view') == 'all'
        day = parse_day(request.args.get('day'), now_day) or now_day
        if full:
            groups = group_full(ordered(live(book)))
            rows, sums = [], None
        else:
            groups = []
            rows = ordered(live(book).filter_by(day=day))
            sums = day_sums(rows)
        return render_template(
            'ledger.html', heading=book.name, books=books, book=book, full=full, day=day,
            day_text=day_label(day), today=now_day, rows=rows, sums=sums, groups=groups,
            total=book.total, wa_phone=session.get('ledger_wa', ''),
            any_entries=live(book).limit(1).count() > 0, room=len(books) < MAX_LEDGERS)

    @app.post('/ledger/new')
    def ledger_new():
        user = shop()
        if not user:
            return redirect(url_for('login'))
        c = copy()
        books = ledgers_of(user)
        if len(books) >= MAX_LEDGERS:
            flash(c['full_10'])
            return redirect(url_for('ledger'))
        name = clean_name(request.form.get('name'))
        if not valid_name(user, name):
            flash(c['bad_name'])
            return redirect(url_for('ledger', lg=books[0].id) if books else url_for('ledger'))
        book = Ledger(user_id=user.id, name=name, created_at=now(), active=True)
        db.session.add(book)
        db.session.commit()
        log.info('ledger new id=%s user=%s', book.id, user.id)
        flash(c['created'], 'ok')
        return redirect(url_for('ledger', lg=book.id))

    @app.post('/ledger/<int:lid>/rename')
    def ledger_rename(lid):
        user = shop()
        if not user:
            return redirect(url_for('login'))
        book = own_ledger(lid)
        c = copy()
        name = clean_name(request.form.get('name'))
        if not valid_name(user, name, skip_id=book.id):
            flash(c['bad_name'])
        else:
            book.name = name
            db.session.commit()
            flash(c['renamed'], 'ok')
        return redirect(url_for('ledger', lg=book.id))

    @app.post('/ledger/<int:lid>/delete')
    def ledger_delete(lid):
        user = shop()
        if not user:
            return redirect(url_for('login'))
        book = own_ledger(lid)
        book.active = False
        drop_voice(list(db.session.scalars(db.select(LedgerEntry.id).where(LedgerEntry.ledger_id == book.id))))
        LedgerEntry.query.filter_by(ledger_id=book.id).update({LedgerEntry.active: False}, synchronize_session=False)
        db.session.commit()
        log.info('ledger delete id=%s user=%s', book.id, user.id)
        flash(copy()['deleted'], 'ok')
        return redirect(url_for('ledger'))

    @app.post('/ledger/add')
    def ledger_add():
        user = shop()
        if not user:
            return redirect(url_for('login'))
        book = form_ledger()
        c = copy()
        f = request.form
        kind = f.get('kind')
        amount = parse_amount(f.get('amount'))
        day = parse_day(f.get('day'), today())
        note = (f.get('note') or '').strip()[:NOTE_MAX] or None
        if kind not in KINDS or amount is None or day is None:
            flash(c['invalid'])
            return redirect(back_to(book, parse_day(f.get('day'), today())))
        voice = read_voice()
        if voice is False:
            flash(c['voice_bad'])
            return redirect(back_to(book, day))
        entry = LedgerEntry(user_id=user.id, ledger_id=book.id, day=day, kind=kind, amount_rs=amount,
                            note=note, created_at=now(), active=True)
        db.session.add(entry)
        if voice:
            db.session.flush()
            data, mime, secs = voice
            db.session.add(LedgerVoice(entry_id=entry.id, user_id=user.id, mime=mime, secs=secs,
                                       data=data, created_at=now()))
        db.session.commit()
        log.info('ledger add kind=%s ledger=%s user=%s voice=%s', kind, book.id, user.id, bool(voice))
        flash(c['added_plus'] if kind == 'plus' else c['added_minus'], 'ok')
        return redirect(back_to(book, day))

    @app.post('/ledger/entry/<int:eid>/remove')
    def ledger_remove(eid):
        user = shop()
        if not user:
            return redirect(url_for('login'))
        row = db.session.get(LedgerEntry, eid)
        if not row or row.user_id != user.id or not row.active:
            abort(404)
        book = own_ledger(row.ledger_id)
        row.active = False
        drop_voice([row.id])
        db.session.commit()
        log.info('ledger remove entry=%s user=%s', row.id, user.id)
        flash(copy()['removed'], 'ok')
        return redirect(back_to(book, row.day, request.form.get('view') == 'all'))

    @app.post('/ledger/whatsapp')
    def ledger_whatsapp():
        user = shop()
        if not user:
            return redirect(url_for('login'))
        book = form_ledger()
        c = copy()
        f = request.form
        full = f.get('scope') == 'all'
        day = None if full else (parse_day(f.get('day'), today()) or today())
        local, intl = wa_number(f.get('phone'))
        if not intl:
            flash(c['wa_bad'])
            return redirect(back_to(book, day, full))
        session['ledger_wa'] = local
        rows = ordered(live(book)) if full else ordered(live(book).filter_by(day=day))
        text = whatsapp_text(user, book, rows, day, c, share_link(user, book, day) if rows else '')
        log.info('ledger whatsapp scope=%s rows=%s ledger=%s user=%s', 'all' if full else 'day', len(rows), book.id, user.id)
        return redirect(f'https://wa.me/{intl}?text={quote(text)}')

    def share_link(user, book, day):
        """A private read-only link for this ledger (one date or all), valid SHARE_DAYS days.

        An unexpired link for the same ledger and date is reused, so sending twice gives the same link.
        """
        if LedgerShare is None:
            return ''
        moment = now()
        share = LedgerShare.query.filter(LedgerShare.ledger_id == book.id, LedgerShare.day == day,
                                         LedgerShare.expires_at > moment + timedelta(days=7)).first()
        if share is None:
            share = LedgerShare(token=secrets.token_urlsafe(16), user_id=user.id, ledger_id=book.id, day=day,
                                lang=getattr(g, 'lang', 'en'), created_at=moment,
                                expires_at=moment + timedelta(days=SHARE_DAYS))
            db.session.add(share)
            db.session.commit()
        path = url_for('ledger_shared', token=share.token)
        base = (app.config.get('PUBLIC_BASE_URL') or '').strip().rstrip('/')
        return base + path if base else url_for('ledger_shared', token=share.token, _external=True)

    def open_share(token):
        share = LedgerShare.query.filter_by(token=token).first() if LedgerShare is not None else None
        if not share:
            return None, None
        expires = share.expires_at if share.expires_at.tzinfo else share.expires_at.replace(tzinfo=now().tzinfo)
        book = db.session.get(Ledger, share.ledger_id)
        if expires <= now() or not book or not book.active:
            return None, None
        return share, book

    @app.get('/l/<token>')
    def ledger_shared(token):
        share, book = open_share(token)
        c = LEDGER.get(share.lang if share else getattr(g, 'lang', 'en'), LEDGER['en'])
        if not share:
            return render_template('ledger_shared.html', heading=c['wa_head'], c=c, gone=True), 410
        owner = db.session.get(app.extensions['rakhza_user_model'], share.user_id)
        q = live(book) if share.day is None else live(book).filter_by(day=share.day)
        rows = ordered(q)
        if share.day is None:
            group_full(rows)  # sets row.running
        signed_total = sum(r.amount_rs if r.kind == 'plus' else -r.amount_rs for r in live(book))
        until = share.expires_at.astimezone(PKT).strftime('%d %b %Y') if share.expires_at.tzinfo else share.expires_at.strftime('%d %b %Y')
        return render_template('ledger_shared.html', heading=book.name, c=c, gone=False, share=share, book=book,
                               owner=owner, rows=rows, full=share.day is None, sums=day_sums(rows),
                               total=signed_total, word=balance_word(signed_total, c),
                               day_text=day_label(share.day) if share.day else '', until=until, rs=rs, shown=shown)

    @app.get('/l/<token>/voice/<int:eid>')
    def ledger_shared_voice(token, eid):
        share, book = open_share(token)
        row = db.session.get(LedgerEntry, eid) if share else None
        if (not row or row.ledger_id != book.id or not row.active
                or (share.day is not None and row.day != share.day)):
            abort(404)
        voice = LedgerVoice.query.filter_by(entry_id=eid).first()
        if not voice:
            abort(404)
        resp = make_response(voice.data)
        resp.headers['Content-Type'] = voice.mime
        resp.headers['Content-Disposition'] = 'inline'
        return resp.make_conditional(request, accept_ranges=True, complete_length=len(voice.data))

    @app.get('/ledger/voice/<int:eid>')
    def ledger_voice(eid):
        user = shop()
        row = db.session.get(LedgerEntry, eid) if user else None
        if not row or row.user_id != user.id or not row.active:
            abort(404)
        voice = LedgerVoice.query.filter_by(entry_id=eid, user_id=user.id).first()
        if not voice:
            abort(404)
        resp = make_response(voice.data)
        resp.headers['Content-Type'] = voice.mime
        resp.headers['Content-Disposition'] = 'inline'
        # Safari only plays audio when the server answers byte-range requests.
        return resp.make_conditional(request, accept_ranges=True, complete_length=len(voice.data))
