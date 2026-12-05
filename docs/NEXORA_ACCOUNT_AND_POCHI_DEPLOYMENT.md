# NEXORA account, export bundles and Pochi deployment

NEXORA is an independent product. It does not use RevelaCode login sessions, RevelaCode subscription entitlements, or RevelaCode collection credentials.

## Required backend environment

Configure these on the NEXORA API service (not on the RevelaCode backend):

| Variable | Purpose |
| --- | --- |
| `NEXORA_DATABASE_URL` | Private Neon PostgreSQL connection string. This is required for account sessions, payments and entitlements. |
| `NEXORA_AUTH_REQUIRED` | Set to `true` in production. |
| `NEXORA_POCHI_MERCHANT_NUMBER` | The NEXORA Pochi la Biashara receiving number explicitly confirmed by the account owner. |
| `NEXORA_EXPORT_BUNDLE_PRICES_KES` | JSON object with positive KES prices for starter, creator and studio export bundles. Leave unset until prices are approved; checkout remains disabled. |
| `NEXORA_ADVANCED_SERVICE_PRICES_KES` | JSON object with a positive KES price for advanced_services (a 30-day optional pass). Leave unset until approved. |
| `NEXORA_PAYMENT_VERIFICATION_SECRET` | High-entropy secret held only by the NEXORA server/operator. |
| `NEXORA_CORS_ORIGINS` | Comma-separated NEXORA frontend origins only. Production: `https://revelacode.co.ke`; local development: `http://localhost:5174,http://127.0.0.1:5174`. |
| `NEXORA_SESSION_DAYS` | Optional session lifetime (default 30 days, capped at 90). |

Use the Neon connection string in a private Render environment variable. Never put credentials, merchant secrets or the connection string in Vite's `.env.production`, frontend source, a public repository, or the browser.

Set `NEXORA_POCHI_MERCHANT_NUMBER` on the NEXORA API service to the exact Pochi la Biashara number confirmed by the owner, preserving any leading zero.

The number is a customer-facing payment destination. Do not put it in Vite frontend source or treat it as an authentication secret.

Set the price maps only after approving the actual KES prices. Accepted structures are:

- Export bundles: `{"starter": <positive integer>, "creator": <positive integer>, "studio": <positive integer>}`
- Advanced Services: `{"advanced_services": <positive integer>}`

Do not set zero prices. Leave an unapproved price unset; checkout for that product stays unavailable.

## Independent NEXORA identity

- `POST /api/v1/auth/register` creates an NEXORA account.
- `POST /api/v1/auth/login` issues an independent NEXORA bearer session.
- `GET /api/v1/auth/me` validates the current NEXORA session.
- `POST /api/v1/auth/logout` revokes that session.

Passwords are stored as PBKDF2-HMAC-SHA256 hashes. Session tokens are stored as SHA-256 digests. The identity layer intentionally reads only `NEXORA_DATABASE_URL`; it does not fall back to a generic `DATABASE_URL` that could belong to RevelaCode.

## Export-credit and optional Advanced Services model

NEXORA does not require a monthly Creator Flow plan to create, save, edit, generate or playtest projects. Capacity presets in Creator Flow (Basic, Standard, Pro and Studio) describe workload limits; they are not paid subscriptions.

Customers purchase export bundles:

- Starter: 3 platform-export credits.
- Creator: 5 platform-export credits.
- Studio: 10 platform-export credits.

One credit is reserved when a platform export job is accepted. It is consumed after a successful export, and a failed export attempts to return the reserved credit. A separate successful export for another target or a later improved game version uses another credit. Scene generation, project editing and playtesting do not consume export credits.

Advanced Services is a separate optional 30-day subscription. It is intended for advanced monetization, analytics and publishing integration capabilities. It has no automatic renewal or automatic charge; the customer explicitly purchases another period. It does not expire or lock the customer's projects.

A creator's game monetization is separate from the creator's NEXORA subscription. The creator connects their own publisher/payment accounts, defines their own in-game product IDs and pricing, and receives the revenue through those accounts. NEXORA does not claim ownership of a game or its revenue.

## Pochi la Biashara collection and reconciliation

Customer checkout uses the NEXORA Pochi la Biashara merchant number, a unique payment reference and the exact configured amount. The customer pays using the M-PESA app or USSD *334#, then submits the M-PESA receipt reference to NEXORA.

Submitting a receipt does NOT activate credits or Advanced Services. The claim remains pending until an authorised operator confirms the actual received transaction in the merchant account and verifies it through:

POST /api/v1/billing/payments/{payment_id}/verify

The verification request must include a valid NEXORA bearer session, the X-Nexora-Payment-Secret header with the server-only verification secret, and the same receipt code and amount shown in the merchant's received-payment record.

A bundle purchase is applied once after verification. An Advanced Services purchase starts or extends the customer's 30-day period only after verification. Duplicate receipt codes and mismatched amounts are rejected.

Keep the verification secret out of the frontend and never send it to a customer. The current flow deliberately does not claim to have a customer-to-Pochi automatic callback or STK push integration. Safaricom's Pochi customer guidance lists M-PESA App, USSD *334#, and the Safaricom SIM Toolkit as ways for customers to pay a Pochi merchant; the merchant uses the same M-PESA mobile number for the Pochi wallet. See the Safaricom Pochi la Biashara product guidance (https://www.business.safaricom.co.ke/products/pochi-la-biashara) and the Safaricom Daraja Business To Pochi API catalogue (https://developer.safaricom.co.ke/apis/BusinessToPochi). Do not assume a Business-To-Pochi disbursement API is an inbound collection callback.

## Production export and signing security

- Platform builds run on the creator's paired computer. The hosted API is the account and commerce control plane.
- Android debug APK creation does not require a production signing keystore. Signed Release APK and AAB builds require the project's own .jks or .keystore, alias and password.
- The creator submits the Android keystore through the local loopback agent in Publishing & Monetization. The keystore file stays in the local agent's private credentials directory; its password is stored in the operating-system credential vault through Python keyring. The cloud API never receives either secret.
- A creator should keep a separate encrypted backup of their signing keystore. Loss of the original signing identity can prevent future updates to an already-published application.
- AdMob identifiers and the creator's store subscription product IDs are project configuration only at this stage. The UI/API do not claim the AdMob SDK, Google Play Billing runtime, receipt verification or in-game entitlement service are fully integrated. Those SDK/runtime tasks must pass their own acceptance tests before real monetization is advertised as live.
- Google Play Console / App Store submission is a separate publisher workflow. Creating a signed APK/AAB is not the same as uploading it, passing store review or publishing it publicly.

## Existing projects

Cloud projects created before the NEXORA account boundary may contain legacy RevelaCode owner IDs. They are not automatically assigned to the first NEXORA user who registers. Migrate each legacy project only after confirming its rightful owner; new projects are recorded against the NEXORA account ID.

## Go-live checklist

- [ ] Provision the private Neon database for NEXORA and set `NEXORA_DATABASE_URL`.
- [ ] Set `NEXORA_AUTH_REQUIRED=true` on the production API.
- [ ] Confirm the Pochi line is enrolled and set `NEXORA_POCHI_MERCHANT_NUMBER`.
- [ ] Set approved bundle prices in `NEXORA_EXPORT_BUNDLE_PRICES_KES` and the optional 30-day Advanced Services price in `NEXORA_ADVANCED_SERVICE_PRICES_KES`.
- [ ] Generate and privately store `NEXORA_PAYMENT_VERIFICATION_SECRET`.
- [ ] Confirm CORS includes the exact production NEXORA entry origin.
- [ ] Register a test NEXORA account, sign in/out, and verify that a second account cannot see the first account's projects.
- [ ] Test a low-value incoming Pochi payment, reconcile the real statement entry, and verify export credits or the Advanced Services pass only after matching the receipt.
- [ ] Confirm successful exports consume one credit, failed exports return it, and generation/edit/playtest remain available without credits.
- [ ] Confirm signed Android release credentials stay in the local OS vault and never appear in cloud logs or API responses.


## Frontend ownership and public path

NEXORA's independent frontend source is maintained in the existing
RevelaCode frontend repository at
`musombi123/RevelaCode-Frontend/apps/nexora`. It has a separate Vite
configuration, `index.html`, React startup entry, account gate, session
storage and API client. It does not mount inside RevelaCode's React router
or use RevelaCode authentication providers.

NEXORA does not have its own Render frontend service. The existing
RevelaCode Render Static Site builds NEXORA separately into
`public/dev_nexora` and then publishes it alongside the RevelaCode root
application. Its public URL is
`https://revelacode.co.ke/dev_nexora`.

The existing RevelaCode Render Static Site must have these Rewrite rules
above the broad SPA fallback:

| Source | Destination |
| --- | --- |
| `/dev_nexora` | `/dev_nexora/index.html` |
| `/dev_nexora/*` | `/dev_nexora/index.html` |

The browser remains on the RevelaCode apex domain. Static NEXORA assets
under `/dev_nexora/assets/` are served directly from the published
directory when present.

Set the NEXORA API's `NEXORA_CORS_ORIGINS` to
`https://revelacode.co.ke` plus the local NEXORA development origins.
The API continues to use its own bearer sessions, Neon database, payment
reconciliation and entitlements. CORS is an origin policy, not an
authentication boundary; account authorization remains enforced by NEXORA.
