# Macrocorder — Tiny License Server (Planning Brief)

> Starting brief for the Architect to expand and for the Developer to build.
> Goal: sell Macrocorder, issue license keys manually after payment, have the
> app validate a key on launch, and be able to **revoke** keys and block
> **tampered** copies.

## 1. What we're building
A small backend ("license server") plus a license-check client inside the
desktop app.

Sales are **manual for now**: buyer emails, pays via GCash / Maya / bank /
PayPal, then we issue a key by hand. The server is only about licensing, not
payment.

## 2. Components
1. **License database** — stores every license and its status.
2. **Admin tools** — simple scripts to issue and revoke keys (run by the owner).
3. **Validation API** — the app calls this to check a key.
4. **License client in the app** — activates on first run, checks on each launch,
   enforces the result, works offline for a short grace period.

## 3. Core design decisions
- **Online check with offline grace.** App checks in on launch. If the server is
  unreachable, it keeps working for a grace window (e.g. 7 days) using a cached
  signed token, so flaky internet never locks out a paying user.
- **Signed responses (the real protection).** The server signs its answers with a
  private key (Ed25519). The app verifies with an **embedded public key**. This
  stops someone faking a "valid" reply with a local/fake server. This is the main
  anti-tamper defense.
- **Machine binding.** A key is tied to a device fingerprint (hashed hardware IDs)
  with a small activation limit (e.g. 2 devices), to stop one key being shared.
- **Revocation.** Owner flips a key to `revoked`; the next online check (or when
  grace expires) makes the app refuse to run.
- **Honest limit.** Client-side checks are a speed bump — a determined cracker can
  strip them since the code runs on their machine. Signing + server revocation is
  the real control. Do NOT over-invest in anti-crack early.

## 4. Data model (draft)
**licenses**: id, license_key, buyer_email, status (active/revoked/suspended),
tier, max_activations, issued_at, expires_at (nullable), notes.

**activations**: id, license_id, machine_id, first_seen, last_seen, app_version.

## 5. API (draft)
- `POST /activate` {key, machine_id, app_version} → verify key, register activation
  if under the limit, return a **signed token** {key, machine_id, exp, status}.
- `POST /validate` {signed_token OR key+machine_id} → re-check status (catches
  revocation), return a fresh signed token.
- Admin issue/revoke → CLI scripts, or a protected endpoint guarded by an admin
  secret.

## 6. App flow
1. **First run:** ask for license key → `POST /activate` → store signed token locally.
2. **Each launch:** verify cached token's signature + expiry; if online or near
   expiry, call `/validate` to refresh; if `revoked` → block; if offline within
   grace → allow.
3. **Tamper check:** verify the embedded public-key signature; optionally checksum
   the executable.

## 7. Suggested stack (cheap + matches our Python skills)
- **Server:** Python + FastAPI. **DB:** SQLite to start (one file), move to Postgres
  if needed.
- **Hosting:** a free/cheap tier (Fly.io, Render, Railway) or a ~$5 VPS. HTTPS required.
- **Crypto:** Ed25519 via `cryptography` or PyNaCl. Private key in a server secret /
  env var; public key embedded in the app.
- **Admin:** `issue_license.py` and `revoke_license.py` scripts.

## 8. Security rules (non-negotiable)
- Private signing key + admin secret live in server **environment variables**, never
  in the app and never in the repo.
- The embedded **public** key in the app is fine to be visible — that's its job.
- Payment provider / server secrets go in `.env` (already git-ignored).

## 9. Suggested build order
1. DB + issue/revoke scripts + `/activate` + `/validate` + signing; deploy.
2. App license client: activation dialog, cached token, launch check, grace period.
3. Machine binding + activation limits.
4. Tamper checks (last, and kept lightweight).

## 10. Open questions for the Architect to decide
- Grace period length and max activations per key?
- Perpetual license vs. yearly expiry?
- One tier, or multiple (e.g. Free trial / Pro)?
- Self-hosted VPS vs. managed host?
- How much tamper-checking is worth it before it stops paying off?
