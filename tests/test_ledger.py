"""Ledgers: up to 10 named ledgers, each with its own plus / minus entries, dates and total."""
import re
from datetime import date, timedelta
from urllib.parse import unquote

from main import Ledger, LedgerEntry, User, db, now
from ledger import PKT, parse_amount, wa_number
from test_signup import app, client, signup, token  # noqa: F401  (fixtures)


def money(v):
    return f'Rs <bdi lang="en" dir="ltr">{v}</bdi>'


def today():
    return now().astimezone(PKT).date()


def new_ledger(client, name):
    r = client.post('/ledger/new', data=dict(name=name, csrf_token=token(client, '/ledger')))
    if 'Ledger created.' not in client.get(r.location).text:  # reading the page also clears the flash
        return None
    return int(re.search(r'lg=(\d+)', r.location).group(1))


def add(client, lg, kind='plus', amount='500', day=None, note=''):
    data = dict(lg=lg, kind=kind, amount=amount, note=note, csrf_token=token(client, '/ledger'))
    if day is not None:
        data['day'] = day.isoformat() if isinstance(day, date) else day
    return client.post('/ledger/add', data=data)


def page(client, lg, **args):
    query = '&'.join(f'{k}={v}' for k, v in args.items())
    return client.get(f'/ledger?lg={lg}' + ('&' + query if query else '')).text


def test_ledger_needs_login_and_active_account(client, app):
    assert client.get('/ledger').status_code == 302
    signup(client)
    first = client.get('/ledger')
    assert first.status_code == 200 and 'Give your first ledger a name' in first.text
    with app.app_context():
        User.query.one().trial_ends_at = now() - timedelta(seconds=1)
        db.session.commit()
    ended = client.get('/ledger')
    assert ended.status_code == 302 and ended.location.endswith('/upgrade')


def test_each_named_ledger_has_its_own_entries_and_total(client):
    signup(client)
    umair = new_ledger(client, 'Umair')
    nouman = new_ledger(client, 'Nouman')
    assert umair and nouman and umair != nouman
    add(client, umair, 'plus', '1,500', note='Umair paid')
    add(client, umair, 'minus', '400', note='Umair took goods')
    add(client, nouman, 'minus', '2000', note='Nouman loan')
    u = page(client, umair)
    assert '<h1 class="hero-title led-name">Umair</h1>' in u and '<title>Rakhza · Umair</title>' in u
    assert money('−1,100') in u and 'Umair paid' in u and 'Nouman loan' not in u
    n = page(client, nouman)
    assert '<h1 class="hero-title led-name">Nouman</h1>' in n
    assert money('+2,000') in n and 'Nouman loan' in n and 'Umair paid' not in n
    # dropdown lists every ledger with its own total
    assert f'<option value="{umair}">Umair · Rs −1,100</option>' in n
    assert f'<option value="{nouman}" selected>Nouman · Rs +2,000</option>' in n
    assert '2 of 10 ledgers' in n and 'data-auto-submit' in n


def test_entries_are_kept_per_date(client):
    signup(client)
    lg = new_ledger(client, 'Makhdoom')
    t = today()
    y = t - timedelta(days=1)
    add(client, lg, 'plus', '100', day=y, note='yesterday-in')
    add(client, lg, 'plus', '700', day=t, note='today-in')
    on_y = page(client, lg, day=y.isoformat())
    assert 'yesterday-in' in on_y and 'today-in' not in on_y
    on_t = page(client, lg)
    assert 'today-in' in on_t and 'yesterday-in' not in on_t
    assert money('−800') in on_t  # total covers all dates of this ledger


def test_full_ledger_is_date_wise_with_running_balance(client):
    signup(client)
    lg = new_ledger(client, 'Umair')
    t = today()
    add(client, lg, 'plus', '300', day=t, note='third')
    add(client, lg, 'plus', '1000', day=t - timedelta(days=5), note='first')
    add(client, lg, 'minus', '200', day=t - timedelta(days=2), note='second')
    full = page(client, lg, view='all')
    assert full.index('first') < full.index('second') < full.index('third')
    assert '−1,000' in full and '−800' in full and '−1,100' in full  # running balance
    assert full.rindex(money('−1,100')) > full.index('third')  # total at the end
    assert 'Umair · Receivable' in full and 'Send full ledger' in full


def test_ten_ledgers_max_and_names_must_differ(client, app):
    signup(client)
    ids = [new_ledger(client, f'Person {i}') for i in range(10)]
    assert all(ids)
    assert new_ledger(client, 'Eleventh') is None
    assert 'already have 10 ledgers' in client.get('/ledger').text
    with app.app_context():
        assert Ledger.query.filter_by(active=True).count() == 10
    client.post(f'/ledger/{ids[0]}/delete', data={'csrf_token': token(client, '/ledger')})
    assert new_ledger(client, 'person 5') is None  # same name, different case
    assert new_ledger(client, '   ') is None
    assert new_ledger(client, 'x' * 41) is None
    assert new_ledger(client, 'Eleventh')


def test_rename_and_delete_ledger(client, app):
    signup(client)
    a = new_ledger(client, 'Umair')
    new_ledger(client, 'Nouman')
    add(client, a, 'plus', '50')
    client.post(f'/ledger/{a}/rename', data=dict(name='Umair Khan', csrf_token=token(client, '/ledger')))
    assert '<h1 class="hero-title led-name">Umair Khan</h1>' in page(client, a)
    client.post(f'/ledger/{a}/rename', data=dict(name='nouman', csrf_token=token(client, '/ledger')))
    assert '<h1 class="hero-title led-name">Umair Khan</h1>' in page(client, a)  # name taken, unchanged
    client.post(f'/ledger/{a}/delete', data={'csrf_token': token(client, '/ledger')})
    assert 'Umair Khan' not in client.get(f'/ledger?lg={a}').text
    with app.app_context():
        assert LedgerEntry.query.filter_by(active=True).count() == 0
    assert '<h1 class="hero-title led-name">Nouman</h1>' in client.get('/ledger').text
    assert client.post('/ledger/add', data=dict(lg=a, kind='plus', amount='5',
                                                 csrf_token=token(client, '/ledger'))).status_code == 404


def test_bad_entries_rejected(client, app):
    signup(client)
    lg = new_ledger(client, 'Umair')
    for amount in ('0', '-5', 'abc', '', '1.5', '9999999999'):
        add(client, lg, 'plus', amount)
    add(client, lg, 'other', '50')
    add(client, lg, 'plus', '50', day=today() + timedelta(days=1))
    with app.app_context():
        assert LedgerEntry.query.count() == 0
    assert parse_amount('1,234') == 1234 and parse_amount('0') is None


def test_ledgers_are_private_to_each_shop(client, app):
    signup(client)
    mine = new_ledger(client, 'Umair')
    add(client, mine, 'plus', '900')
    with app.app_context():
        entry = LedgerEntry.query.one().id
    client.post('/logout', data={'csrf_token': token(client, '/dashboard')})
    signup(client, phone='03007654321')
    t = token(client, '/ledger')
    other_view = client.get(f'/ledger?lg={mine}')
    assert other_view.status_code == 200 and 'led-name">Umair' not in other_view.text and 'Rs −900' not in other_view.text
    assert client.post('/ledger/add', data=dict(lg=mine, kind='plus', amount='5', csrf_token=t)).status_code == 404
    assert client.post(f'/ledger/entry/{entry}/remove', data={'csrf_token': t}).status_code == 404
    assert client.post(f'/ledger/{mine}/delete', data={'csrf_token': t}).status_code == 404
    assert client.post(f'/ledger/{mine}/rename', data={'name': 'x', 'csrf_token': t}).status_code == 404


def test_remove_entry_changes_only_that_ledger_total(client):
    signup(client)
    a = new_ledger(client, 'Umair')
    b = new_ledger(client, 'Nouman')
    add(client, a, 'plus', '900')
    add(client, a, 'plus', '100')
    add(client, b, 'plus', '40')
    eid = int(re.search(r'/ledger/entry/(\d+)/remove', page(client, a)).group(1))
    r = client.post(f'/ledger/entry/{eid}/remove', data={'csrf_token': token(client, '/ledger')})
    assert r.status_code == 302 and f'lg={a}' in r.location
    assert money('−100') in page(client, a) and money('−40') in page(client, b)


def test_old_unnamed_entries_are_kept_in_a_default_ledger(client, app):
    signup(client)
    with app.app_context():
        user = User.query.one()
        db.session.add(LedgerEntry(user_id=user.id, ledger_id=None, day=today(), kind='plus',
                                   amount_rs=250, note='before names', created_at=now(), active=True))
        db.session.commit()
    html = client.get('/ledger').text
    assert '<h1 class="hero-title led-name">My ledger</h1>' in html and 'before names' in html


def test_whatsapp_export_uses_ledger_name(client):
    signup(client)
    lg = new_ledger(client, 'Umair')
    other = new_ledger(client, 'Nouman')
    t = today()
    add(client, lg, 'plus', '1200', day=t, note='Ali paid')
    add(client, lg, 'minus', '200', day=t - timedelta(days=1), note='Tea')
    add(client, other, 'plus', '5', note='not-in-umair')
    data = dict(lg=lg, phone='0300 1112223', scope='day', day=t.isoformat(), csrf_token=token(client, '/ledger'))
    r = client.post('/ledger/whatsapp', data=data)
    assert r.status_code == 302 and r.location.startswith('https://wa.me/923001112223?text=')
    text = unquote(r.location.split('text=', 1)[1])
    assert text.startswith('*Ledger: Umair*') and 'From: Demo User' in text
    assert 'Ali paid' in text and 'Tea' not in text and 'not-in-umair' not in text
    assert 'Day net: Rs −1,200' in text
    assert text.count('*Balance: Rs −1,000 (Receivable)*') == 2  # top and bottom
    table = text.split('```')[1].strip().splitlines()
    assert table[0].split() == ['Date', 'Dr/Cr', 'Amount'] and set(table[1]) == {'─'}
    assert table[2].split() == [t.strftime('%d/%m/%y'), 'Dr', '−1,200'] and table[3].strip() == '↳ Ali paid'
    assert 'value="03001112223"' in page(client, lg)  # number remembered
    data.update(scope='all', csrf_token=token(client, '/ledger'))
    text = unquote(client.post('/ledger/whatsapp', data=data).location.split('text=', 1)[1])
    assert text.index('Tea') < text.index('Ali paid') and 'Balance: Rs −1,000 (Receivable)' in text
    assert '\n  ↳ Tea\n' in text and 'Credit (Cr): Rs 200' in text and all(len(l) <= 25 for l in text.split('```')[1].strip().splitlines() if not l.startswith('  ↳'))


def test_whatsapp_bad_number_and_long_ledger(client):
    signup(client)
    lg = new_ledger(client, 'Umair')
    bad = client.post('/ledger/whatsapp', data=dict(lg=lg, phone='12345', scope='day', csrf_token=token(client, '/ledger')))
    assert bad.status_code == 302 and 'wa.me' not in bad.location
    assert 'WhatsApp number must be' in client.get(bad.location).text
    for i in range(150):
        add(client, lg, 'plus', '10', note=f'sale number {i:03d}')
    r = client.post('/ledger/whatsapp', data=dict(lg=lg, phone='03001112223', scope='all', csrf_token=token(client, '/ledger')))
    assert len(r.location) < 4200
    text = unquote(r.location.split('text=', 1)[1])
    assert 'earlier entries not shown' in text and 'sale number 149' in text and 'Balance: Rs −1,500 (Receivable)' in text
    assert wa_number('+923001112223') == ('03001112223', '923001112223')


def test_urdu_ledger_and_tab(client):
    signup(client)
    client.get('/language/ur?page=ledger')
    assert 'اپنے پہلے کھاتے کا نام' in client.get('/ledger').text
    lg = new_ledger(client, 'عمیر')
    html = page(client, lg)
    assert 'عمیر' in html and 'dir="rtl"' in html and 'data-kb="ur"' in html
    assert 'href="/ledger"' in client.get('/stock').text


def test_payable_balance_and_urdu_wording(client):
    signup(client)
    lg = new_ledger(client, 'Nouman')
    add(client, lg, 'minus', '800', note='loan')
    html = page(client, lg)
    assert money('+800') in html and 'Payable' in html and '+ I received (Credit)' in html and '− I paid (Debit)' in html
    r = client.post('/ledger/whatsapp', data=dict(lg=lg, phone='03001112223', scope='all', csrf_token=token(client, '/ledger')))
    assert 'Balance: Rs +800 (Payable)' in unquote(r.location.split('text=', 1)[1])
    client.get('/language/ur?page=ledger')
    ur = page(client, lg)
    assert 'تاریخِ اندراج' in ur and 'اندراج بتاریخ' not in ur
    assert 'واجب الادا' in ur and '− میں نے ادا کیا (نام)' in ur and '+ میں نے وصول کیا (جمع)' in ur


def test_new_ledger_opens_in_a_dialog_next_to_the_dropdown(client):
    signup(client)
    first = new_ledger(client, 'Umair')
    html = page(client, first)
    row = html.split('class="led-switch-row"', 1)[1].split('</div>', 1)[0]
    assert 'led-select' in row and 'data-open-dialog="led-new-dialog"' in row
    assert '<dialog id="led-new-dialog"' in html and 'action="/ledger/new"' in html
    r = client.post('/ledger/new', data=dict(name='Nouman', csrf_token=token(client, '/ledger')))
    fresh = client.get(r.location).text
    assert '<h1 class="hero-title led-name">Nouman</h1>' in fresh and 'No entries yet' in fresh


def test_balance_heading_is_receivable_payable_or_settled(client):
    signup(client)
    lg = new_ledger(client, 'Umair')
    label = lambda: re.search(r'class="led-total-label">([^<]+)<', page(client, lg)).group(1)
    assert label() == 'Settled'
    add(client, lg, 'plus', '500')
    assert label() == 'Receivable'
    add(client, lg, 'minus', '1300')
    assert label() == 'Payable'
    client.get('/language/ur?page=ledger')
    assert label() == 'واجب الادا'


def test_umair_scenario(client):
    """I paid 2000 for Umair, he paid 5000 for me, I gave him 6000: he owes me 3000."""
    signup(client)
    lg = new_ledger(client, 'Umair')
    label = lambda: re.search(r'class="led-total-label">([^<]+)<', page(client, lg)).group(1)
    add(client, lg, 'plus', '2000', note='Restaurant, I paid')
    assert money('−2,000') in page(client, lg) and label() == 'Receivable'
    add(client, lg, 'minus', '5000', note='Online products, he paid')
    assert money('+3,000') in page(client, lg) and label() == 'Payable'
    add(client, lg, 'plus', '6000', note='I gave back')
    assert money('−3,000') in page(client, lg) and label() == 'Receivable'


WEBM = b'\x1a\x45\xdf\xa3' + b'\x00' * 2000  # starts like a real WebM recording


def add_voice(client, lg, data, kind='plus', amount='300', note='', secs='7', name='voice-note.webm'):
    from io import BytesIO
    return client.post('/ledger/add', content_type='multipart/form-data', data=dict(
        lg=str(lg), kind=kind, amount=amount, note=note, voice_secs=secs,
        voice=(BytesIO(data), name), csrf_token=token(client, '/ledger')))


def test_voice_note_saved_and_played_back(client, app):
    from main import LedgerVoice
    signup(client)
    lg = new_ledger(client, 'Umair')
    assert add_voice(client, lg, WEBM, note='').status_code == 302
    add(client, lg, 'minus', '50', note='typed only')
    html = page(client, lg)
    assert html.count('class="led-voice"') == 1  # only the voice entry gets a player
    src = re.search(r'class="led-voice" controls preload="none" src="([^"]+)"', html).group(1)
    r = client.get(src)
    assert r.status_code == 200 and r.mimetype == 'audio/webm' and r.data == WEBM
    part = client.get(src, headers={'Range': 'bytes=0-3'})
    assert part.status_code == 206 and part.data == WEBM[:4]  # Safari needs byte ranges
    with app.app_context():
        assert LedgerVoice.query.one().secs == 7
    assert 'enctype="multipart/form-data"' in html and 'data-voice' in html
    text = unquote(client.post('/ledger/whatsapp', data=dict(lg=lg, phone='03001112223', scope='all',
                                                             csrf_token=token(client, '/ledger'))).location.split('text=', 1)[1])
    assert '−300\n  ↳ 🎤' in text and 'typed only' in text


def test_voice_note_is_private(client):
    signup(client)
    lg = new_ledger(client, 'Umair')
    add_voice(client, lg, WEBM)
    src = re.search(r'src="(/ledger/voice/\d+)"', page(client, lg)).group(1)
    client.post('/logout', data={'csrf_token': token(client, '/dashboard')})
    assert client.get(src).status_code == 404  # logged out
    signup(client, phone='03007654321')
    assert client.get(src).status_code == 404  # another shop


def test_bad_or_huge_voice_rejected_and_other_forms_stay_small(client, app):
    signup(client)
    lg = new_ledger(client, 'Umair')
    png = add_voice(client, lg, b'\x89PNG\r\n\x1a\n' + b'0' * 100, name='x.webm')
    assert png.status_code == 302 and 'could not be saved' in client.get(png.location).text
    assert add_voice(client, lg, WEBM[:4] + b'0' * 700_000).status_code == 302  # over 700 KB: refused politely
    assert add_voice(client, lg, WEBM[:4] + b'0' * 1_000_000).status_code == 413  # far too big: refused at the door
    with app.app_context():
        assert LedgerEntry.query.count() == 0
    big = client.post('/ledger/new', data=dict(name='x' * 20_000, csrf_token=token(client, '/ledger')))
    assert big.status_code == 413  # the 16 KB limit still applies everywhere else


def test_removing_entry_or_ledger_deletes_voice(client, app):
    from main import LedgerVoice
    signup(client)
    a = new_ledger(client, 'Umair')
    b = new_ledger(client, 'Nouman')
    add_voice(client, a, WEBM)
    add_voice(client, b, WEBM)
    eid = int(re.search(r'/ledger/entry/(\d+)/remove', page(client, a)).group(1))
    client.post(f'/ledger/entry/{eid}/remove', data={'csrf_token': token(client, '/ledger')})
    client.post(f'/ledger/{b}/delete', data={'csrf_token': token(client, '/ledger')})
    with app.app_context():
        assert LedgerVoice.query.count() == 0


def test_csp_allows_recorded_audio(client):
    assert "media-src 'self' blob:" in client.get('/login').headers['Content-Security-Policy']


def test_whatsapp_link_opens_table_and_plays_voice(client, app):
    from datetime import timedelta as td
    from main import LedgerShare
    signup(client)
    lg = new_ledger(client, 'Umair')
    other = new_ledger(client, 'Nouman')
    add_voice(client, lg, WEBM, note='bricks')
    add(client, lg, 'minus', '500', note='cash back')
    add_voice(client, other, WEBM, note='not shared')
    send = lambda: unquote(client.post('/ledger/whatsapp', data=dict(lg=lg, phone='03001112223', scope='all',
                                                                    csrf_token=token(client, '/ledger'))).location.split('text=', 1)[1])
    text = send()
    link = re.search(r'(https?://\S+/l/[\w-]+)', text).group(1)
    assert 'Full table and voice notes' in text and link in send()  # same link when sent again
    path = '/l/' + link.rsplit('/l/', 1)[1]
    viewer = app.test_client()  # the other person: not logged in
    html = viewer.get(path).text
    assert 'Umair' in html and 'bricks' in html and 'cash back' in html and 'not shared' not in html
    assert '<table class="share-table">' in html and html.count('<audio') == 1
    src = re.search(r'<audio controls preload="none" src="([^"]+)"', html).group(1)
    assert viewer.get(src).data == WEBM
    with app.app_context():
        from main import LedgerVoice, LedgerEntry
        stranger = LedgerEntry.query.filter_by(note='not shared').one().id
    assert viewer.get(src.rsplit('/', 1)[0] + f'/{stranger}').status_code == 404  # other ledger's note
    assert viewer.get('/l/not-a-real-token').status_code == 410
    with app.app_context():
        share = LedgerShare.query.one()
        share.expires_at = share.expires_at - td(days=31)
        db.session.commit()
    assert viewer.get(path).status_code == 410 and viewer.get(src).status_code == 404
