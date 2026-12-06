# AppAnalytics

Backend for receipt, invoice, ledger and spreadsheet ingestion with duplicate
detection, merge review and monthly/yearly/item/ledger reporting.

Authentication uses email/password accounts and signed, HttpOnly session cookies.
Protected API operations are scoped to the authenticated user's ID. Existing
records owned by the legacy public workspace stay separate and are not reassigned
to the first new account.

## Stack

- Python 3.12, FastAPI, Uvicorn
- PostgreSQL 16, SQLAlchemy 2.0 async + psycopg, Alembic; asyncpg for test utilities
- pandas / openpyxl / xlrd, pdfplumber, pdf2image + pytesseract (OCR), OpenAI vision extraction, Pillow, imagehash, rapidfuzz
- Pydantic v2, pytest / pytest-asyncio / httpx, ruff

## Architecture

The frontend uses the Next.js App Router for URL entry points and keeps
feature-specific screens and behavior under `frontend/src/features/`:

- `frontend/src/app/` contains thin route files and the root layout.
- `frontend/src/features/<feature>/` owns each feature's page, data/model logic,
  and feature-only components.
- `frontend/src/components/` contains UI shared across features.
- `frontend/src/lib/` contains shared API and transport types.

The backend keeps a layered structure:

- `app/api/` handles HTTP routing, request validation, and response formatting.
- `app/services/` owns database queries and application use cases.
- `app/schemas/` defines API input/output contracts.
- `app/models/` defines persistence entities.
- `app/core/` contains shared configuration, database, and request infrastructure.

Keep route handlers focused on HTTP concerns and call services for reusable
query or business logic. Feature-specific frontend components should remain
inside their feature unless they are genuinely shared.

## Quick start (Docker development)

Docker Compose starts a local PostgreSQL 16 database and the API. Its database
data is kept in a named volume. The development database uses local-only
credentials; do not reuse them in production.

Set a signing key in your shell before starting the application. In PowerShell:

```powershell
$env:AUTH_SECRET_KEY = (& python -c "import secrets; print(secrets.token_urlsafe(48))")
docker compose up --build
# API: http://localhost:8000
# Docs: http://localhost:8000/docs
# Health: http://localhost:8000/health
```

The app waits for PostgreSQL to become healthy, runs `alembic upgrade head`, then
starts Uvicorn. The app container connects to the database using the Compose
service name `db`; `POSTGRES_PORT` controls the port exposed on your machine.
OCR in Docker includes English + Nepali (`tesseract-ocr-eng`, `tesseract-ocr-nep`).

## Local development

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env
$env:AUTH_SECRET_KEY = (& python -c "import secrets; print(secrets.token_urlsafe(48))")
# Start the local PostgreSQL service (keep it running while developing).
docker compose up -d db
alembic upgrade head
uvicorn app.main:app --reload
pytest
```

For local Python development, `.env` uses `localhost:5432` to reach the Compose
database. If you changed `POSTGRES_PORT`, update the port in `DATABASE_URL` too.
For production, deploy the API with `ENVIRONMENT=production` and set `DATABASE_URL`
to the hosted PostgreSQL connection URL in the hosting provider's environment
settings. Production should not use the local Compose database or its development
credentials. For Render, use the database's internal URL from a Render service.

## Configuration

All settings come from environment variables or `.env`; see `.env.example`.
Authentication is enabled by default and requires `AUTH_SECRET_KEY` to be set to
at least 32 bytes. The key must be available to the backend process (or in `.env`);
Docker Compose refuses to start the app container without it. Set
`AUTH_COOKIE_SECURE=true` in production (production environment mode also forces
secure cookies). New accounts can register with email and a password of at least
12 characters. Passwords are stored using Argon2id hashes, not plaintext.
`AUTH_ENABLED=false` exists only for isolated legacy/test workspaces; do not
disable authentication in production.
API requests are limited to 120 per 60 seconds per client IP by default.
Registration and login are limited to 5 requests per 60 seconds. Limits are
stored in process memory, so each worker/instance has a separate quota. For
multi-worker or multi-instance deployments, enforce a shared limit at the trusted
proxy or use a shared rate-limit store. Behind a proxy, configure Uvicorn to trust
only that proxy's forwarded headers; never trust arbitrary `X-Forwarded-For`
values.
Responses also include Helmet-style security headers (including `nosniff`,
frame protection, and a restrictive CSP for API responses); HSTS is sent only
when `ENVIRONMENT` is `production`/`prod` or secure cookies are enabled. The
Swagger and ReDoc pages omit CSP so their bundled UI can load.
Highlights:

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Local URL in `.env.example`; hosted URL in production | PostgreSQL connection URL |
| `AUTH_ENABLED` | `true` | Require an authenticated account for application APIs |
| `AUTH_SECRET_KEY` | — | Secret for signing expiring session cookies; required when auth is enabled |
| `AUTH_ACCESS_TOKEN_MINUTES` | `60` | Session lifetime |
| `AUTH_COOKIE_NAME` | `appanalytics_session` | HttpOnly session cookie name |
| `AUTH_COOKIE_SECURE` | `false` | Mark cookies Secure; always enabled in production environment mode |
| `RATE_LIMIT_REQUESTS` | `120` | API requests per client IP per fixed window |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | General API rate-limit window in seconds |
| `AUTH_RATE_LIMIT_REQUESTS` | `5` | Login/register requests per client IP per fixed window |
| `AUTH_RATE_LIMIT_WINDOW_SECONDS` | `60` | Login/register rate-limit window in seconds |
| `STORAGE_DIR` | `./storage` | Upload storage root |
| `STORAGE_BACKEND` | `cloudinary` | `cloudinary` or `local` |
| `CLOUDINARY_URL` | — | Cloudinary account URL; required for Cloudinary storage |
| `CLOUDINARY_FOLDER` | `appanalytics` | Cloudinary asset folder |
| `MAX_UPLOAD_MB` | `25` | Per-file size limit |
| `MAX_BATCH_FILES` | `20` | Files per batch |
| `OCR_LANG` | `eng+nep` | Tesseract languages |
| `AI_EXTRACTION_ENABLED` | `false` | Use OpenAI vision for image/PDF receipts |
| `OPENAI_API_KEY` | — | Backend-only API key; required when AI extraction is enabled |
| `OPENAI_MODEL` | `gpt-4.1-mini` | OpenAI model for structured receipt extraction |
| `WORKER_ENABLED` | `true` | DB-backed processing worker |
| `AUTO_MERGE_EXACT` | `false` | Auto-apply only exact duplicate suggestions |
| `ENABLE_BS_DATES` | `true` | Parse Nepali BS dates and convert to AD |
| `DEFAULT_DATE_SYSTEM` | `auto` | `auto`, `ad`, or `bs` |

New uploads use authenticated Cloudinary assets by default. Configure
`CLOUDINARY_URL` in the backend `.env` file (never in `frontend/.env` or source
control). Originals are retained in Cloudinary for reprocessing. The worker
downloads a verified temporary copy for extraction and removes that temporary
file afterward. Existing documents stored locally continue to use their local
files; changing the backend does not migrate those files.

AI extraction is opt-in. Set `AI_EXTRACTION_ENABLED=true` and configure
`OPENAI_API_KEY` in the backend `.env` (or the Docker Compose environment) to
send image/PDF source files to OpenAI for structured receipt extraction. CSV and
Excel extraction is unchanged. With AI extraction disabled, the existing local
OCR/PDF extractors are used. OpenAI output still passes through the application's
deterministic normalization and review flow; no OpenAI call is made by tests.

## Conventions

- Money is always `NUMERIC` / `Decimal`; floats are never used for amounts.
- Dates are stored as canonical AD. BS (Bikram Sambat) input is converted on ingest
  and a BS display value is returned where useful.
- Rows without an explicit direction default to purchased/expense; recognized
  sales, income, gain, or profit signals are treated as credit. Conflicting debit
  and credit columns remain unclassified for review.
- Source files use generated identifiers; original filenames are metadata only.
- Duplicates and merged rows are excluded from reports by default, never deleted.
- Merges are audited and can be undone. Merged transaction rows remain visible as
  merged cards pointing to their primary row.
- A transaction row deleted by a user is soft-deleted (`deleted_at`) and can be
  restored; it is excluded from duplicate detection and reports while deleted.
- Report aggregation happens in SQL (`date_trunc` / window functions), not Python loops.

## API

Base URL: `/api/v1` (health is `/health`).

### System / settings
| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness + database check |
| `POST` | `/api/v1/auth/register` | Register and sign in with email/password |
| `POST` | `/api/v1/auth/login` | Sign in and set the HttpOnly session cookie |
| `POST` | `/api/v1/auth/logout` | Clear the session cookie |
| `GET` | `/api/v1/auth/me` | Get the signed-in account |
| `GET` | `/api/v1/settings` | Current account settings |
| `PATCH` | `/api/v1/settings` | Update account settings (e.g. `auto_merge_exact`) |

### Uploads / documents
| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/v1/uploads` | Mixed multi-file batch upload (`files[]`) |
| `GET` | `/api/v1/uploads/batches` | List upload batches |
| `GET` | `/api/v1/uploads/batches/{id}` | Batch with per-file results |
| `GET` | `/api/v1/documents` | List documents (soft-deleted hidden by default; `include_transactions=true` groups current rows under each document) |
| `GET` | `/api/v1/documents/source-records` | Resolve transaction/document IDs to source document names for grouped duplicate review |
| `GET` | `/api/v1/documents/{id}` | Document and its extracted transaction rows (`include_deleted_items=true` includes deleted rows) |
| `PATCH` | `/api/v1/documents/{id}/transactions/{transaction_id}` | Correct an item's name, quantity, unit price and line total |
| `PATCH` | `/api/v1/documents/{id}/transactions/{transaction_id}/review` | Set `needs_review` on an individual transaction row |
| `DELETE` | `/api/v1/documents/{id}/transactions/{transaction_id}` | Soft-delete an individual row |
| `POST` | `/api/v1/documents/{id}/transactions/{transaction_id}/restore` | Restore a soft-deleted row |
| `DELETE` | `/api/v1/documents/{id}` | Soft-delete a document |
| `POST` | `/api/v1/documents/{id}/reprocess` | Queue re-extraction (blocked when applied merges exist) |

Upload form fields (optional batch hints): `hint_direction`, `hint_currency`,
`hint_date`, `hint_date_system` (`auto`, `ad`, `bs`). Each file is validated and
stored independently; a mixed batch can finish as `partial` without losing successful files.

### Duplicates / merge review
| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/v1/duplicates/scan` | Scan current rows/documents and generate suggestions |
| `GET` | `/api/v1/duplicates` | List duplicate candidates |
| `GET` | `/api/v1/duplicates/{id}` | Candidate detail |
| `PATCH` | `/api/v1/duplicates/{id}` | Confirm/reject a candidate (`{"status":"confirmed|rejected"}`) |
| `GET` | `/api/v1/merge-suggestions` | List merge suggestions |
| `GET` | `/api/v1/merge-suggestions/{id}` | Suggestion detail |
| `GET` | `/api/v1/merge-suggestions/{id}/preview` | Preview primary/members/conflicts |
| `POST` | `/api/v1/merge-suggestions/{id}/apply` | Apply a suggestion (optional field overrides / combine quantities) |
| `POST` | `/api/v1/merge-suggestions/{id}/dismiss` | Dismiss and remember the pair |
| `POST` | `/api/v1/merge-suggestions/bulk-apply` | Apply several suggestions atomically |
| `POST` | `/api/v1/merges` | Manual merge (transaction/item/document) |
| `GET` | `/api/v1/merge-operations` | List merge operations |
| `GET` | `/api/v1/merge-operations/{id}` | Operation detail |
| `POST` | `/api/v1/merge-operations/{id}/undo` | Undo an applied merge |

### Items
| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/items` | List canonical items with current rows in non-deleted documents (`q` searches name/aliases; recoverable deleted rows stay available) |
| `GET` | `/api/v1/items/{id}` | Canonical item, aliases, and source rows grouped by document (`include_deleted=true` includes deleted rows) |
| `GET` | `/api/v1/items/{id}/aliases` | List aliases |
| `POST` | `/api/v1/items/{id}/aliases` | Add alias |
| `DELETE` | `/api/v1/items/{id}/aliases/{alias_id}` | Remove alias |

### Reports
| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/reports/monthly` | Monthly line-amount, debit/buy, credit/sell and net totals, with a date-range total per currency |
| `GET` | `/api/v1/reports/yearly` | Yearly totals |
| `GET` | `/api/v1/reports/items` | Item totals |
| `GET` | `/api/v1/reports/ledger` | Chronological ledger with running balance (paginated) |
| `GET` | `/api/v1/reports/uploads` | Paginated upload batches, per-file/document row totals, and overall totals |

Report filters: `date_from`, `date_to`, `currency`, `direction`, `include_duplicates`,
`include_merged`. Duplicates/merged rows are excluded by default; undated rows are
returned in a separate `undated` bucket.

## Data flow, document identity and card behavior

- Each upload request creates an `UploadBatch`; each submitted file has its own
  `UploadBatchItem` with its filename, status, size, hash, and error (if any).
- A successfully ingested, unique file creates a `Document`. Extracted
  transactions belong to that document and retain their own item name, quantity,
  unit price, line total, currency, direction, reference, date, and review status.
  The Documents screen presents those rows as cards under their source document.
- An exact duplicate file is still recorded in the later batch as a
  `duplicate` upload item linked to the already-existing document. It does not
  create a second document or transaction set and is not counted twice in batch
  totals. The upload report displays batches → submitted files/documents and
  keeps monetary totals separate by currency; the overall totals count each
  current source transaction once.
- Canonical item cards group their linked transaction rows across documents.
  Each row keeps its source document and batch association, so a canonical item
  does not erase where a purchase or sale came from. Report document links open
  the corresponding document and its cards.
- `needs_review` is an individual transaction flag that can be changed from the
  Documents or Items screen. Editing, review, delete, and restore actions are
  available on the transaction card.
- Deleting a transaction sets `deleted_at`; it does not erase its audit history.
  Deleted rows are omitted from normal document/item views, reports, and
  duplicate detection. Enable “Show deleted rows” and restore the row to return
  it to normal processing/reporting.
- A transaction merge keeps the selected primary row and marks each member row
  `merged`, with `merged_into_id` pointing to the primary. Merged cards remain
  inspectable but are excluded from normal reports. Merge operations store an
  undo snapshot; use the transaction merge history on the Duplicates screen to
  undo a merge. Soft deletion is separate from merging.

## What is sent to extraction providers

- With `AI_EXTRACTION_ENABLED=false`, the backend uses its local CSV/Excel,
  PDF, and OCR extractors. The image/PDF source is not sent to OpenAI.
- With AI extraction enabled, the backend sends the uploaded image/PDF source
  to the configured OpenAI model for structured extraction. The request asks
  for document-level vendor/date/total/reference and line-level names,
  quantities, unit prices, line totals, currencies, and evidence/confidence.
  The result is normalized and saved by the backend before being returned to
  the frontend. The OpenAI key stays in backend configuration; it is never sent
  to the browser.
- Cloudinary is the default original-file storage provider for new uploads.
  The worker retrieves a temporary source copy for extraction and removes the
  temporary local copy after processing. Cloudinary originals remain available
  for reprocessing.

## Processing flow

1. Upload stores the file (UUID path, SHA-256 hash, MIME/structure validation).
2. Exact duplicate files are detected by SHA-256 and returned as `duplicate`.
3. A DB-backed job (`process_document` / `reprocess_document`) extracts rows
   using local OCR/PDF parsing or, when enabled, structured OpenAI vision.
4. Normalization parses money/dates/direction/item names; BS dates become canonical AD.
5. Transactions are persisted with fingerprints; items/aliases are linked.
6. `POST /api/v1/duplicates/scan` creates duplicate candidates and merge suggestions.
7. User reviews suggestions/candidates; merges are auditable and undoable.
8. Reports aggregate current, non-deleted, non-duplicate, non-merged rows by default.

## Development commands

```bash
make install     # pip install -e ".[dev]"
make migrate     # alembic upgrade head
make test        # pytest
make cov         # pytest with coverage
make lint        # ruff check
make typecheck   # mypy app
make fmt         # ruff format
```

## Frontend (Next.js)

A small Next.js (App Router + TypeScript + Tailwind) frontend is in `frontend/`.

```bash
cd frontend
npm install
npm run dev
# http://localhost:3000
```

It proxies `/api/*` and `/health` to the backend via Next rewrites. Set
`BACKEND_URL` in `frontend/.env.local` if the backend is not on `http://localhost:8000`.

## Notes / current status

- Phases 1-6 implemented: schema/migrations, uploads/storage, extraction/normalization,
  duplicate detection + merge review/undo APIs, item aliases, and SQL reports.
- Tests run against a dedicated PostgreSQL test database (`appanalytics_test`) and
  do not depend on Alembic for fixtures; `alembic check` verifies migration parity.
- OCR/PDF extraction quality depends on Tesseract/poppler availability; the Docker
  image installs the required system packages.
- A minimal Postman collection is included at `docs/postman_collection.json`.
- Frontend source is in `frontend/` (Next.js). `webwe/` is left untouched.
- There is no git repository in this workspace root (`frontend/` contains its own scaffold git repo).
