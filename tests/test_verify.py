"""Free WhatsApp verification: the shop sends us "RAKHZA 123456"; Meta posts it to our webhook."""
import hashlib
import hmac
import json
import re
from urllib.parse import unquote

import pytest

from main import User, db
from test_signup import app, client, signup, token  # noqa: F401  (fixtures)

SECRET = 'test-app-secret'
SETTINGS = dict(WHATSAPP_VERIFY_NUMBER='923110000000', WHATSAPP_VERIFY_TOKEN='hello-meta', WHATSAPP_APP_SECRET=SECRET)


@pytest.fixture
def on(app):
    app.config.update(SETTINGS)
    return app


def webhook(client, text, sender='923001234567', secret=SECRET):
    body = json.dumps({'object': 'whatsapp_business_account', 'entry': [{'changes': [{'field': 'messages', 'value': {
        'messages': [{'from': sender, 'type': 'text', 'text': {'body': text}}]}}]}]}).encode()
    sig = 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post('/whatsapp/webhook', data=body, content_type='application/json',
                       headers={'X-Hub-Signature-256': sig})


def code_on_page(client):
    html = client.get('/verify').text
    link = re.search(r'href="(https://wa\.me/[^"]+)"', html).group(1)
    return link, re.search(r'RAKHZA (\d{6})', unquote(link)).group(1)


def verified(app):
    with app.app_context():
        return User.query.one().phone_verified_at is not None


def test_off_until_configured(client, app):
    r = signup(client)
    assert r.location.endswith('/stock')  # no keys: signup goes straight in, as before
    assert 'Verify your WhatsApp number' not in client.get('/dashboard').text
    assert client.get('/whatsapp/webhook').status_code == 404


def test_signup_then_verify_by_whatsapp(client, on):
    r = signup(client)
    assert r.location.endswith('/verify')
    link, code = code_on_page(client)
    assert link.startswith('https://wa.me/923110000000?text=RAKHZA%20')
    assert 'Verify your WhatsApp number' in client.get('/dashboard').text
    assert client.get('/verify/state').get_json() == {'verified': False, 'wrong': ''}
    assert webhook(client, f'RAKHZA {code}').status_code == 200
    assert verified(on)
    assert client.get('/verify/state').get_json() == {'verified': True}
    dash = client.get('/dashboard').text
    assert 'Verify your WhatsApp number' not in dash and 'Your WhatsApp number is verified.' in dash
    assert client.get('/verify').location.endswith('/dashboard')


def test_code_from_another_phone_does_not_verify(client, on):
    signup(client)
    _, code = code_on_page(client)
    webhook(client, f'RAKHZA {code}', sender='923339999999')  # forwarded to someone else
    assert not verified(on)
    webhook(client, f'rakhza: {code} thanks', sender='923001234567')  # loose formatting is fine
    assert verified(on)


def test_bad_signature_and_wrong_code_rejected(client, on):
    signup(client)
    _, code = code_on_page(client)
    assert webhook(client, f'RAKHZA {code}', secret='wrong').status_code == 403
    assert webhook(client, 'RAKHZA 000000' if code != '000000' else 'RAKHZA 111111').status_code == 200
    assert not verified(on)
    assert client.post('/whatsapp/webhook', data=b'{}', content_type='application/json').status_code == 403


def test_meta_webhook_handshake(client, on):
    ok = client.get('/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=hello-meta&hub.challenge=12345')
    assert ok.status_code == 200 and ok.text == '12345'
    assert client.get('/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=nope&hub.challenge=1').status_code == 403


def test_code_stays_the_same_until_used(client, on):
    signup(client)
    assert code_on_page(client)[1] == code_on_page(client)[1]
    assert 'href="/verify"' in client.get('/stock').text  # reminder strip on app pages


def test_meta_test_number_accepted(client, app):
    app.config.update(SETTINGS, WHATSAPP_VERIFY_NUMBER='15551234567')
    signup(client)
    assert code_on_page(client)[0].startswith('https://wa.me/15551234567?text=')
    app.config.update(WHATSAPP_VERIFY_NUMBER='+92 300 1234567')  # spaces or + are not accepted: stays off
    assert client.get('/verify').location.endswith('/dashboard')


def test_qr_for_computers(client, on):
    signup(client)
    html = client.get('/verify').text
    assert 'class="verify-qr"' in html and 'src="data:image/svg+xml' in html
    assert 'Scan this with your phone camera' in html


def test_wrong_number_is_explained_on_the_page(client, on):
    signup(client)
    _, code = code_on_page(client)
    webhook(client, f'RAKHZA {code}', sender='923339998877')  # second WhatsApp on the same phone
    state = client.get('/verify/state').get_json()
    assert state['verified'] is False and '0333•••8877' in state['wrong'] and '03001234567' in state['wrong']
    assert '0333•••8877' in client.get('/verify').text
    assert 'package=com.whatsapp.w4b' in client.get('/verify').text  # WhatsApp Business link (Android)
    webhook(client, f'RAKHZA {code}')  # now from the right number
    assert verified(on)
    with on.app_context():
        assert User.query.one().verify_wrong_from is None
