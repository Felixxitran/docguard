# DocGuard — AI platform for regulated documents (Phase 1)

Phase 1: **Secure, multi-client foundations** before adding AI.

- FastAPI API, JWT authentication, and roles (admin / reviewer / viewer)
- **Per-client isolation with PostgreSQL Row-Level Security** (even a SQL query that forgets its filter can only see its own client)
- PDF uploads validated by content (magic bytes), limited in size, and with sanitized filenames
- Append-only audit log
- Automated isolation tests + GitHub Actions CI

## Run with Docker
```bash
cp .env.example .env        # then change JWT_SECRET
docker compose up --build
# API : http://localhost:8000/docs
```

## Run the tests (without Docker for the API)
```bash
docker compose up -d db
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
pytest -q
```

## Quick test
```bash
curl -X POST localhost:8000/auth/signup -H 'content-type: application/json' \
  -d '{"organization":"Cabinet Demo","email":"me@example.com","password":"a-very-strong-password"}'
```

## Next steps
2. Encrypted S3 (ca-central-1) + SQS queue + extraction worker
3. LLM layer (fallbacks, retries, per-client budgets) + validated JSON schemas
4. CI evaluations and prompt-injection tests
5. Terraform + ECS, observability, and load testing (k6)
