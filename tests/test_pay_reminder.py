"""Pay-now reminder with a one-tap JazzCash button, 3 days before access ends."""
from datetime import timedelta

from main import Payment, User, db, now
from test_signup import app, client, signup, token  # noqa: F401  (fixtures)


def set_user(app, **fields):
    with app.app_context():
        u = User.query.one()
        for k, v in fields.items():
            setattr(u, k, v)
        db.session.commit()


def test_no_reminder_early_in_trial(client):
    signup(client)  # 5 days left
    assert 'class="pay-soon"' not in client.get('/dashboard').text


def test_trial_ending_shows_one_tap_pay(client, app):
    signup(client)
    set_user(app, trial_ends_at=now() + timedelta(days=2, hours=1))
    html = client.get('/stock').text
    assert 'class="pay-soon"' in html and 'Your free trial ends in <strong>3 days</strong>' in html
    assert 'Your trial days are not lost.' in html
    assert 'href="/upgrade"' in html  # JazzCash checkout not configured in tests: link to the pay page
    app.config.update(JAZZCASH_MERCHANT_ID='MC1', JAZZCASH_PASSWORD='p', JAZZCASH_INTEGRITY_SALT='s')
    html = client.get('/dashboard').text
    assert 'action="/billing/jazzcash/pay"' in html and 'Pay Rs' in html  # one tap straight into JazzCash
    assert 'class="pay-soon"' not in client.get('/upgrade').text  # not repeated on the pay page itself


def test_paid_month_ending_and_pending_payment(client, app):
    signup(client)
    set_user(app, paid_until=now() + timedelta(hours=20), trial_ends_at=now() - timedelta(days=1))
    html = client.get('/dashboard').text
    assert 'Your month ends in <strong>1 day</strong>' in html and 'you lose nothing' in html
    with app.app_context():
        u = User.query.one()
        db.session.add(Payment(user_id=u.id, tid='TID12345', amount=299, created_at=now(), method='tid'))
        db.session.commit()
    assert 'Payment is being checked' in client.get('/dashboard').text


def test_urdu_reminder(client, app):
    signup(client)
    client.get('/language/ur?page=dashboard')
    set_user(app, trial_ends_at=now() + timedelta(days=1))
    assert 'میں ختم ہو رہا ہے' in client.get('/dashboard').text
