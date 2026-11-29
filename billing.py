"""JazzCash billing: TID review, tester simulate, and hosted checkout when keys exist."""
import logging
import math
import os
import re
import secrets
import time as time_module

import click
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import g, session, request, redirect, url_for, render_template, flash, abort
from sqlalchemy import func, inspect, text
from sqlalchemy.exc import IntegrityError

import jazzcash

log = logging.getLogger('rakhza')
PKT = ZoneInfo('Asia/Karachi')


def utc(value):
    if value is None:
        return None
    if getattr(value, 'tzinfo', None) is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def pkt(value):
    value = utc(value)
    return None if value is None else value.astimezone(PKT)


def pkt_label(value):
    local = pkt(value)
    return '' if local is None else local.strftime('%d %b %Y, %H:%M PKT')


def add_calendar_months(when, months=1, billing_day=None):
    """Same PKT clock time next month(s). Missing days (31, leap 29) clamp to month end."""
    local = pkt(when)
    if local is None:
        return None
    anchor = billing_day if billing_day else local.day
    if not isinstance(anchor, int) or not 1 <= anchor <= 31:
        anchor = local.day
    month_index = local.month - 1 + months
    year = local.year + month_index // 12
    month = month_index % 12 + 1
    day = min(anchor, monthrange(year, month)[1])
    return local.replace(year=year, month=month, day=day).astimezone(timezone.utc)


def grant_month(user, at):
    """One PKT calendar month. Stacks from paid_until when still active; else starts at `at`,
    or at the end of the free trial if the shop pays early, so trial days are never lost."""
    at = utc(at)
    active = user.paid_until and utc(user.paid_until) > at
    if active:
        anchor = user.billing_day or pkt(user.paid_until).day
        user.billing_day = anchor
        user.paid_until = add_calendar_months(user.paid_until, 1, anchor)
    else:
        trial_end = utc(getattr(user, 'trial_ends_at', None))
        if trial_end and trial_end > at:
            at = trial_end
        anchor = pkt(at).day
        user.billing_day = anchor
        user.paid_until = add_calendar_months(at, 1, anchor)
    return user.paid_until


REMIND_DAYS = 3  # show the 'pay now' reminder this many days before access ends


def remaining_seconds(trial_ends_at, effective):
    end, when = utc(trial_ends_at), utc(effective)
    if end is None or when is None:
        return 0
    return (end - when).total_seconds()


def is_paid_at(paid_until, at_time):
    end, when = utc(paid_until), utc(at_time)
    return bool(end and when and end > when)


def is_test_tid(tid):
    return str(tid or '').upper().startswith('TEST-SIM-')


def payment_kind(payment):
    """'tid', 'checkout' or 'test'. Older rows have no method; infer from the ID."""
    if payment.method:
        return payment.method
    if is_test_tid(payment.tid):
        return 'test'
    if jazzcash.TXN_REF_RE.fullmatch(payment.tid or ''):
        return 'checkout'
    return 'tid'


def shop_bucket(user, at_time):
    if is_paid_at(user.paid_until, at_time) or remaining_seconds(user.trial_ends_at, at_time) > 0:
        return 'active'
    if user.paid_until:
        return 'left'
    return 'unpaid'


def period_bounds(kind='month', date_from='', date_to='', at=None):
    """PKT-inclusive window. Presets run from the period start through `at` (now)."""
    now_local = pkt(at) or pkt(datetime.now(timezone.utc))
    kind = (kind or 'month').lower()
    if kind == 'custom' and date_from and date_to:
        try:
            start_d = date.fromisoformat(date_from)
            end_d = date.fromisoformat(date_to)
        except ValueError:
            kind = 'month'
        else:
            if start_d > end_d:
                start_d, end_d = end_d, start_d
            start = datetime.combine(start_d, time.min, tzinfo=PKT)
            end = datetime.combine(end_d, time(23, 59, 59), tzinfo=PKT)
            return start.astimezone(timezone.utc), end.astimezone(timezone.utc), 'custom'
    month_start = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if kind == 'year':
        start_local = now_local.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    elif kind == '3m':
        start_local = pkt(add_calendar_months(month_start, -2)).replace(hour=0, minute=0, second=0, microsecond=0)
    elif kind == '6m':
        start_local = pkt(add_calendar_months(month_start, -5)).replace(hour=0, minute=0, second=0, microsecond=0)
    elif kind in ('12m', 'year12'):
        start_local = pkt(add_calendar_months(month_start, -11)).replace(hour=0, minute=0, second=0, microsecond=0)
        kind = '12m'
    else:
        start_local = month_start
        kind = 'month'
    return start_local.astimezone(timezone.utc), now_local.astimezone(timezone.utc), kind


def register_billing(app, db, User, Payment, now, ReconNote=None, csrf=None):
    app.extensions['rakhza_payment'] = Payment
    app.config.setdefault('APP_ENV', os.getenv('APP_ENV', 'production'))
    app.config.setdefault('PAYMENT_JAZZCASH_NUMBER', os.getenv('PAYMENT_JAZZCASH_NUMBER', '').strip())
    app.config.setdefault('TESTER_PHONES', os.getenv('TESTER_PHONES', ''))
    app.config.setdefault('ADMIN_PHONES', os.getenv('ADMIN_PHONES', ''))
    app.config.setdefault('JAZZCASH_MERCHANT_ID', os.getenv('JAZZCASH_MERCHANT_ID', '').strip())
    app.config.setdefault('JAZZCASH_PASSWORD', os.getenv('JAZZCASH_PASSWORD', '').strip())
    app.config.setdefault('JAZZCASH_INTEGRITY_SALT', os.getenv('JAZZCASH_INTEGRITY_SALT', '').strip())
    app.config.setdefault('JAZZCASH_ENV', os.getenv('JAZZCASH_ENV', 'live').strip() or 'live')
    app.config.setdefault('JAZZCASH_AMOUNT_PAISA', os.getenv('JAZZCASH_AMOUNT_PAISA', '').strip())
    app.config.setdefault('PUBLIC_BASE_URL', os.getenv('PUBLIC_BASE_URL', '').strip())

    @app.before_request
    def entitlement():
        g.user = db.session.get(User, session.get('user_id')) if session.get('user_id') else None
        testers = {x.strip() for x in (app.config['TESTER_PHONES'] + ',' + app.config['ADMIN_PHONES']).split(',') if x.strip()}
        g.is_tester = bool(g.user and g.user.phone in testers)
        # Retire the old picker/dev-clock state, including pre-upgrade sessions.
        for key in ('simulate_day', 'tester_real'):
            session.pop(key, None)
        if not g.is_tester:
            session.pop('tester_day', None)
        g.test_mode = g.is_tester and session.get('tester_day', 0) > 0
        effective = now()
        if g.test_mode:
            effective += timedelta(days=session['tester_day'])
        g.effective = effective
        g.is_admin = bool(g.user and g.user.phone in {x.strip() for x in app.config['ADMIN_PHONES'].split(',') if x.strip()})
        g.paid = bool(g.user and is_paid_at(g.user.paid_until, effective))
        remaining = remaining_seconds(g.user.trial_ends_at, effective) if g.user else 0
        g.trial_days = max(0, math.ceil(remaining / 86400))
        g.readonly = bool(g.user and not g.paid and remaining <= 0)
        # Expired accounts are routed to payment, not a read-only dashboard.
        # Static/PWA assets and language switching must still work on Upgrade.
        allowed = {'upgrade', 'logout', 'login', 'forgot_password', 'test_mode', 'simulate_payment',
                   'jazzcash_pay', 'jazzcash_return', 'jazzcash_ipn', 'jazzcash_wait', 'jazzcash_state',
                   'static', 'sw', 'switch_language',
                   'terms', 'privacy', 'refunds', 'contact',
                   'verify_phone', 'verify_state', 'whatsapp_webhook', 'whatsapp_webhook_check',
                   'settings', 'settings_name', 'settings_phone', 'settings_mpin', 'settings_delete',
                   'profile_photo', 'profile_photo_save', 'profile_photo_remove', 'profile_photo_img',
                   'ledger_shared', 'ledger_shared_voice'}
        if g.is_admin:
            allowed.update({'admin_home', 'admin_payments', 'review_payment', 'admin_recon'})
        if g.user:
            log.debug(
                'entitlement user=%s remaining_s=%.0f trial_days=%s readonly=%s paid=%s tester_day=%s endpoint=%s',
                g.user.id, remaining, g.trial_days, g.readonly, g.paid,
                session.get('tester_day', 0), request.endpoint,
            )
        if g.readonly and request.endpoint not in allowed:
            log.info(
                'trial expired, redirecting to upgrade user=%s from=%s tester_day=%s',
                g.user.id, request.endpoint, session.get('tester_day', 0),
            )
            return redirect(url_for('upgrade'), code=303 if request.method == 'POST' else 302)

    @app.context_processor
    def billing_context():
        user = getattr(g, 'user', None)
        return dict(account=user, readonly=getattr(g,'readonly',False),
                    is_admin=getattr(g,'is_admin',False), paid=getattr(g,'paid',False),
                    trial_days=getattr(g,'trial_days',0),
                    is_tester=getattr(g,'is_tester',False), test_mode=getattr(g,'test_mode',False), tester_day=session.get('tester_day',0),
                    jazzcash=app.config['PAYMENT_JAZZCASH_NUMBER'],
                    jazzcash_checkout=jazzcash.configured(app.config),
                    jazzcash_rupees=max(1, jazzcash.amount_paisa(app.config) // 100),
                    payment_kind=payment_kind,
                    paid_end=pkt_label(user.paid_until) if user else '',
                    pay_soon=pay_reminder(user))

    def pay_reminder(user):
        """{days, date, trial, pending} when access ends within REMIND_DAYS, else None."""
        if not user or getattr(g, 'readonly', False) or request.endpoint in ('upgrade', 'jazzcash_wait'):
            return None
        end = utc(user.paid_until) if g.paid else utc(user.trial_ends_at)
        left = (end - g.effective).total_seconds() if end else 0
        if not 0 < left <= REMIND_DAYS * 86400:
            return None
        pending = db.session.scalar(db.select(Payment.id).where(Payment.user_id == user.id,
                                                                Payment.status == 'pending').limit(1))
        return dict(days=max(1, math.ceil(left / 86400)), date=end.astimezone(PKT).strftime('%d %b'),
                    trial=not g.paid, pending=bool(pending))

    @app.post('/test-mode')
    def test_mode():
        if not g.is_tester:
            abort(403)
        action = request.form.get('action', '')
        if action == 'next':
            session['tester_day'] = session.get('tester_day', 0) + 1
        elif action == 'reset':
            session.pop('tester_day', None)
        else:
            abort(400)
        effective = now() + timedelta(days=session.get('tester_day', 0))
        paid = is_paid_at(g.user.paid_until, effective)
        expired = not paid and remaining_seconds(g.user.trial_ends_at, effective) <= 0
        log.info(
            'test-mode action=%s user=%s tester_day=%s expired=%s',
            action, g.user.id, session.get('tester_day', 0), expired,
        )
        return redirect(url_for('upgrade' if expired else 'dashboard'))

    @app.route('/upgrade', methods=['GET', 'POST'])
    def upgrade():
        if not g.user:
            return redirect(url_for('login'))
        if request.method == 'POST':
            tid = request.form.get('tid','').strip().upper()
            # Checkout refs (T + 18 digits) belong to the gateway; a pasted one would
            # look like a checkout row in the office and could block a real checkout.
            if not re.fullmatch(r'[A-Z0-9-]{5,64}', tid) or jazzcash.TXN_REF_RE.fullmatch(tid):
                flash('درست ٹرانزیکشن آئی ڈی درج کریں۔' if g.lang=='ur' else 'Enter a valid transaction ID (5–64 letters, digits or hyphens).')
                return render_template('upgrade.html', payments=[]), 400
            db.session.add(Payment(user_id=g.user.id, tid=tid, created_at=now(), amount=299, method='tid'))
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                log.info('payment duplicate user=%s tid=%s', g.user.id, tid)
                flash('یہ آئی ڈی پہلے جمع ہو چکی ہے۔' if g.lang=='ur' else 'This transaction ID has already been submitted.')
                return redirect(url_for('upgrade'))
            log.info('payment submitted user=%s tid=%s', g.user.id, tid)
            return redirect(url_for('upgrade'))
        payments = Payment.query.filter_by(user_id=g.user.id).order_by(Payment.id.desc()).all()
        log.debug('upgrade page user=%s payments=%s readonly=%s', g.user.id, len(payments), g.readonly)
        return render_template('upgrade.html', payments=payments)

    @app.post('/upgrade/simulate')
    def simulate_payment():
        if not g.user:
            return redirect(url_for('login'))
        if not g.is_tester:
            abort(403)
        tid = f"TEST-SIM-{g.user.id}-{now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3).upper()}"
        payment = Payment(user_id=g.user.id, tid=tid, created_at=now(), amount=299,
                          status='approved', reviewed_at=now(), reviewed_by=g.user.id, method='test')
        db.session.add(payment)
        grant_month(g.user, now())
        db.session.commit()
        log.info('simulate payment user=%s tid=%s paid_until=%s billing_day=%s',
                 g.user.id, tid, g.user.paid_until, g.user.billing_day)
        flash('ٹیسٹ ادائیگی ہو گئی۔ ایک مہینہ کھل گیا، ٹیسٹ والیٹ میں 299 روپے شامل ہیں۔' if g.lang == 'ur'
              else 'Test payment recorded. One month is active and Rs 299 was added to the test wallet.', 'ok')
        return redirect(url_for('dashboard'))

    @app.post('/billing/jazzcash/pay')
    def jazzcash_pay():
        if not g.user:
            return redirect(url_for('login'))
        if not jazzcash.configured(app.config):
            abort(404)
        when = now()
        # Whole rupees only, so the stored amount and the signed pp_Amount always agree
        # and the return check can compare them exactly.
        rupees = max(1, jazzcash.amount_paisa(app.config) // 100)
        fields = jazzcash.checkout_fields(
            app.config, user_id=g.user.id, when=when,
            return_url=jazzcash.return_url_for(app.config, request),
            amount_paisa_value=rupees * 100,
        )
        payment = Payment(user_id=g.user.id, tid=fields['pp_TxnRefNo'], created_at=when, amount=rupees,
                          method='checkout')
        db.session.add(payment)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash('ادائیگی پہلے سے جاری ہے۔' if g.lang == 'ur' else 'This payment is already in progress.')
            return redirect(url_for('upgrade'))
        log.info('jazzcash checkout user=%s tid=%s rupees=%s', g.user.id, payment.tid, rupees)
        return render_template(
            'jazzcash_redirect.html',
            action=jazzcash.checkout_url(app.config),
            fields=fields,
        )

    def settle(payment_id, status, *, reviewer=None, code=None):
        """One-shot pending -> approved/rejected/failed. Grants a month only for the
        caller that actually flipped the row, so a browser return, a JazzCash
        notification and an admin click arriving together cannot grant twice."""
        values = dict(status=status, reviewed_at=now(), reviewed_by=reviewer)
        if code is not None:
            values['gateway_code'] = code[:8]
        changed = Payment.query.filter_by(id=payment_id, status='pending').update(values)
        if changed != 1:
            db.session.rollback()
            return False
        if status == 'approved':
            payment = db.session.get(Payment, payment_id)
            owner = db.session.get(User, payment.user_id)
            if owner:
                grant_month(owner, now())
        db.session.commit()
        return True

    def ur():
        return session.get('lang') == 'ur'

    @app.route('/billing/jazzcash/return', methods=['GET', 'POST'])
    def jazzcash_return():
        # JazzCash POSTs here cross-site, so the SameSite=Lax session cookie is
        # usually NOT sent. Settle from the signed fields alone, never touch the
        # session (writing it would replace the shop's login cookie), then hand
        # off with a GET redirect, which does carry the cookie.
        posted = {k: v for k, v in request.values.items() if k.startswith('pp_')}
        tid = (posted.get('pp_TxnRefNo') or '').strip()
        code = (posted.get('pp_ResponseCode') or '').strip()
        payment = checkout_by_ref(tid)
        outcome, reason = jazzcash.verify_return(posted, payment, app.config)
        log.info('jazzcash return tid=%s code=%s outcome=%s reason=%s payment=%s',
                 tid, code, outcome, reason, payment.id if payment else None)
        apply_outcome(payment, outcome, code, source='return')
        if payment is not None:
            return redirect(url_for('jazzcash_wait', pid=payment.id), code=303)
        return redirect(url_for('upgrade', jc='unconfirmed'), code=303)

    def checkout_by_ref(tid):
        payment = Payment.query.filter_by(tid=tid).first() if tid else None
        if payment is not None and payment_kind(payment) != 'checkout':
            return None  # never let JazzCash touch a pasted-TID or test row
        return payment

    def apply_outcome(payment, outcome, code, source):
        """Shared by the browser return, the IPN and the sweep."""
        if payment is None:
            return
        if outcome == 'approve':
            if settle(payment.id, 'approved', code=code):
                log.info('jazzcash approved via=%s pid=%s user=%s', source, payment.id, payment.user_id)
        elif outcome == 'decline':
            if settle(payment.id, 'failed', code=code):
                log.info('jazzcash failed via=%s pid=%s code=%s', source, payment.id, code)
        elif outcome == 'pending' and payment.status == 'pending' and code:
            payment.gateway_code = code[:8]
            db.session.commit()

    @app.post('/billing/jazzcash/ipn')
    def jazzcash_ipn():
        """Server-to-server notification from JazzCash. Works even if the shop's
        browser never comes back. Register this URL in the merchant portal."""
        if not jazzcash.configured(app.config):
            abort(404)
        src = request.get_json(silent=True) if request.is_json else None
        if not isinstance(src, dict):
            src = request.form.to_dict()
        posted = {k: '' if v is None else str(v) for k, v in src.items() if k.startswith('pp_')}
        tid = (posted.get('pp_TxnRefNo') or '').strip()
        code = (posted.get('pp_ResponseCode') or '').strip()
        payment = checkout_by_ref(tid)
        outcome, reason = jazzcash.verify_return(posted, payment, app.config)
        log.info('jazzcash ipn tid=%s code=%s outcome=%s reason=%s payment=%s',
                 tid, code, outcome, reason, payment.id if payment else None)
        apply_outcome(payment, outcome, code, source='ipn')
        ok = outcome != 'invalid'
        return jazzcash.ipn_reply(app.config, ok), (200 if ok else 400)

    def sweep(post=None, at=None):
        """Ask JazzCash about checkouts still pending. Returns counts for logs/tests.

        - younger than SWEEP_MIN_AGE: skipped (the return/IPN usually lands first)
        - paid -> approved; clearly failed -> failed
        - no answer we trust and older than the checkout link's life + 1h -> failed 'expired'
        - older than 7 days: left alone for the office
        """
        counts = dict(checked=0, approved=0, failed=0, expired=0, waiting=0, errors=0)
        if not jazzcash.configured(app.config):
            counts['skipped'] = 1
            return counts
        at = utc(at) or now()
        newest = at - timedelta(minutes=2)
        oldest = at - timedelta(days=7)
        give_up = timedelta(hours=jazzcash.CHECKOUT_HOURS + 1)
        rows = [p for p in Payment.query.filter_by(status='pending').order_by(Payment.id).all()
                if payment_kind(p) == 'checkout' and oldest <= utc(p.created_at) <= newest]
        for payment in rows:
            counts['checked'] += 1
            pid, tid, created = payment.id, payment.tid, utc(payment.created_at)
            try:
                resp = jazzcash.inquire(app.config, tid, post)
            except Exception as err:  # network, TLS, non-JSON: try again next round
                counts['errors'] += 1
                log.warning('jazzcash inquiry error pid=%s tid=%s err=%s', pid, tid, type(err).__name__)
                continue
            outcome, reason = jazzcash.read_inquiry(resp, payment, app.config)
            log.info('jazzcash inquiry pid=%s tid=%s outcome=%s reason=%s', pid, tid, outcome, reason)
            if outcome == 'approve':
                if settle(pid, 'approved', code=str(reason)):
                    counts['approved'] += 1
                    log.info('jazzcash approved via=sweep pid=%s', pid)
            elif outcome == 'decline':
                if settle(pid, 'failed', code=str(reason)):
                    counts['failed'] += 1
            elif at - created > give_up and reason not in ('bad_hash', 'amount_mismatch', 'ref_mismatch'):
                if settle(pid, 'failed', code='expired'):
                    counts['expired'] += 1
                    log.info('jazzcash expired via=sweep pid=%s', pid)
            else:
                counts['waiting'] += 1
        return counts

    app.extensions['rakhza_jazzcash_sweep'] = sweep

    @app.cli.command('jazzcash-sweep')
    @click.option('--loop', default=0, type=int, help='Seconds between rounds. 0 = run once.')
    def jazzcash_sweep_cmd(loop):
        """Settle pending JazzCash checkouts by asking JazzCash (status inquiry)."""
        while True:
            try:
                counts = sweep()
                log.info('jazzcash sweep %s', ' '.join(f'{k}={v}' for k, v in counts.items()))
            except Exception:
                log.exception('jazzcash sweep crashed; retrying next round')
                db.session.rollback()
            finally:
                db.session.remove()
            if loop <= 0:
                break
            time_module.sleep(loop)

    if csrf is not None:
        csrf.exempt(jazzcash_return)
        csrf.exempt(jazzcash_ipn)

    def own_checkout(pid):
        payment = db.session.get(Payment, pid)
        if not payment or payment.user_id != g.user.id or payment_kind(payment) != 'checkout':
            abort(404)
        return payment

    @app.get('/billing/jazzcash/<int:pid>')
    def jazzcash_wait(pid):
        if not g.user:
            return redirect(url_for('login'))
        payment = own_checkout(pid)
        if payment.status == 'approved':
            flash('ادائیگی ہو گئی۔ ایک مہینہ کھل گیا۔' if ur()
                  else 'Payment received. One month is now active.', 'ok')
            return redirect(url_for('dashboard'))
        return render_template('jazzcash_wait.html', payment=payment)

    @app.get('/billing/jazzcash/<int:pid>/state')
    def jazzcash_state(pid):
        if not g.user:
            abort(401)
        payment = own_checkout(pid)
        return dict(status=payment.status, done=url_for('dashboard'))

    def _admin_gate():
        if not g.user:
            return redirect(url_for('login'))
        if not g.is_admin:
            abort(403)
        return None

    def _payments_in_window(start, end):
        rows = db.session.query(Payment, User).join(User, Payment.user_id == User.id).order_by(Payment.id.desc()).all()
        out = []
        for payment, owner in rows:
            created = utc(payment.created_at)
            if created and start <= created <= end:
                out.append((payment, owner))
        return out

    def _money_split(rows):
        pending = live = test = 0
        n_pending = n_approved = n_rejected = n_test = n_live = 0
        n_checkout_open = 0
        for payment, _owner in rows:
            amount = payment.amount or 0
            test_row = payment_kind(payment) == 'test'
            if payment.status == 'pending' and payment_kind(payment) == 'checkout':
                # Opened JazzCash but no confirmation yet; often abandoned. Not a receipt.
                n_checkout_open += 1
            elif payment.status == 'pending':
                pending += amount
                n_pending += 1
            elif payment.status == 'approved':
                n_approved += 1
                if test_row:
                    test += amount
                    n_test += 1
                else:
                    live += amount
                    n_live += 1
            elif payment.status == 'rejected':
                n_rejected += 1
        return dict(pending=pending, live=live, test=test, n_pending=n_pending,
                    n_approved=n_approved, n_rejected=n_rejected, n_test=n_test, n_live=n_live,
                    n_checkout_open=n_checkout_open)

    def _pending_split():
        """Pasted TIDs (the admin's daily queue) vs unconfirmed gateway checkouts."""
        rows = db.session.query(Payment, User).join(User, Payment.user_id == User.id).filter(
            Payment.status == 'pending').order_by(Payment.id).all()
        receipts = [r for r in rows if payment_kind(r[0]) != 'checkout']
        checkouts = [r for r in rows if payment_kind(r[0]) == 'checkout']
        return receipts, checkouts

    @app.get('/admin')
    def admin_home():
        gate = _admin_gate()
        if gate:
            return gate
        at = now()
        start, end, kind = period_bounds(request.args.get('range', 'month'),
                                         request.args.get('from', ''), request.args.get('to', ''), at)
        shops = User.query.order_by(User.id.desc()).all()
        buckets = {'active': 0, 'left': 0, 'unpaid': 0}
        shop_rows = []
        for shop in shops:
            bucket = shop_bucket(shop, at)
            buckets[bucket] += 1
            shop_rows.append(dict(
                name=shop.name, phone=shop.phone, bucket=bucket,
                trial=pkt_label(shop.trial_ends_at), paid=pkt_label(shop.paid_until),
            ))
        period_rows = _payments_in_window(start, end)
        money = _money_split(period_rows)
        pending_rows, checkout_rows = _pending_split()
        recon = None
        if ReconNote is not None:
            recon = ReconNote.query.order_by(ReconNote.id.desc()).first()
        wallet = db.session.scalar(db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.status == 'approved', Payment.tid.startswith('TEST-SIM-'))) or 0
        log.info('admin home user=%s range=%s shops=%s pending=%s', g.user.id, kind, len(shops), money['n_pending'])
        return render_template(
            'admin.html', shops=shop_rows, buckets=buckets, registered=len(shops),
            money=money, period_rows=period_rows, pending_rows=pending_rows, checkout_rows=checkout_rows,
            range_kind=kind, range_start=pkt_label(start), range_end=pkt_label(end),
            date_from=pkt(start).date().isoformat(), date_to=pkt(end).date().isoformat(),
            recon=recon, wallet=wallet, is_test_tid=is_test_tid, pkt_label=pkt_label,
        )

    @app.post('/admin/recon')
    def admin_recon():
        gate = _admin_gate()
        if gate:
            return gate
        if ReconNote is None:
            abort(404)
        raw = (request.form.get('jazzcash_rs') or '').strip()
        if not re.fullmatch(r'[0-9]{1,9}', raw):
            flash('JazzCash رقم صرف ہندسوں میں لکھیں۔' if g.lang == 'ur' else 'Enter the JazzCash amount in numbers only.')
            return redirect(url_for('admin_home'))
        start, end, _kind = period_bounds(request.form.get('range', 'month'),
                                          request.form.get('from', ''), request.form.get('to', ''), now())
        db.session.add(ReconNote(period_from=start, period_to=end, jazzcash_rs=int(raw),
                                 created_at=now(), created_by=g.user.id))
        db.session.commit()
        log.info('recon note user=%s rs=%s', g.user.id, raw)
        flash('JazzCash رقم محفوظ ہو گئی۔' if g.lang == 'ur' else 'Saved the amount you saw in JazzCash.', 'ok')
        return redirect(url_for('admin_home', **{'range': request.form.get('range', 'month'),
                                                 'from': request.form.get('from', ''),
                                                 'to': request.form.get('to', '')}))

    @app.get('/admin/payments')
    def admin_payments():
        if not g.user: return redirect(url_for('login'))
        if not g.is_admin: abort(403)
        rows, checkout_rows = _pending_split()
        wallet = db.session.scalar(db.select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.status == 'approved')) or 0
        return render_template('payments.html', rows=rows, checkout_rows=checkout_rows, wallet=wallet,
                               pkt_label=pkt_label)

    @app.post('/admin/payments/<int:pid>/<action>')
    def review_payment(pid, action):
        if not g.user or not g.is_admin: abort(403)
        if action not in ('approve','reject'): abort(404)
        # Atomic status claim: repeated/concurrent approvals (or a JazzCash return
        # landing at the same moment) cannot grant twice.
        status = 'approved' if action == 'approve' else 'rejected'
        if not settle(pid, status, reviewer=g.user.id):
            abort(409, 'Payment already reviewed or not found')
        payment = db.session.get(Payment, pid)
        log.info('payment %s pid=%s user=%s by=%s kind=%s', action, pid, payment.user_id, g.user.id,
                 payment_kind(payment))
        if request.form.get('next') == 'office':
            return redirect(url_for('admin_home'))
        return redirect(url_for('admin_payments'))

    @app.cli.command('upgrade-db')
    def upgrade_db():
        """POC additive upgrade: preserve existing users, add paid_until/billing_day/payment table."""
        inspector = inspect(db.engine)
        if inspector.has_table('user'):
            cols = {c['name'] for c in inspector.get_columns('user')}
            with db.engine.begin() as conn:
                if 'paid_until' not in cols:
                    column_type = User.__table__.c.paid_until.type.compile(dialect=db.engine.dialect)
                    conn.execute(text(f'ALTER TABLE "user" ADD COLUMN paid_until {column_type}'))
                if 'billing_day' not in cols:
                    column_type = User.__table__.c.billing_day.type.compile(dialect=db.engine.dialect)
                    conn.execute(text(f'ALTER TABLE "user" ADD COLUMN billing_day {column_type}'))
                for name in ('phone_verified_at', 'verify_code', 'verify_wrong_from'):
                    if name not in cols:
                        column_type = User.__table__.c[name].type.compile(dialect=db.engine.dialect)
                        conn.execute(text(f'ALTER TABLE "user" ADD COLUMN {name} {column_type}'))
                if 'trade' not in cols:
                    column_type = User.__table__.c.trade.type.compile(dialect=db.engine.dialect)
                    conn.execute(text(f'ALTER TABLE "user" ADD COLUMN trade {column_type}'))
        if inspector.has_table('payment'):
            pay_cols = {c['name'] for c in inspector.get_columns('payment')}
            with db.engine.begin() as conn:
                for name in ('method', 'gateway_code'):
                    if name not in pay_cols:
                        column_type = Payment.__table__.c[name].type.compile(dialect=db.engine.dialect)
                        conn.execute(text(f'ALTER TABLE payment ADD COLUMN {name} {column_type}'))
        if inspector.has_table('item'):
            item_cols = {c['name'] for c in inspector.get_columns('item')}
            if 'notebook_id' not in item_cols:
                with db.engine.begin() as conn:
                    conn.execute(text('ALTER TABLE item ADD COLUMN notebook_id INTEGER'))
        if inspector.has_table('ledger_entry'):
            entry_cols = {c['name'] for c in inspector.get_columns('ledger_entry')}
            if 'ledger_id' not in entry_cols:
                with db.engine.begin() as conn:
                    conn.execute(text('ALTER TABLE ledger_entry ADD COLUMN ledger_id INTEGER'))
        db.create_all()
        for user in User.query.filter(User.paid_until.isnot(None), User.billing_day.is_(None)):
            local = pkt(user.paid_until)
            if local:
                user.billing_day = local.day
        db.session.commit()
        import main as app_main
        from inventory import upgrade_notebook_schema
        upgrade_notebook_schema(db, User, app_main.Item, app_main.Notebook, now)
        print('POC billing schema ready. Existing data preserved.')
