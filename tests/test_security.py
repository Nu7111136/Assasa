"""Hardening: per-phone MPIN lockout, Content-Security-Policy, nightly database backups."""
import re
from pathlib import Path

import pytest

from main import create_app, db, limiter
from test_signup import PIN, app, client, signup, token  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def limited(tmp_path):
    app = create_app(dict(TESTING=True, SECRET_KEY='test-key-only', RATELIMIT_ENABLED=True,
                          SQLALCHEMY_DATABASE_URI='sqlite:///' + str(tmp_path / 'lock.db')))
    with app.app_context():
        db.create_all()
        limiter.reset()
    yield app
    with app.app_context():
        limiter.reset()


def login(client, phone, pin):
    return client.post('/login', data=dict(phone=phone, password=pin, csrf_token=token(client, '/login')))


def test_five_wrong_mpins_lock_that_phone_only(limited):
    c = limited.test_client()
    signup(c, phone='03111111111')
    c.post('/logout', data={'csrf_token': token(c, '/dashboard')})
    for _ in range(5):
        assert login(c, '03111111111', '000000').status_code == 401
    locked = login(c, '03111111111', PIN)  # right MPIN, but the phone is locked
    assert locked.status_code == 429 and 'Wait 15 minutes' in locked.text
    other = limited.test_client()
    signup(other, phone='03222222222')
    other.post('/logout', data={'csrf_token': token(other, '/dashboard')})
    assert login(other, '03222222222', PIN).status_code == 302  # another shop is not affected


def test_right_mpin_does_not_use_up_attempts(limited):
    c = limited.test_client()
    signup(c, phone='03333333333')
    for _ in range(4):
        c.post('/logout', data={'csrf_token': token(c, '/dashboard')})
        assert login(c, '03333333333', PIN).status_code == 302
    c.post('/logout', data={'csrf_token': token(c, '/dashboard')})
    for _ in range(4):
        assert login(c, '03333333333', '000000').status_code == 401
    assert login(c, '03333333333', PIN).status_code == 302


def test_csp_header_and_no_inline_scripts(client):
    csp = client.get('/login').headers['Content-Security-Policy']
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert 'unsafe-inline' not in csp.split('script-src', 1)[1].split(';', 1)[0]
    for page in ROOT.joinpath('templates').rglob('*.html'):
        html = page.read_text(encoding='utf-8')
        assert not re.search(r'<script(?![^>]*\bsrc=)[^>]*>', html), f'inline <script> in {page.name}'
        assert not re.search(r'\son[a-z]+="', html), f'inline event handler in {page.name}'


def test_nightly_backups_are_wired_and_keep_14_days():
    compose = (ROOT / 'compose.yaml').read_text(encoding='utf-8')
    assert '  backup:' in compose and './backups:/backups' in compose and 'BACKUP_KEEP_DAYS: "14"' in compose
    assert 'caddy backup $svc' in (ROOT / 'deploy' / 'update.sh').read_text(encoding='utf-8')
    script = (ROOT / 'deploy' / 'backup.sh').read_text(encoding='utf-8')
    assert 'rakhza rakhza_staging' in script and '-Fc' in script
    assert 'mv "$tmp" "$final"' in script  # a failed dump never replaces a good file
    assert '-mtime +$((KEEP_DAYS - 1))' in script
    for wf in ('deploy-staging.yml', 'deploy-production.yml'):
        assert "--exclude 'backups/'" in (ROOT / '.github' / 'workflows' / wf).read_text(encoding='utf-8')


def test_login_limits_registered_once_even_with_wsgi():
    import wsgi  # noqa: F401  builds a second app, like production does
    limits = [v for k, v in limiter.limit_manager._decorated_limits.items() if k.endswith('.login')]
    assert len(limits) == 1
    assert sorted(l.limit_provider for l in limits[0]) == ['10 per minute', '5 per 15 minutes']
