"""Profile menu: picture upload, settings (name, phone, MPIN) and account deletion."""
import io

from main import Item, Ledger, LedgerEntry, Notebook, Payment, User, UserPhoto, create_app, db, limiter, now
from test_signup import PIN, app, client, signup, token  # noqa: F401  (fixtures)

JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 200


def post(client, path, **data):
    data['csrf_token'] = token(client, '/settings')
    return client.post(path, data=data)


def test_profile_menu_in_header(client):
    signup(client)
    html = client.get('/dashboard').text
    assert 'class="me-menu"' in html and 'href="/profile/photo"' in html and 'href="/settings"' in html
    assert '>DU<' in html  # initials until a picture is added
    assert client.get('/settings').status_code == 200


def test_upload_show_and_remove_picture(client, app):
    signup(client)
    r = client.post('/profile/photo', data={'csrf_token': token(client, '/profile/photo'),
                                            'photo': (io.BytesIO(JPEG), 'me.jpg')},
                    content_type='multipart/form-data')
    assert r.status_code == 302
    html = client.get('/dashboard').text
    assert 'class="me-avatar" src="/profile/photo.img?v=' in html
    img = client.get('/profile/photo.img')
    assert img.status_code == 200 and img.data == JPEG and img.headers['Content-Type'] == 'image/jpeg'
    bad = client.post('/profile/photo', data={'csrf_token': token(client, '/profile/photo'),
                                              'photo': (io.BytesIO(b'<svg onload=alert(1)>'), 'x.jpg')},
                      content_type='multipart/form-data')
    assert bad.status_code == 400
    post(client, '/profile/photo/remove')
    assert client.get('/profile/photo.img').status_code == 404
    other = app.test_client()
    assert other.get('/profile/photo.img').status_code == 302  # logged out: no picture


def test_change_name_mpin_and_phone(client, app):
    signup(client)
    assert post(client, '/settings/name', name='Ali Traders').status_code == 302
    assert 'Ali Traders' in client.get('/dashboard').text
    assert post(client, '/settings/mpin', current='000000', password='246802', confirm='246802').status_code == 401
    assert post(client, '/settings/mpin', current=PIN, password='246802', confirm='246802').status_code == 302
    with app.app_context():
        u = User.query.one()
        u.phone_verified_at = now()
        db.session.commit()
    assert post(client, '/settings/phone', current=PIN, phone='03019999999').status_code == 401  # old MPIN
    assert post(client, '/settings/phone', current='246802', phone='03001234567').status_code == 400  # same number
    assert post(client, '/settings/phone', current='246802', phone='03019999999').status_code == 302
    with app.app_context():
        u = User.query.one()
        assert u.phone == '03019999999' and u.phone_verified_at is None  # new number must be confirmed again
    two = app.test_client()
    signup(two, phone='03028888888')
    assert post(two, '/settings/phone', current=PIN, phone='03019999999').status_code == 409


def test_delete_account_removes_everything(client, app):
    signup(client)
    assert post(client, '/settings/delete', current='000000').status_code == 401
    r = post(client, '/settings/delete', current=PIN)
    assert r.status_code == 302 and r.location.endswith('/')
    with app.app_context():
        assert User.query.count() == 0 and Notebook.query.count() == 0 and Item.query.count() == 0
        assert Ledger.query.count() == 0 and LedgerEntry.query.count() == 0 and UserPhoto.query.count() == 0
    assert client.get('/dashboard').location.endswith('/login')
    signup(client)  # the number is free again
    assert client.get('/dashboard').status_code == 200


def test_delete_keeps_payment_records(client, app):
    signup(client)
    with app.app_context():
        u = User.query.one()
        db.session.add(Payment(user_id=u.id, tid='T123', amount=299, status='approved', created_at=now()))
        db.session.commit()
    post(client, '/settings/delete', current=PIN)
    with app.app_context():
        u = User.query.one()
        assert u.name == 'Deleted account' and u.phone.startswith('x') and Payment.query.count() == 1
        assert Notebook.query.count() == 0


def test_wrong_mpin_in_settings_locks_after_five(tmp_path):
    app = create_app(dict(TESTING=True, SECRET_KEY='k', RATELIMIT_ENABLED=True,
                          SQLALCHEMY_DATABASE_URI='sqlite:///' + str(tmp_path / 'p.db')))
    with app.app_context():
        db.create_all()
        limiter.reset()
    c = app.test_client()
    signup(c)
    for _ in range(5):
        assert post(c, '/settings/mpin', current='000000', password='246802', confirm='246802').status_code == 401
    assert post(c, '/settings/mpin', current=PIN, password='246802', confirm='246802').status_code == 429
    with app.app_context():
        limiter.reset()


def test_settings_limits_registered_once_even_with_wsgi():
    import wsgi  # noqa: F401
    for name in ('settings_phone', 'settings_mpin', 'settings_delete'):
        limits = [v for k, v in limiter.limit_manager._decorated_limits.items() if k.endswith('.' + name)]
        assert len(limits) == 1 and len(limits[0]) == 1
