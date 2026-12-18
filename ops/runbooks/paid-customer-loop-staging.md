# Paid Customer Loop — Staging Runbook

**Status:** Active · **Owner:** Engineering · **Last reviewed:** 2026-12-18 · **Source:** `fad996a`

## 1. Environment setup

Use [local reproduction](../../docs/validation/live-runtime-proof-release-gate.md#local-reproduction) from a fresh checkout. It creates a dedicated project, provisions separate database identities and leaves the proof stack running. Record the printed project name and interpolation path. A shared staging file copied over production configuration would lose the process boundaries.

## 2. Check the stack

Check [API readiness](http://localhost:8000/readiness), [customer UI](http://localhost:8080) and [Prometheus](http://localhost:9090). The isolated fixture setup enables verification tokens, logging email and multi-tenant workers. Keep it private. For real staging delivery use a separate configured environment with tokens hidden and an authorized mailbox.

## 3. Automated HTTP proof

```bash
bash deploy/scripts/paid-customer-loop-staging-proof.sh
```

This script verifies:

1. Frontend serves the SPA (`GET /`)
2. `POST /v1/onboarding/signup` → `verify-email` → `promote-bootstrap-key`
3. `GET /v1/account/me`, `/usage`, `/billing`
4. Bootstrap key cannot read billing (403) before promote

Exit code `0` means the API + frontend proxy path is healthy.

### Stripe billing proof (plan sync + ability launch)

Use a separate Stripe test environment. The generated operator stack supplies no Stripe prices. `stripe-staging-bootstrap.sh` can create test prices and copy settings into a runtime file. Its default destination conflicts with the separate process configuration. Do not run it against the proof interpolation file or production secrets.

Configure test-only keys, signing secret and Pro price on the API process and recreate that service using its own Compose project. Set `AJENDA_RUNTIME_ENV_FILE` to the protected test settings file for `stripe-billing-staging-proof.sh`. Verify the test target before invoking the script.

The billing proof script checks:

1. Onboarding path (same as above)
2. Signed `checkout.session.completed` webhook → tenant plan becomes `pro`
3. `POST /v1/ability-runtime/proofs/calendar-read` returns `202` (feature gate unlocked)

---

## 4. Manual UI walkthrough

1. Open http://localhost:8080/signup
2. Create an organization → check inbox (or use dev token link if exposed)
3. Complete `/verify-email` → `/promote` → `/dashboard`
4. Use the separately configured test API described above
5. Open `/billing` → start Stripe Checkout (requires real `sk_test_*` + `price_*` IDs)
6. For browser checkout, forward Stripe webhooks with Stripe CLI (see below)
7. Confirm plan updates on `/dashboard` (should show `pro`)
8. Launch a proof task on `/tasks` and confirm it queues

### Stripe CLI webhook forwarding (manual UI checkout)

Simulated webhook proof (`stripe-billing-staging-proof.sh`) does **not** require Stripe CLI.
For a local browser checkout, forward events to the test API with Stripe CLI.

```bash
stripe listen --forward-to localhost:8000/v1/billing/webhook/stripe
```

Copy the webhook signing secret into `STRIPE_WEBHOOK_SECRET` in the isolated test API environment and recreate that service.

---

## 5. Production cutover checklist

Before switching production env to Resend + live Stripe:

- [ ] Replace placeholder `ajenda.example.com` with your real domain in `deploy/k8s/ingress.yaml`, `configmap.yaml`, and `deploy/compose/.env.prod`
- [ ] `AJENDA_SIGNUP_VERIFY_URL_BASE` points to `https://<domain>/verify-email` (same host as ingress)
- [ ] `AJENDA_CORS_ALLOWED_ORIGINS` lists `https://<domain>` only (startup rejects localhost)
- [ ] `AJENDA_SIGNUP_EXPOSE_VERIFICATION_TOKEN=false`
- [ ] `AJENDA_EMAIL_PROVIDER=resend` with valid `AJENDA_RESEND_API_KEY`
- [ ] Stripe live keys and price IDs configured
- [ ] Stripe webhook endpoint registered for production API URL
- [ ] Frontend image deployed (`ghcr.io/<org>/<repo>-frontend:<version>`)
- [ ] Integration test `test_paid_customer_loop_real` passes in CI

---

## 6. Teardown

Use the [project-specific stop command](../../docs/validation/live-runtime-proof-release-gate.md#stopping-the-proof). It preserves volumes. Keep test and production credentials separate.
