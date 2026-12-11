# Moksha Collections — Website

A custom storefront for Moksha Collections, replacing the previous Zoho Commerce
site. Same exact brand colors and logo, built as a decoupled React frontend +
Python (FastAPI) backend so it can later be wrapped for iOS/Android (e.g. with
Capacitor) without a rewrite.

```
mc website/
├── frontend/   React + TypeScript (Vite) single-page app
├── backend/    FastAPI REST API backed by Supabase (schema: moksha_collection)
└── render.yaml Render Blueprint — deploys frontend + backend as 2 services
```

## Brand
- Onyx `#0E0A14`, Warm White `#FAF7F2`, Magenta `#E10A8C` / hover `#B80873`,
  Crystal Silver `#C8CAD0`, header/footer black `#000000`.
- Fonts: Playfair Display (display) + Inter (body).
- Logo/favicon: `frontend/public/assets/logo/`.

## Local development

### 1. Backend
```
cd backend
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -r requirements.txt
copy .env.example .env        # then fill in Supabase credentials
uvicorn app.main:app --reload --port 8000
```

### 2. Frontend
```
cd frontend
npm install
copy .env.example .env
npm run dev
```
Vite dev server runs on http://localhost:5173 and proxies `/api` to the
backend on port 8000.

### Vendor dashboard foundation
Run `backend/sql/031_vendor_marketplace.sql` in the Supabase SQL editor after
the preceding migrations, then run `backend/sql/032_vendor_creator_stock_sync.sql`
before deploying or using the updated vendor features. Migration 031
creates vendor accounts, product requests, visit tracking, the product/order
ownership columns, and public logo/private request-image storage buckets.
Confirm the target Supabase project before running it; the migration is not
run automatically.

Admins create vendor logins under **Vendors** in the existing admin panel.
Each account needs a store name, description, logo, one or more store categories,
username and password (at least 12 characters). There is no public registration
page. Share credentials securely. Vendors sign in at `/vendor/login`; their
product requests contain descriptions, prices, material, images and variant
quantities and one photo per variant, and remain pending for staff review. Request images are stored in a
private bucket. Under **Vendors → Review product requests**, admins can inspect
the submissions and approve or reject pending requests. Rejections require a
reason visible to the vendor. Approval atomically queues one Creator stock
record per variant. The background worker retries failed transfers, and staff
can inspect their status in the request detail. Products are not published to
the website. There is not yet a vendor password-reset screen.

Creator must have the `Vendor_stock` form, the `Vendor_stock_Report` report,
and a unique `Stock_Sync_Key` field, as documented in
`creator/Vendor_stock_fields.md`. The report must expose the key and image
fields. Creator OAuth needs form-create, report-read and report-create access.
The Creator worker uses `skip_workflow: ["all"]` for stock record and image
creation; blueprints and approvals may still run. Old pending requests without
one mapped photo per variant cannot be approved and must be resubmitted.
Approval and transfer status do not imply website publication.

The inbound Creator vendor webhook is disabled by default. After migration
`backend/sql/033_creator_vendor_webhook.sql` it can queue targeted fetches into
the private `creator_vendor_snapshots` table using a separate
`CREATOR_VENDOR_WEBHOOK_SECRET`. `CREATOR_VENDOR_WEBHOOK_ENABLED=true` enables
the endpoint and its retry worker; leave it off until deployment and testing.
The webhook returns 202 only after queuing, not after synchronization. Creator's
report must expose all fields listed in `creator/Vendor_stock_fields.md`.
Snapshots include Creator image references, not copied images. Hourly Creator
reconciliation queues the report records for snapshot refresh when Creator
credentials are configured; set `CREATOR_VENDOR_RECONCILIATION_ENABLED=false`
to stop it. This is not a storefront product sync, stock reservation, or
deletion handler.
The existing outbound approval job skips Creator form workflows. Migration 034
queues an inbound snapshot when a transfer completes, without relying on those
workflows.

Apply migrations `034_creator_vendor_products.sql`,
`035_vendor_stock_operations.sql`, `036_vendor_checkout.sql`, and
`037_vendor_publish.sql`, in order, after migration 033. Back up the database
and confirm the target Supabase project before running them; migrations are not
applied automatically.

The backend defaults `CREATOR_VENDOR_PRODUCT_SYNC_ENABLED` and
`CREATOR_VENDOR_STOCK_OPERATIONS_ENABLED` to `true`. Apply all four migrations
and configure the Creator report/form permissions before starting the workers.
An explicit `false` setting disables the corresponding feature. If
`ZOHO_VENDOR_INVOICE_ITEM_ID` is set, it must identify an active Zoho Inventory
service item; otherwise the application creates or locates its vendor service
item. The product worker only publishes an
approved, linked product after its Creator stock snapshot is synchronized.
The snapshot worker also retries completed transfers that have no website
product, without overriding active retries or recorded synchronization errors.
The stock worker handles website reservations, vendor stock adjustments,
cancellation/return restocks, and invoice retries; the admin vendor page shows
pending conflicts and invoice issues for recovery. Vendor invoices are emailed
to the customer's account email with the PDF attachment; a missing address or
Zoho delivery failure remains visible as a retryable admin invoice issue.
If a matching Zoho customer contact is inactive, the invoice worker creates or
reuses an active order-specific website contact without reactivating the old one.
Creator stock updates
require report-update OAuth permission. Direct Creator edits can still race
website stock updates; they are not a distributed transaction.
Removed cart items stay removed if their stock release is temporarily blocked.
The browser retries the release and blocks checkout until it is accepted;
Creator synchronization continues in the stock worker and conflicts require
staff review.

For store visibility and deletion, apply `backend/sql/039_vendor_deletion_safety.sql`
after migration 037. Store controls stay disabled until it is applied. This
also replaces the incomplete 038 draft if it was already run. Creator must grant
`ZohoCreator.report.DELETE` on `Vendor_stock_Report`; Creator blueprints cannot
be skipped by its API and must not modify invoices on stock deletion. Check
these permissions and workflows before using deletion.

Admins can hide or show a store without disabling its vendor login. Deletion
requires all orders to be delivered or cancelled, no requested returns, active
cart holds, or unfinished stock work. It hides and disables the store, waits
two minutes for prior sync activity, then deletes only that vendor's Creator
stock and website data. The background worker retries failures, which are
shown on the admin store page. Customer orders and invoice jobs are preserved;
ordered product details and images needed by order history remain available.
Deletion is permanent. Do not edit the vendor's stock directly in Creator while
deletion is in progress.

The Clothing, Accessories and Sarees landing pages list their existing Moksha
collection alongside vendor shops. A vendor store visit is counted once per
browser session, with a new session after 30 minutes between store visits;
the dashboard and admin show the all-time total and the last 30 UTC days.
These are visits, not verified unique customers, and tracking begins when
this feature is deployed; it cannot recover earlier visits.

Hourly Creator reconciliation remains enabled by default when Creator
credentials are configured. It refreshes snapshots and reconciles missing
report records; it does not reserve stock or replace the inbound webhook.
Enable `CREATOR_VENDOR_WEBHOOK_ENABLED` and set a separate
`CREATOR_VENDOR_WEBHOOK_SECRET` if Creator is configured to send change
notifications. A webhook response of 202 means the event was queued, not that
the product has already appeared in the storefront.

### Product search
Search groups matching products with the same non-empty Zoho product group name into
one design card before calculating totals and pages. Products without a group name
remain separate. Searches can still find a particular variant by its colour,
name or SKU; the card links to a matching variant, where the other variants
are available on the product page.

The Zoho delivery service item (SKU `DELIVERY`) and test items (SKUs beginning
`TEST-`) are excluded from the customer catalog and sync, even if marked for
the website in Zoho. Delivery fees still appear normally during checkout.

### Category visibility
The Clothing, Saree, and Accessories category pages show a subcategory only
when it contains at least one active storefront product with a valid category
hierarchy. As with Saree, stock quantity is not checked for category visibility.
Changes appear after the Zoho sync; category lists may be cached for up to five
minutes. Zoho subcategory names must also be supported by the website's category
mapping; unrecognized names are routed to Others.

### Traffic source analytics
The admin Analytics page shows tracked visit counts and percentages by source.
Attribution uses the landing link's `utm_source` tag; visits without a tag are
counted as Direct / Untagged, even when they originated elsewhere. Counts are
visits per browser session, not individual identified customers.

### Sub-subcategories
Run `backend/sql/028_product_sub_subcategories.sql` in the Supabase SQL editor
before deploying this version. The hourly sync reads Zoho's **Product Sub sub
category** custom field alongside **Product Category** and **Product Sub
Category**. Products with a sub-subcategory but a missing parent category or
subcategory are hidden from the storefront until the parent fields are filled.
Existing products without a sub-subcategory retain their current behavior.

On each subcategory page, the filter starts at **All**. The circular filters
use the Moksha placeholder and appear only for sub-subcategories with at least
one active, in-stock product in that category and subcategory. Changes appear
after the hourly sync; catalog responses may be cached for up to one minute.

### Homepage visibility
The admin **Show and Hide** page has separate switches for the homepage's Under 5
BHD, Clearance Sale, and Discounts sections. Changes are saved in Supabase
`app_state`; refresh an already open homepage to see them. All three are visible
until settings are saved. The former Banner admin page is no longer available,
but its stored banner data is not deleted. `/home-test` redirects to the homepage.
For a new database, run `backend/sql/027_app_state.sql` in the Supabase SQL editor.

### Maintenance developer access
Saving or removing the developer bypass password requires a successful Supabase
`app_state` write. A successful change immediately invalidates all existing
bypass cookies; connected pages receive a live refresh notification, with
periodic and tab-visibility checks as fallbacks. Disconnected or suspended
pages update when they reconnect or resume. The previous password is rejected.
The super-admin **Clear all passwords & log out developers** button removes the
single stored bypass password and disables developer access until a new one is
saved; it does not change customer, admin, or super-admin passwords.
Maintenance state is held in the running process, so this behavior assumes the
single backend process configured in `render.yaml`.

### Hourly product image sync
Super admins can stop or re-enable automatic Zoho syncing in the Overview sync
card. The setting is stored in Supabase `app_state` (run migration 027 first);
if it cannot be read, automatic sync is skipped and the error is logged. It
defaults to enabled when no setting has been saved. A sync already running may
finish after it is stopped; wait for it to finish before resetting products.
The switch does not stop manual syncs or separately scheduled scripts, including
`light_sync.py`. Re-enabling takes effect at the next scheduled check (normally
within one hour), or at the next application startup.
The deployed scheduler publishes its next check and heartbeat to `app_state`, so
local and deployed super-admin pages show the same schedule. If the heartbeat
is over 60 seconds old, the scheduler is shown as offline instead of displaying
a countdown. The next check is measured after the previous check or sync
completes; database errors can cause an attempt to be skipped.

Exactly one backend process must run the scheduler: set
`ZOHO_AUTOMATIC_SCHEDULER_ENABLED=true` on the single deployed Render process
(as in `render.yaml`), and set it to `false` locally and on any other instances.
It defaults to `true` to preserve existing deployments. This is a deployment
constraint, not a distributed lock;
enabling multiple scheduler processes can cause overlapping syncs and incorrect
shared status. The setting controls only the scheduler, not cart expiry or
manual syncs. Deploy this version before expecting the shared countdown locally.

The hourly Zoho sync checks image document IDs for existing and new online products.
Images with the same stored document ID are not downloaded again; new or changed
images are compressed and stored with content-versioned URLs. If an image download
fails, the previous image is retained and the next sync retries it. A full sync
uses the same image check, while the single-product refresh forces a download.
This relies on Zoho changing the image document ID when its image is replaced.

Zoho sync saves item group IDs and names to each product. Variant grouping uses
the exact non-empty group name, not Website Serial or group ID; items without a
group name stay separate. Full and hourly syncs update group names and recalculate
primary variants. Run `backend/sql/029_zoho_product_groups.sql` before deploying
or running these syncs. After deploying, run a sync before opening the catalog so
existing products' group names and primary variants are recalculated. Missing or
invalid Zoho group fields cause an explicit sync error rather than overwriting
stored group information.
Run `backend/sql/030_zoho_group_name_index.sql` to index the group-name lookups.

To run the same light sync once from the Render Shell, from the project root:

```sh
python -u backend/light_sync.py
```

Wait for the deployed version to include this script before running it. It reports
progress and errors in the shell, does not alter the hourly schedule, and should
not be run while another sync is in progress.

### Super-admin customer support sessions
The super-admin Customers tab searches customer names, email addresses and phone
numbers. Open an active customer to start a separate 30-minute session without
their password. Configure `IMPERSONATION_PASSWORD_1` and
`IMPERSONATION_PASSWORD_2` as secret environment variables on the backend, then
enter them in order for each session. If either is missing, sessions are disabled.
Five incorrect attempts lock that IP for one hour per backend process; this
in-memory lock does not persist across restarts or coordinate multiple instances.
The session has full customer permissions, including purchases,
and uses its own browser-session cart rather than the customer's local cart.
Session starts and write requests are logged through the super-admin audit logger;
the dashboard's in-memory audit list is temporary, so retain server logs as needed.
Customer support sessions obey maintenance mode, and do not bypass disabled or
banned accounts. Close the support window or use End session when finished.
Ending a session removes the token from that window; a copied token remains valid
until its 30-minute expiry.

## Database (Supabase)
All tables live in the **`moksha_collection`** schema — never `public`.

1. In the Supabase dashboard: **Project Settings → API → Exposed schemas**,
   add `moksha_collection` (this can't be done via SQL).
2. Run `backend/sql/001_schema.sql` in the Supabase SQL editor.
3. Run `backend/sql/002_seed_reference_data.sql` — seeds size charts and the
   header announcement bar text only. **Categories and products are left
   empty on purpose** until real content is provided.
4. Run `backend/sql/003_customers_and_addresses.sql` — creates the customer
   accounts and international delivery-address tables used by the login/
   register system.

## Offline Zoho sales webhook
Run `backend/sql/016_zoho_offline_sale_webhook.sql` in Supabase before enabling
the offline-sale webhook. Set `ZOHO_OFFLINE_SALE_WEBHOOK_SECRET` to the same
long random value in the local backend `.env`, Render environment, and the
automation's `X-Webhook-Secret` header. Generate one with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`; don't put it in
the request body or a public post.

Use `POST http://127.0.0.1:8000/api/webhooks/zoho/offline-sale` locally or
`POST https://moksha-collections.onrender.com/api/webhooks/zoho/offline-sale`
after deployment. This matches the "Notify Website Stock Out" webhook
configured on the Invoice module in Zoho Inventory (Settings → Automation →
Workflow Actions → Webhooks), which sends:

```json
{
  "source": "${Invoices.Source}",
  "invoice_id": "${Invoices.Invoice ID}",
  "invoice_number": "${Invoices.Invoice Number}",
  "line_items": [
    {
      "item_id": "${Invoices.LineItems.Item ID}",
      "name": "${Invoices.LineItems.Item Name}",
      "sku": "${Invoices.LineItems.SKU}",
      "quantity_sold": "${Invoices.LineItems.Quantity}"
    }
  ]
}
```

The endpoint immediately reduces matching Supabase stock. Repeated deliveries
for the same `invoice_id` are ignored, so Zoho retrying the webhook does not
deduct stock twice. Zoho's own sale changes its inventory; the regular
inventory sync later reconciles the website count to Zoho.

Zoho's webhook editor must also send the header `X-Webhook-Secret` with the
same value as `ZOHO_OFFLINE_SALE_WEBHOOK_SECRET`, or every delivery is
rejected with `401`.

## Accounts, login & delivery addresses
- Customers register/log in with email + password (bcrypt-hashed, JWT session
  token, 14-day expiry). See `backend/app/routers/auth.py`.
- Each customer can save multiple delivery addresses with full international
  fields (country, phone country code, state/region, postal code, delivery
  notes) — `backend/app/routers/addresses.py` and the frontend `/addresses` page.
- Set `JWT_SECRET_KEY` to a long random value in production (generate one with
  `python -c "import secrets; print(secrets.token_urlsafe(48))"`) — never reuse
  the local dev value in `.env.example`.

## Deploying to Render
`render.yaml` defines **one** Render web service (`moksha-collections`) that
builds the frontend, then starts FastAPI, which serves the API under `/api`
*and* the built frontend (`frontend/dist`) from the same process/URL — see
the bottom of `backend/app/main.py`. This only activates when
`frontend/dist` exists; local dev (no build present) is unaffected and keeps
using the separate Vite dev server + `--reload` backend as described above.

`VITE_API_BASE_URL` is set to `/api` (same-origin, relative) at build time,
so there's no separate frontend URL to wire up — just set the backend's
secret env vars (Supabase, JWT, Zoho, SMTP, admin password), deploy, and set
`ALLOWED_ORIGINS`/`FRONTEND_BASE_URL` to the service's own Render URL once
you know it.

## Future: iOS / Android
The frontend is a plain React SPA calling a REST API — no server-side
rendering lock-in — so it can be wrapped with [Capacitor](https://capacitorjs.com/)
later (`npm install @capacitor/core @capacitor/cli`, `npx cap init`, `npx cap add ios|android`)
and shipped as native apps against the same backend.
