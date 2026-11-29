# WhatsApp number verification (free)

Shops prove their number by **sending us** one WhatsApp message. We never send an OTP, so there is
nothing to pay per signup.

```
Signup ─► /verify ─► "Verify on WhatsApp" ─► WhatsApp opens: "RAKHZA 482193" ─► shop taps Send
                                                                  │
Meta Cloud API ─► POST https://<site>/whatsapp/webhook ◄──────────┘
   Rakhza checks: signature ok · code belongs to an account · message came from that account's phone
   ─► account marked verified · /verify page moves on by itself · optional "verified ✅" reply
```

- Unverified shops can still use the app. They see a green **Verify your WhatsApp number** strip.
- A code sent from a different phone does **not** verify (stops forwarded codes).
- Everything stays off until the three required keys are set.

## What it costs

Receiving messages is free. The optional "verified ✅" reply is a free-form message inside the
24-hour window the shop just opened, which Meta does not charge for under its current pricing.
Check https://developers.facebook.com/docs/whatsapp/pricing before going live.

## One-time setup at Meta

1. **A number for the API.** Use a new SIM that is *not* registered on the WhatsApp or WhatsApp
   Business app (an API number cannot also be on the phone app). Keep your support number separate.
2. https://developers.facebook.com → **My Apps → Create app** → type **Business** → add the
   **WhatsApp** product. Use (or create) your Meta Business portfolio.
3. **WhatsApp → API Setup → Add phone number.** Enter the new SIM, verify it by SMS or call, and
   set the display name to *Rakhza*. Copy the **Phone number ID**.
4. **App settings → Basic → App secret** → copy it. This is `WHATSAPP_APP_SECRET`.
5. Make up a long random string for `WHATSAPP_VERIFY_TOKEN` (for example the output of
   `python -c "import secrets; print(secrets.token_urlsafe(24))"`).
6. **WhatsApp → Configuration → Webhook → Edit**
   - Callback URL: `https://rakhza.digital/whatsapp/webhook`
     (test first with `https://staging.rakhza.digital/whatsapp/webhook`)
   - Verify token: the string from step 5 → **Verify and save** (the keys must already be live on
     that site, see below, or Meta's check fails).
   - Under webhook fields, **Subscribe** to `messages`.
7. Switch the app to **Live** mode. In development mode Meta only delivers messages from test numbers.
8. Optional, for the "verified ✅" reply: **Business settings → System users** → add a system user
   with the WhatsApp app assigned → **Generate token** with `whatsapp_business_messaging`. That
   token is `WHATSAPP_TOKEN`; the Phone number ID from step 3 is `WHATSAPP_PHONE_ID`.

Meta may ask for **business verification** for the display name or higher limits. Receiving
messages works before that.

## Keys in the vault

In `secrets/rakhza.env`, put them in the **STAGING** section first:

```
WHATSAPP_VERIFY_NUMBER=923XXXXXXXXX   # the API number with country code, digits only (Meta test numbers start with 1555)
WHATSAPP_VERIFY_TOKEN=...
WHATSAPP_APP_SECRET=...
WHATSAPP_TOKEN=...                    # optional
WHATSAPP_PHONE_ID=...                 # optional
```

Then `python scripts/vault.py lock`, commit and push, then on the VPS:
`python3 scripts/vault.py unlock && bash deploy/update.sh staging`.

One Meta app has one webhook URL. Test on staging, then move the keys to the shared or production
section, point the webhook at `https://rakhza.digital/whatsapp/webhook`, and deploy production.

## Checking it works

1. Sign up on staging with a real phone → you land on **Verify your number**.
2. Tap **Verify on WhatsApp** → Send.
3. Within a few seconds the page moves to the dashboard and says the number is verified.
4. Logs: `docker compose --env-file .env.prod logs web_staging | grep "whatsapp verify"`.
