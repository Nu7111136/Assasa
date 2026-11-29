"""Free phone verification: the shop sends *us* a WhatsApp message.

After signup the shop taps "Verify on WhatsApp". WhatsApp opens with "RAKHZA 123456" typed to our
verification number; they tap Send. Meta's WhatsApp Cloud API posts that incoming message to
/whatsapp/webhook. If the code belongs to an account *and* the message came from that account's own
phone number, the account is marked verified. Incoming messages cost nothing; we never pay for an OTP.

Off until WHATSAPP_VERIFY_NUMBER, WHATSAPP_VERIFY_TOKEN and WHATSAPP_APP_SECRET are set.
WHATSAPP_TOKEN + WHATSAPP_PHONE_ID are optional: with them we reply "verified" inside the free
customer-service window.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import urllib.request
from urllib.parse import quote

import segno
from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

log = logging.getLogger('rakhza')
CODE_RE = re.compile(r'RAKHZA\s*[-:]?\s*(\d{6})', re.I)
GRAPH = 'https://graph.facebook.com'

TEXT = {
    'en': dict(
        title='Confirm your WhatsApp number', banner='Confirm your WhatsApp number', banner_go='Confirm now',
        lead='Just send us one WhatsApp message from {phone}. That proves the number is yours and saves it '
             'to your Rakhza account. It is free and takes 10 seconds.',
        step1='Tap the green button. WhatsApp opens with the message already written.',
        step2='Tap Send in WhatsApp. Do not change the message.',
        step3='Come back here. Your account gets a green Verified tick by itself.',
        button='Verify on WhatsApp', waiting='Waiting for your message…',
        wrong_phone='Send it from the same number you signed up with: {phone}.',
        qr='On a computer? Scan this code with your phone camera. WhatsApp opens with the message ready; tap Send.',
        wrong_from='We got your message from {got}, but this account is {mine}. Send it from the WhatsApp on '
                   '{mine}. Two WhatsApps on one phone? Open the one on {mine}, find the chat with Rakhza and '
                   'send the code shown above.',
        business='Using WhatsApp Business? Open it there',
        skip='Skip for now', done='Your WhatsApp number is verified.', already='Your number is already verified.',
        reply='Rakhza: your number is verified ✅. You can go back to the app.',
    ),
    'ur': dict(
        title='اپنا واٹس ایپ نمبر تصدیق کریں', banner='اپنا واٹس ایپ نمبر تصدیق کریں', banner_go='ابھی تصدیق کریں',
        lead='بس {phone} سے ہمیں ایک واٹس ایپ پیغام بھیجیں۔ اس سے ثابت ہوتا ہے کہ نمبر آپ کا ہے اور یہ آپ کے '
             'رکھزا اکاؤنٹ میں محفوظ ہو جاتا ہے۔ یہ مفت ہے اور 10 سیکنڈ لگتے ہیں۔',
        step1='سبز بٹن دبائیں۔ واٹس ایپ پیغام لکھا ہوا کھلے گا۔',
        step2='واٹس ایپ میں بھیجیں دبائیں۔ پیغام نہ بدلیں۔',
        step3='یہاں واپس آئیں۔ آپ کے اکاؤنٹ پر خود سبز "تصدیق شدہ" نشان لگ جائے گا۔',
        button='واٹس ایپ پر تصدیق کریں', waiting='آپ کے پیغام کا انتظار ہے…',
        wrong_phone='اسی نمبر سے بھیجیں جس سے اکاؤنٹ بنایا تھا: {phone}۔',
        qr='کمپیوٹر پر ہیں؟ فون کے کیمرے سے یہ کوڈ اسکین کریں۔ واٹس ایپ پیغام کے ساتھ کھلے گا، بھیجیں دبائیں۔',
        wrong_from='آپ کا پیغام {got} سے آیا، لیکن یہ اکاؤنٹ {mine} کا ہے۔ {mine} والے واٹس ایپ سے بھیجیں۔ '
                   'ایک فون پر دو واٹس ایپ ہیں؟ {mine} والا کھولیں، رکھزا کی چیٹ میں اوپر والا کوڈ بھیجیں۔',
        business='واٹس ایپ بزنس استعمال کرتے ہیں؟ وہاں کھولیں',
        skip='ابھی نہیں', done='آپ کا واٹس ایپ نمبر تصدیق ہو گیا۔', already='آپ کا نمبر پہلے سے تصدیق شدہ ہے۔',
        reply='Rakhza: آپ کا نمبر تصدیق ہو گیا ✅۔ اب ایپ پر واپس جائیں۔',
    ),
}


def local_phone(wa_id):
    """Meta sends '923001234567'; accounts store '03001234567'."""
    digits = re.sub(r'\D', '', wa_id or '')
    return '0' + digits[2:] if digits.startswith('92') and len(digits) == 12 else None


def masked(phone):
    """'03001234567' -> '0300•••4567' so the page can say which number a code came from."""
    return f'{phone[:4]}•••{phone[-4:]}' if phone and len(phone) >= 8 else '•••'


def signature_ok(secret, body, header):
    if not secret or not header or not header.startswith('sha256='):
        return False
    expected = hmac.new(secret.encode('utf-8'), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len('sha256='):])


def incoming_texts(payload):
    """(from, text) for every text message in a WhatsApp webhook payload."""
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            value = change.get('value') or {}
            for msg in value.get('messages') or []:
                if msg.get('type') == 'text':
                    yield msg.get('from', ''), (msg.get('text') or {}).get('body', '')


def register_verify(app, db, User, now, csrf=None):
    cfg = app.config
    for key, default in (('WHATSAPP_VERIFY_NUMBER', ''), ('WHATSAPP_VERIFY_TOKEN', ''), ('WHATSAPP_APP_SECRET', ''),
                         ('WHATSAPP_TOKEN', ''), ('WHATSAPP_PHONE_ID', ''), ('WHATSAPP_GRAPH_VERSION', 'v23.0')):
        cfg.setdefault(key, os.getenv(key, default).strip())

    def enabled():
        return bool(re.fullmatch(r'[1-9][0-9]{9,14}', cfg['WHATSAPP_VERIFY_NUMBER'])
                    and cfg['WHATSAPP_VERIFY_TOKEN'] and cfg['WHATSAPP_APP_SECRET'])

    app.extensions['rakhza_verify_enabled'] = enabled

    def copy():
        return TEXT[getattr(g, 'lang', 'en')]

    def code_for(user):
        if not user.verify_code:
            user.verify_code = f'{secrets.randbelow(1_000_000):06d}'
            db.session.commit()
        return user.verify_code

    def reply(to, text):
        """Free reply inside the 24-hour window the shop just opened. Optional; failures are only logged."""
        token, phone_id = cfg['WHATSAPP_TOKEN'], cfg['WHATSAPP_PHONE_ID']
        if not token or not phone_id:
            return
        body = json.dumps({'messaging_product': 'whatsapp', 'to': to, 'type': 'text',
                           'text': {'body': text}}).encode('utf-8')
        req = urllib.request.Request(f"{GRAPH}/{cfg['WHATSAPP_GRAPH_VERSION']}/{phone_id}/messages", data=body,
                                     headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as err:  # never let a reply failure break verification
            log.warning('whatsapp reply failed: %s', err)

    @app.context_processor
    def verify_context():
        user = getattr(g, 'user', None)
        show = bool(user and enabled() and not user.phone_verified_at and request.endpoint != 'verify_phone')
        return dict(verify_banner=show, vtext=copy())

    @app.get('/verify')
    def verify_phone():
        user = getattr(g, 'user', None)
        if not user:
            return redirect(url_for('login'))
        c = copy()
        if not enabled():
            return redirect(url_for('dashboard'))
        if user.phone_verified_at:
            return redirect(url_for('dashboard'))
        message = f'RAKHZA {code_for(user)}'
        link = f"https://wa.me/{cfg['WHATSAPP_VERIFY_NUMBER']}?text={quote(message)}"
        qr = segno.make(link, error='m').svg_data_uri(scale=5, border=2)  # data: URI, allowed by img-src
        # Android only (app.js reveals it): opens WhatsApp Business instead of the default WhatsApp.
        business = (f"intent://send/?phone={cfg['WHATSAPP_VERIFY_NUMBER']}&text={quote(message)}"
                    '#Intent;scheme=whatsapp;package=com.whatsapp.w4b;end')
        wrong = c['wrong_from'].format(got=user.verify_wrong_from, mine=user.phone) if user.verify_wrong_from else ''
        return render_template('verify.html', heading=c['title'], v=c, link=link, message=message, phone=user.phone,
                               qr=qr, business=business, wrong=wrong)

    @app.get('/verify/state')
    def verify_state():
        user = getattr(g, 'user', None)
        if not user:
            return jsonify(verified=False), 401
        if user.phone_verified_at:
            return jsonify(verified=True)
        wrong = copy()['wrong_from'].format(got=user.verify_wrong_from, mine=user.phone) if user.verify_wrong_from else ''
        return jsonify(verified=False, wrong=wrong)

    @app.get('/whatsapp/webhook')
    def whatsapp_webhook_check():
        """Meta calls this once when you save the webhook URL in the app dashboard."""
        if not enabled():
            abort(404)
        if (request.args.get('hub.mode') == 'subscribe'
                and hmac.compare_digest(request.args.get('hub.verify_token', ''), cfg['WHATSAPP_VERIFY_TOKEN'])):
            return request.args.get('hub.challenge', ''), 200, {'Content-Type': 'text/plain'}
        abort(403)

    @app.post('/whatsapp/webhook')
    def whatsapp_webhook():
        if not enabled():
            abort(404)
        raw = request.get_data(cache=True)
        if not signature_ok(cfg['WHATSAPP_APP_SECRET'], raw, request.headers.get('X-Hub-Signature-256', '')):
            log.warning('whatsapp webhook bad signature')
            abort(403)
        try:
            payload = json.loads(raw or b'{}')
        except ValueError:
            return 'ok', 200
        for sender, text in incoming_texts(payload):
            found = CODE_RE.search(text or '')
            phone = local_phone(sender)
            if not found or not phone:
                continue
            user = User.query.filter_by(verify_code=found.group(1)).first()
            if not user:
                log.info('whatsapp verify unknown code')
                continue
            if user.phone != phone:
                # Right code, wrong phone: someone forwarded it. The account stays unverified.
                log.info('whatsapp verify phone mismatch user=%s', user.id)
                if not user.phone_verified_at:
                    user.verify_wrong_from = masked(phone)
                    db.session.commit()
                continue
            if not user.phone_verified_at:
                user.phone_verified_at = now()
                user.verify_code = None
                user.verify_wrong_from = None
                db.session.commit()
                log.info('whatsapp verify ok user=%s', user.id)
                reply(sender, TEXT['en']['reply'])
        return 'ok', 200  # always 200 so Meta does not retry

    if csrf is not None:
        csrf.exempt(whatsapp_webhook)
