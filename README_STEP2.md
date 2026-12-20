# DocGuard — Step 2: S3 storage, job queue, extraction worker

Step 2 turns the synchronous upload into an **asynchronous pipeline** with Canadian data residency:

```
POST /documents ─▶ validate PDF ─▶ S3 (ca-central-1, encrypted) ─▶ DB row (status=queued) ─▶ SQS
                                                                                              │
GET /documents/{id}/text ◀── document_pages (RLS) ◀── extract text (pypdf) ◀── worker ◀──────┘
```

## How to install this on top of step 1

Unzip over your existing `docguard/` folder (files with the same path are replaced), then:

```bash
# 1) database: apply the step-2 migration ONCE (new columns + document_pages table with RLS)
PGPASSWORD=postgres_admin_pw psql -h localhost -U postgres -d docguard -v ON_ERROR_STOP=1 -f db/002_step2.sql
#    (or, if you don't mind losing local data:  docker compose down -v && docker compose up --build)

# 2) dependencies + tests (no AWS needed: S3/SQS are faked with moto)
pip install -r requirements-dev.txt
pytest -q            # 40 tests (13 from step 1 + 27 new)

# 3) run everything locally with a fake AWS (LocalStack): API + worker + db
cp .env.example .env     # then set JWT_SECRET
docker compose up --build
```

Try it:
```bash
TOKEN=$(curl -s -X POST localhost:8000/auth/signup -H 'content-type: application/json' \
  -d '{"organization":"Demo","email":"me@example.com","password":"a-very-strong-password"}' | jq -r .access_token)
curl -s -X POST localhost:8000/documents -H "Authorization: Bearer $TOKEN" -F file=@some.pdf      # status: queued
curl -s localhost:8000/documents -H "Authorization: Bearer $TOKEN"                                 # soon: extracted
curl -s localhost:8000/documents/<id>/text -H "Authorization: Bearer $TOKEN"
```

## What's new

| Piece | File | Notes |
|---|---|---|
| Storage abstraction | `app/storage.py` | Local disk (tests/dev) or S3. Encryption on every write (SSE-S3, or SSE-KMS if `S3_KMS_KEY_ID`). Keys must match `<tenant-uuid>/<doc-uuid>.pdf`. Short-lived presigned download URLs. |
| Queue | `app/jobs.py` | SQS. Messages carry **only IDs**, never document content. |
| Extraction | `app/extraction.py` | Pure function (bytes → pages). Limits on pages/characters; encrypted, corrupt and scanned PDFs give clear error codes. |
| Worker | `app/worker.py` | `python -m app.worker`. Idempotent, RLS-scoped, SHA-256 integrity check, retries with exponential backoff, graceful SIGTERM shutdown. |
| Migration | `db/002_step2.sql` | `document_pages` (RLS + composite foreign key so a page can never point to another tenant's document), tracking columns on `documents`. |
| API | `app/routers/documents.py` | Upload now stores in S3 and enqueues; new `GET /{id}/text`, `GET /{id}/download-url`, `POST /{id}/reprocess`. Reads are audited. |
| Config guard | `app/config.py` | In `ENV=production` the app **refuses to start** unless region is `ca-*` and storage/queue are S3/SQS. |
| Infra | `docker-compose.yml`, `infra/` | LocalStack, worker service, bucket + queue + dead-letter queue, AWS bootstrap script, least-privilege IAM policy. |

Document lifecycle: `uploaded → queued → processing → extracted` (or `failed` with a short `error` code such as `invalid_pdf`, `encrypted_pdf`, `no_text_layer`, `integrity_check_failed`).

## Design decisions worth explaining in an interview

- **Commit before enqueue.** The DB row is committed *before* the SQS message is sent, so the worker never looks for a row that doesn't exist yet. If SQS is down, the file and row are kept (`status=uploaded`) and `POST /reprocess` retries — nothing is lost.
- **At-least-once delivery → idempotent worker.** SQS can deliver a message twice. The worker "claims" a document with a conditional `UPDATE ... WHERE status IN (...)`; a duplicate finds nothing to claim and exits. Re-extraction deletes then re-inserts pages in one transaction.
- **Permanent vs transient failures.** A corrupt PDF will never succeed, so it fails immediately. A network error is retried with backoff (30 s, 60 s, ...) up to `WORKER_MAX_ATTEMPTS`; the SQS dead-letter queue is a second safety net.
- **No DB transaction is held during S3 download or PDF parsing.**
- **Tenant isolation holds in the worker too.** It uses the same `tenant_session`, so a forged message (tenant B's ID + tenant A's document) finds nothing. A test proves it.
- **Error codes never contain document content**, so logs and the `error` column are safe to share with support staff.

## Known limits (honest list, good to say out loud)

- **Scanned PDFs are not supported yet** (no OCR). They fail with `no_text_layer`. Textract (`ca-central-1`) would be the natural addition.
- **PDF parsing is not sandboxed.** Page/character limits and container memory limits (step 5) reduce the risk of a hostile PDF; stronger isolation would run extraction in a separate locked-down task.
- **No automatic sweeper** for a document stuck in `processing` after a crash. SQS redelivers the message after the visibility timeout, which covers it in practice.
- Terraform for the bucket/queues comes in step 5; until then use `infra/aws_bootstrap.sh`.

## Using real AWS (optional, before step 5)

```bash
AWS_PROFILE=<profile> ./infra/aws_bootstrap.sh docguard-docs-<unique-suffix>
# then in .env:  STORAGE_BACKEND=s3  QUEUE_BACKEND=sqs  S3_BUCKET=...  SQS_QUEUE_URL=...  (leave AWS_ENDPOINT_URL empty)
```
`infra/iam-policy.json` is the minimum permission set for the API and worker (replace `BUCKET_NAME` and `ACCOUNT_ID`).
