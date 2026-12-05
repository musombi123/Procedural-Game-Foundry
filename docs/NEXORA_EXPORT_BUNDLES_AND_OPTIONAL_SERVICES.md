# NEXORA export bundles and optional services

## Commercial rule

NEXORA projects are creator-owned assets. A creator can register, create, open, edit, back up and keep projects without a monthly subscription. Project ownership, source files and already-created game artifacts do not expire when a balance reaches zero or an optional service ends.

The current purchase model has two independent products:

1. **Export-credit bundles** are prepaid units used when a creator starts a new platform export. Credits are shared across the creator's account and can be used on different projects.
2. **Optional advanced services** are 30-day entitlements for higher-capacity Creator Flow tiers and advanced integrations. They do not renew automatically in this implementation; creators choose when to extend them.

Editing, scene generation and playtesting do not consume export credits. A platform export reserves the configured credit cost before the local build begins. On successful artifact creation the reservation is consumed. On build failure it is released. Unsettled reservations expire after 24 hours and are returned to the creator's balance.

Default export cost is one credit for each Web, Android, Windows or Linux export. The cost can be configured independently for each platform.

## Export bundle catalogue

| Bundle | Included credits |
| --- | ---: |
| Starter | 3 |
| Creator | 5 |
| Studio | 10 |

Prices are deliberately not hardcoded in the frontend or backend. A bundle cannot be purchased until its KES price is configured by the NEXORA operator.

## Optional advanced service catalogue

| Service | Entitlement | Duration |
| --- | --- | --- |
| Creator Flow Standard | Extended story/movie workflow limits and larger production allowance | 30 days |
| Creator Flow Pro | PC-target and advanced production capacity | 30 days |
| Creator Flow Studio | Multi-episode and studio-scale workflow capacity | 30 days |
| Advanced monetization | Rewarded ads, in-app purchases and premium-content configuration | 30 days |
| Analytics Plus | Advanced analytics and reporting configuration | 30 days |
| Publishing Assistance | Release handoff and store-preparation workflow | 30 days |

The Basic Creator Flow tier is permanently included. Existing legacy paid Creator Flow entitlements remain usable through their recorded expiry, but new legacy plan checkouts are retired; new optional service purchases are made through Store & Exports.

Advanced monetization settings are checked again during export. An enabled advanced module cannot be carried into a new export after its required service entitlement expires. The creator can disable the module and still export the rest of the game using export credits.

## Production environment variables

Configure these on the **NEXORA API service only**:

| Variable | Purpose |
| --- | --- |
| `NEXORA_DATABASE_URL` | Neon PostgreSQL connection string. Required for production payment, balance, reservation and subscription records. |
| `NEXORA_POCHI_MERCHANT_NUMBER` | Enrolled NEXORA Pochi la Biashara receiving number. |
| `NEXORA_EXPORT_BUNDLE_PRICES_KES` | JSON object of operator-approved KES prices, e.g. `{"starter":499,"creator":799,"studio":1499}`. |
| `NEXORA_ADVANCED_SERVICE_PRICES_KES` | JSON object of operator-approved service prices, e.g. `{"creator_flow_standard":299,"creator_flow_pro":599,"creator_flow_studio":999,"advanced_monetization":299,"analytics_plus":199,"publishing_assistance":249}`. |
| `NEXORA_EXPORT_CREDIT_COSTS` | Optional JSON override, e.g. `{"web":1,"android":1,"windows":1,"linux":1}`. Default is one credit per platform export. |
| `NEXORA_SERVICE_SUBSCRIPTION_DAYS` | Optional duration override, 1–365 days. Default is 30. |
| `NEXORA_PAYMENT_VERIFICATION_SECRET` | High-entropy reconciliation secret held only by the NEXORA operator/API service. |

The numeric KES amounts in the examples above are illustrative configuration examples, not advertised or activated NEXORA prices. Leave product price maps unset until the operator has approved and configured real prices. Unpriced products are shown as unavailable and cannot be checked out.

Do not set Neon database credentials or the payment verification secret in the frontend or on the Local Agent.

## Payment and reconciliation

1. The signed-in creator selects a bundle or service in Store & Exports.
2. The API creates a 24-hour invoice with a unique NEXORA payment reference and displays the merchant receiving number and exact KES amount.
3. The creator pays using M-PESA / Pochi la Biashara and submits the M-PESA receipt code and amount.
4. A privileged NEXORA operator compares the submitted code and exact amount with the merchant's independent received-payment record.
5. The operator calls `POST /api/v1/commerce/payments/{payment_id}/verify` with the JSON body `{"mpesa_receipt":"QWE123456","paid_amount_kes":499}` and the `X-Nexora-Payment-Secret` header.
6. Only a successful match activates export credits or the optional service. A customer receipt claim by itself never grants access.

Receipt codes are unique across payment records. Mismatched amounts, mismatched receipt references, expired invoices and unverified claims do not activate purchases.

## Export authorization

The desktop workspace calls `POST /api/v1/workspace/projects/{project_id}/jobs` on the paired Local Agent for a `build.export` job. The Local Agent uses its in-memory account credential to reserve a credit from the cloud commerce API. The account credential and local hardware metrics are not written to project files.

The generated job ID is the idempotency key. The cloud ledger atomically reserves the required balance. A successful local build marks the reservation consumed. A failed build releases it. Editing and non-export job types do not call the export ledger.

Commerce tables are created idempotently by the API:
- `nexora_commerce_payments`
- `nexora_export_balances`
- `nexora_export_reservations`
- `nexora_service_subscriptions`

Production must use Neon PostgreSQL. The local JSON ledger is only a development/test fallback; production deliberately fails closed when `NEXORA_DATABASE_URL` is absent.

## Android release signing

Android debug builds need no release keystore. Release APK/AAB builds require the creator's own keystore, alias and password.

The Export Center sends the selected keystore only to the paired Local Agent. The file is kept outside the project/backup/export folder under the Local Agent's per-account secure-credentials directory. The directory and file receive restrictive POSIX permissions where supported. The password is validated with Java `keytool` and stored in the operating-system credential vault (Windows Credential Manager, macOS Keychain or Linux Secret Service).

Only non-secret metadata is retained next to the local credential vault. The password is inserted into Godot's export preset for the local signing operation and the original preset is restored immediately afterward. The password is not sent to the NEXORA API or written into project manifests. The user can remove the stored signing setup from the Export Center.

Windows and macOS security models differ; POSIX file permissions are best-effort on platforms where they do not apply. The OS vault must be active. The feature refuses to save the signing password through a plaintext fallback.

## Go-live checklist

- [ ] Provision Neon and configure `NEXORA_DATABASE_URL` on the NEXORA API.
- [ ] Keep `NEXORA_AUTH_REQUIRED=true` on the production API.
- [ ] Confirm the Pochi merchant number is enrolled and configure `NEXORA_POCHI_MERCHANT_NUMBER`.
- [ ] Approve and configure export bundle KES prices.
- [ ] Approve and configure optional advanced service KES prices.
- [ ] Configure `NEXORA_PAYMENT_VERIFICATION_SECRET` privately on the API.
- [ ] Test bundle checkout, receipt claim, wrong-receipt rejection and merchant reconciliation using a real low-value payment.
- [ ] Verify purchased credits become available only after reconciliation.
- [ ] Test export reservation, successful consumption, failed-build refund, idempotency and insufficient-credit denial.
- [ ] Test optional service activation, extension and expiry.
- [ ] Verify Basic Creator Flow and project editing remain available with zero credits and no optional services.
- [ ] On a supported desktop, validate Android keystore storage with the OS vault and create a signed release APK/AAB without exposing the password in project files, artifacts, logs or hosted API requests.
- [ ] Confirm every project and generated artifact remains accessible after export balance reaches zero or an optional service expires.
