"""Profile menu: a picture, and settings (name, phone number, MPIN, delete account).

The picture is shrunk in the browser (app.js) before upload and kept in its own table, so pages that
only need to know *whether* there is a picture never load the bytes.
Changing the phone number or MPIN, or deleting the account, needs the current MPIN; five wrong MPINs
lock those actions for 15 minutes, like login.
"""
import logging
import re
import secrets

from flask import abort, flash, g, make_response, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

log = logging.getLogger('rakhza')

PHOTO_MAX_BYTES = 1_500_000           # the browser normally sends ~30 KB; this is the no-JS fallback
PHOTO_REQUEST_MAX = PHOTO_MAX_BYTES + 64_000
SETTINGS_LOCK = '5 per 15 minutes'

TEXT = {
    'en': dict(
        menu='Profile', photo='Upload picture', settings='Settings', verified='Verified',
        not_verified='Not verified', verify_now='Verify now',
        photo_title='Your picture', photo_help='Pick a photo of yourself or your shop. It only shows inside your account.',
        photo_pick='Choose photo', photo_save='Save picture', photo_remove='Remove picture',
        photo_saved='Picture saved.', photo_removed='Picture removed.',
        photo_bad='Please choose a JPG, PNG or WebP photo under 1.5 MB.',
        settings_title='Settings',
        name_title='Your name', name_save='Save name', name_saved='Name saved.', name_bad='Name is required (up to 120 letters).',
        phone_title='Phone number', phone_now='Current number', phone_new='New number',
        phone_help='After changing it, confirm the new number on WhatsApp.',
        phone_save='Change number', phone_saved='Number changed. Confirm the new number on WhatsApp.',
        phone_bad='The new number must be 03XXXXXXXXX and different from the current one.',
        phone_taken='This number already has a Rakhza account.',
        mpin_title='Change MPIN', mpin_current='Current MPIN', mpin_new='New MPIN', mpin_again='New MPIN again',
        mpin_save='Change MPIN', mpin_saved='MPIN changed. Use the new MPIN next time you log in.',
        mpin_bad='New MPIN must be 6 numbers, typed the same twice.',
        wrong_mpin='Current MPIN is not correct.',
        locked='Too many wrong MPINs. Wait 15 minutes and try again.',
        delete_title='Delete account',
        delete_help='This removes your account, stock, ledgers and voice notes for good. It cannot be undone. '
                    'Payment records are kept because the law requires it.',
        delete_save='Delete my account', delete_ask='Delete your Rakhza account and all its records? This cannot be undone.',
        deleted='Your account has been deleted.',
    ),
    'ur': dict(
        menu='پروفائل', photo='تصویر لگائیں', settings='سیٹنگز', verified='تصدیق شدہ',
        not_verified='تصدیق نہیں ہوئی', verify_now='ابھی تصدیق کریں',
        photo_title='آپ کی تصویر', photo_help='اپنی یا اپنی دکان کی تصویر چنیں۔ یہ صرف آپ کے اکاؤنٹ میں نظر آتی ہے۔',
        photo_pick='تصویر چنیں', photo_save='تصویر محفوظ کریں', photo_remove='تصویر ہٹائیں',
        photo_saved='تصویر محفوظ ہو گئی۔', photo_removed='تصویر ہٹا دی گئی۔',
        photo_bad='JPG، PNG یا WebP تصویر چنیں جو 1.5 MB سے چھوٹی ہو۔',
        settings_title='سیٹنگز',
        name_title='آپ کا نام', name_save='نام محفوظ کریں', name_saved='نام محفوظ ہو گیا۔', name_bad='نام ضروری ہے (120 حروف تک)۔',
        phone_title='فون نمبر', phone_now='موجودہ نمبر', phone_new='نیا نمبر',
        phone_help='بدلنے کے بعد نئے نمبر کی واٹس ایپ پر تصدیق کریں۔',
        phone_save='نمبر بدلیں', phone_saved='نمبر بدل گیا۔ نئے نمبر کی واٹس ایپ پر تصدیق کریں۔',
        phone_bad='نیا نمبر 03XXXXXXXXX ہو اور موجودہ نمبر سے مختلف ہو۔',
        phone_taken='اس نمبر پر پہلے سے رکھزا اکاؤنٹ ہے۔',
        mpin_title='ایم پن بدلیں', mpin_current='موجودہ ایم پن', mpin_new='نیا ایم پن', mpin_again='نیا ایم پن دوبارہ',
        mpin_save='ایم پن بدلیں', mpin_saved='ایم پن بدل گیا۔ اگلی بار نئے ایم پن سے لاگ ان کریں۔',
        mpin_bad='نیا ایم پن چھ ہندسوں کا ہو اور دونوں بار ایک جیسا لکھا ہو۔',
        wrong_mpin='موجودہ ایم پن درست نہیں۔',
        locked='بہت بار غلط ایم پن لکھا گیا۔ 15 منٹ بعد دوبارہ کوشش کریں۔',
        delete_title='اکاؤنٹ ختم کریں',
        delete_help='اس سے آپ کا اکاؤنٹ، اسٹاک، کھاتے اور وائس نوٹ ہمیشہ کے لیے مٹ جائیں گے۔ یہ واپس نہیں ہو سکتا۔ '
                    'ادائیگی کا ریکارڈ قانون کی وجہ سے رکھا جاتا ہے۔',
        delete_save='میرا اکاؤنٹ ختم کریں', delete_ask='اپنا رکھزا اکاؤنٹ اور سارا ریکارڈ ختم کریں؟ یہ واپس نہیں ہو سکتا۔',
        deleted='آپ کا اکاؤنٹ ختم کر دیا گیا۔',
    ),
}


def sniff_image(data):
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if len(data) > 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def settings_key():
    """Wrong-MPIN counter per account (module level so wsgi's second app does not register it twice)."""
    return f"settings:{session.get('user_id', '-')}"


def wrong_mpin(response):
    return response.status_code == 401


def initials(name):
    parts = [p for p in re.split(r'\s+', (name or '').strip()) if p]
    return ''.join(p[0] for p in parts[:2]).upper() or '?'


def register_profile(app, db, limiter, models, now, is_mpin):
    User, UserPhoto = models['User'], models['UserPhoto']

    def copy():
        return TEXT[getattr(g, 'lang', 'en')]

    def me():
        user = getattr(g, 'user', None)
        if not user:
            abort(redirect(url_for('login')))
        return user

    def photo_of(user_id):
        return db.session.execute(db.select(UserPhoto.id, UserPhoto.created_at).where(UserPhoto.user_id == user_id)).first()

    @app.context_processor
    def profile_context():
        user = getattr(g, 'user', None)
        if not user:
            return dict(ptext=copy())
        row = photo_of(user.id)
        photo = url_for('profile_photo_img', v=int(row.created_at.timestamp())) if row else ''
        return dict(ptext=copy(), me_photo=photo, me_initials=initials(user.name),
                    me_verified=bool(user.phone_verified_at))

    def page(status=200):
        return render_template('settings.html', heading=copy()['settings_title'], p=copy(), user=me()), status

    def mpin_ok(user):
        return check_password_hash(user.password_hash, request.form.get('current', ''))

    @app.get('/settings')
    def settings():
        me()
        return page()

    @app.post('/settings/name')
    def settings_name():
        user, c = me(), copy()
        name = request.form.get('name', '').strip()
        if not 0 < len(name) <= 120:
            flash(c['name_bad'])
            return page(400)
        user.name = name
        db.session.commit()
        flash(c['name_saved'], 'ok')
        return redirect(url_for('settings'))

    @app.post('/settings/phone')
    @limiter.limit(SETTINGS_LOCK, key_func=settings_key, deduct_when=wrong_mpin)
    def settings_phone():
        user, c = me(), copy()
        if not mpin_ok(user):
            flash(c['wrong_mpin'])
            return page(401)
        phone = request.form.get('phone', '').strip()
        if not re.fullmatch(r'03[0-9]{9}', phone) or phone == user.phone:
            flash(c['phone_bad'])
            return page(400)
        if db.session.scalar(db.select(User.id).where(User.phone == phone)):
            flash(c['phone_taken'])
            return page(409)
        user.phone = phone
        user.phone_verified_at = None
        user.verify_code = None
        user.verify_wrong_from = None
        db.session.commit()
        log.info('phone changed user=%s', user.id)
        flash(c['phone_saved'], 'ok')
        if app.extensions['rakhza_verify_enabled']():
            return redirect(url_for('verify_phone'))
        return redirect(url_for('settings'))

    @app.post('/settings/mpin')
    @limiter.limit(SETTINGS_LOCK, key_func=settings_key, deduct_when=wrong_mpin)
    def settings_mpin():
        user, c = me(), copy()
        if not mpin_ok(user):
            flash(c['wrong_mpin'])
            return page(401)
        new, again = request.form.get('password', ''), request.form.get('confirm', '')
        if not is_mpin(new) or new != again:
            flash(c['mpin_bad'])
            return page(400)
        user.password_hash = generate_password_hash(new)
        db.session.commit()
        log.info('mpin changed user=%s', user.id)
        flash(c['mpin_saved'], 'ok')
        return redirect(url_for('settings'))

    @app.post('/settings/delete')
    @limiter.limit(SETTINGS_LOCK, key_func=settings_key, deduct_when=wrong_mpin)
    def settings_delete():
        user, c = me(), copy()
        if not mpin_ok(user):
            flash(c['wrong_mpin'])
            return page(401)
        uid = user.id
        m = models
        # Children first, so foreign keys never point at a deleted row.
        db.session.execute(db.delete(m['LedgerVoice']).where(m['LedgerVoice'].user_id == uid))
        db.session.execute(db.delete(m['LedgerShare']).where(m['LedgerShare'].user_id == uid))
        db.session.execute(db.delete(m['LedgerEntry']).where(m['LedgerEntry'].user_id == uid))
        db.session.execute(db.delete(m['Ledger']).where(m['Ledger'].user_id == uid))
        db.session.execute(db.delete(m['StockMove']).where(m['StockMove'].user_id == uid))
        db.session.execute(db.delete(m['Item']).where(m['Item'].user_id == uid))
        db.session.execute(db.delete(m['Notebook']).where(m['Notebook'].user_id == uid))
        db.session.execute(db.delete(UserPhoto).where(UserPhoto.user_id == uid))
        Payment, ReconNote = m['Payment'], m['ReconNote']
        keep = (db.session.scalar(db.select(Payment.id).where((Payment.user_id == uid) | (Payment.reviewed_by == uid)).limit(1))
                or db.session.scalar(db.select(ReconNote.id).where(ReconNote.created_by == uid).limit(1)))
        if keep:
            # Payment records must stay (privacy policy, section 6): keep an empty, unusable account row.
            user.name, user.address, user.cnic, user.email, user.trade = 'Deleted account', '', '', None, None
            user.phone = f'x{uid:010d}'[:11]
            user.password_hash = generate_password_hash(secrets.token_urlsafe(24))
            user.phone_verified_at = user.verify_code = user.verify_wrong_from = None
        else:
            db.session.delete(user)
        db.session.commit()
        log.info('account deleted user=%s kept_for_payments=%s', uid, bool(keep))
        lang = g.lang
        session.clear()
        session['lang'] = lang
        flash(c['deleted'], 'ok')
        return redirect(url_for('signup'))

    @app.get('/profile/photo')
    def profile_photo():
        me()
        return render_template('profile_photo.html', heading=copy()['photo_title'], p=copy())

    @app.post('/profile/photo')
    def profile_photo_save():
        user, c = me(), copy()
        file = request.files.get('photo')
        data = file.read(PHOTO_MAX_BYTES + 1) if file else b''
        mime = sniff_image(data) if data else None
        if not mime or len(data) > PHOTO_MAX_BYTES:
            flash(c['photo_bad'])
            return render_template('profile_photo.html', heading=c['photo_title'], p=c), 400
        row = db.session.scalar(db.select(UserPhoto).where(UserPhoto.user_id == user.id))
        if row is None:
            row = UserPhoto(user_id=user.id)
            db.session.add(row)
        row.mime, row.data, row.created_at = mime, data, now()
        db.session.commit()
        flash(c['photo_saved'], 'ok')
        return redirect(url_for('dashboard'))

    @app.post('/profile/photo/remove')
    def profile_photo_remove():
        user = me()
        db.session.execute(db.delete(UserPhoto).where(UserPhoto.user_id == user.id))
        db.session.commit()
        flash(copy()['photo_removed'], 'ok')
        return redirect(url_for('profile_photo'))

    @app.get('/profile/photo.img')
    def profile_photo_img():
        user = me()
        row = db.session.scalar(db.select(UserPhoto).where(UserPhoto.user_id == user.id))
        if row is None:
            abort(404)
        r = make_response(row.data)
        r.headers['Content-Type'] = row.mime
        r.headers['X-Content-Type-Options'] = 'nosniff'
        return r
