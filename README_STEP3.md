# DocGuard — Step 3: the LLM layer (structured output, retries, fallback, spending limits)

Step 3 adds an AI analysis job on top of the extracted text:

```
extraction finished ─▶ SQS "analyze" message ─▶ worker ─▶ budget reservation ─▶ model call (retries, fallback)
                                                                                      │
GET /documents/{id}/analysis ◀── document_analyses ◀── verify quotes ◀── validate schema ◀┘
```

## Install on top of step 2

Unzip over your `docguard/` folder, then:

```bash
PGPASSWORD=postgres_admin_pw psql -h localhost -U postgres -d docguard -v ON_ERROR_STOP=1 -f db/003_step3.sql
pip install -r requirements-dev.txt
pytest -q                      # 75 tests (40 from steps 1-2, 35 new); no API key or AWS needed
# real run: put ANTHROPIC_API_KEY in .env, then  docker compose up --build
```
Without an API key the analysis is simply off (documents stay `analysis_status: none`); steps 1-2 behave as before.

## What's new

| Piece | File | What it does |
|---|---|---|
| Output schema | `app/llm/schemas.py` | `DocumentAnalysis` (type, summary, parties, dates, fields, risk flags). The same schema instructs the model and validates its answer. |
| Providers | `app/llm/providers.py` | Anthropic Messages API (forced tool use = structured JSON) and Amazon Bedrock Converse. Same interface, so the chain can mix them. |
| Resilient client | `app/llm/client.py` | Retries with exponential backoff + jitter (honours `Retry-After`), circuit breaker, fallback to the next model, one "repair" attempt when the JSON is invalid. |
| Spending limit | `app/llm/budget.py` | Per-company monthly cap, enforced by the database with an atomic *reserve → settle* (see below). |
| Analysis job | `app/llm/analysis.py` | Builds the prompt, calls the client, **verifies every quoted clause really exists in the document**, stores the result. |
| API | `app/routers/analysis.py` | `POST /documents/{id}/analyze`, `GET /documents/{id}/analysis`, `GET/PUT /budget` (PUT = admin only). |
| Migration | `db/003_step3.sql` | `document_analyses`, `llm_usage` (append-only ledger), `tenant_budgets`, `tenant_spend`, all with row-level security. |

Model chain is configuration: `LLM_CHAIN=anthropic:<primary>,anthropic:<cheaper fallback>` or `bedrock:<model id>`.

## Design decisions worth explaining in an interview

- **Structured output by forcing a tool call**, then validating with Pydantic. The model's JSON is never trusted: wrong shape → one repair attempt with the validation errors fed back → next model → permanent `invalid_output` (no endless retry loop that burns money).
- **Temporary vs permanent errors.** 429/5xx/timeouts are retried and, if every model is down, the *queue* retries the whole job later with backoff. Auth errors and invalid output are not retried.
- **Circuit breaker.** After 5 consecutive failures a model is skipped for 60 s, so one outage doesn't add minutes of timeouts to every document.
- **The budget can't be raced.** Reading "total spent" then deciding is unsafe with concurrent workers. Instead one SQL `UPDATE ... WHERE spent + estimate <= limit` reserves the worst-case cost atomically; after the call the estimate is replaced by the real cost. A test fires 25 threads at a limit that fits exactly 10 calls and asserts exactly 10 succeed.
- **Every call is logged** (successes, errors, invalid outputs) in an append-only table with tokens, cost and latency. Failed calls cost 0; invalid outputs are charged because the tokens were billed.
- **Anti-hallucination check.** Each risk flag must include an exact quote. We search for it in the extracted text: found → `quote_verified: true` (and the page number is corrected if the model got it wrong); not found → `false` and the analysis is marked `needs_human_review`. This feeds the review screen in step 4.
- **Prompt-injection basics.** The document is wrapped in `<document>` tags and the system prompt says it is untrusted data. Step 4 adds adversarial tests; this is the first layer, not a guarantee.
- **Budget exhausted ≠ broken.** The document keeps its extracted text; `analysis_status` becomes `budget_exceeded`, and re-running after the admin raises the limit works.

## Things to check / known limits

- **Prices are configuration, not facts.** `model_prices` defaults are placeholders: verify them against the official price list, or set `MODEL_PRICES`. An unknown model is billed at a deliberately high rate so the cap stays protective. The reservation uses worst-case output tokens, so a very small cap can block a call that would have been cheap.
- **Model names** in `LLM_CHAIN` must exist for your account; check the provider docs.
- **Data residency.** The extraction pipeline stays in `ca-central-1`, but a call to the Anthropic API sends document text to Anthropic's infrastructure. If a customer needs the text to stay in Canada, use Bedrock in a Canadian region (confirm the model is available there) and keep `LLM_CHAIN` Bedrock-only. Be explicit about this in interviews.
- Documents longer than `LLM_MAX_INPUT_CHARS` are cut at a page boundary and flagged `truncated` (no map-reduce summarisation yet).
- Token counts for the *estimate* are approximated from characters; real usage from the provider is used to settle.
- Evaluation of answer quality (golden set, CI gate) and the review screen are step 4.
