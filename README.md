# Expense pipeline

An AI pipeline that processes employee expense claims. For each claim it reads the attached PDF and returns
a category, the amount in EUR, a decision (`APPROVED`, `REJECTED` or `MANUAL_REVIEW`) and a short explanation.

It can be used in two ways:

- **Batch run** from the command line: processes all of `claims.csv` and writes `output/results.csv`.
- **Web UI** with two modes, for checking single documents.

## Quick start

You need Docker with Docker Compose. Python does not have to be installed.

**1. Set the API key.** Get a free key at <https://aistudio.google.com/api-keys>, copy `.env.example` to
`.env` and put the key in `GEMINI_API_KEY`. The `.env` file is ignored by git.

**2. Run the batch** for all 40 claims. It writes `output/results.csv` and exits. It takes about 4 minutes
because of the free tier rate limit.

```
docker compose run --rm --build pipeline
```

**3. Or start the web UI** and open <http://localhost:8080>.

```
docker compose up --build
```

To apply changed rules to what the AI already read, without any API calls:

```
docker compose run --rm --build pipeline python -m app.main --rules-only
```

## Web UI

| | Test data | New claim |
|---|---|---|
| Documents | One or more PDFs from `data/documents/` | Any single PDF |
| Claim details | Found in `claims.csv` automatically | Entered in the form: employee, submitted date, amount, description |
| Duplicates checked against | All claims in `claims.csv` | Other claims entered in this mode |
| Saved to | `output/ui_test_results.csv` (last check only) | `output/ui_results.csv` (all entered claims) |

The claim details are needed because the policy compares the document with what the employee claims: the
amounts must match, and the business purpose or client name is usually not printed on a receipt.

The results can be downloaded as CSV. The UI never changes `results.csv`.

## How it works with Docker

| Service | What it does |
|---|---|
| `frontend` | nginx: serves the page on port 8080 and forwards `/api` to the backend |
| `backend` | FastAPI: receives PDFs from the UI, calls the AI and applies the rules |
| `pipeline` | The batch run, from the same image as `backend`. Starts only when called by name |

- The backend image is built in two stages: dependencies are installed in the first, and only the result is
  copied to the final image.
- `data/` is mounted read-only and `output/` is mounted for writing, so results stay on the host.
- Docker Compose passes the API key from `.env` as an environment variable. It is never part of an image.
- The UI has no login, so port 8080 is reachable only from your own computer.
- Do not run the batch and use the UI at the same time: each one counts its API requests separately.

```
backend/              Python code and Dockerfile
  app/ai.py           Gemini client: prompt, rate limit, retries, validation
  app/rules.py        expense policy as code
  app/main.py         batch run
  app/api.py          API for the UI
frontend/             HTML page, nginx configuration and Dockerfile
data/                 claims.csv, documents, policy.json
output/               results.csv, extracted.json
docker-compose.yml
```

## AI model

Google Gemini, `gemini-flash-lite-latest`. It accepts PDFs directly, supports JSON output with a fixed schema,
and its free tier (about 15 requests per minute, 500 per day) is enough for one request per document. The model
can be changed with `GEMINI_MODEL` in `.env`.

## How the pipeline arrives at its results

**The AI reads, the code decides.**

1. **Extraction (AI).** The PDF and the claim go to the model, which returns facts as JSON: vendor, document
   number, total, line items with a category, alcohol and personal flags, nights, client name, and whether the
   business purpose is clear. The answer is validated before use.
2. **Duplicates (code).** Documents match by file hash, or by vendor, number and total.
3. **Decision (code).** Limits and comparisons are plain Python, so the same facts always give the same
   decision. The category is the one with the largest total. The limits are in `data/policy.json`.

`output/extracted.json` keeps what the AI read in the batch run, so every decision can be traced.

**Rate limits and errors.** Requests are spaced to 12 per minute, retries included. HTTP 429, 5xx, network
errors and invalid answers are tried up to 5 times with growing delays. In the batch run, a document that still
fails becomes `MANUAL_REVIEW` instead of stopping the run, and after 3 failed documents in a row the AI is no
longer called. An invalid key stops the run with a clear message.

**Where the policy leaves room for interpretation:**

- Duplicates and credit notes go to manual review before any other rule. Both copies of a duplicate are sent.
- A claim amount that differs from the document is `REJECTED`: the policy says it *must* match.
- Any alcohol or personal item rejects the whole claim, because the claim asks for the full amount.
- An unclear purpose ("misc", "Expenses") is `MANUAL_REVIEW`: the employee may still be able to explain it.
- A taxi between 22:00 and 06:00 is `MANUAL_REVIEW`, even if the claim says it was for business.
- The 200 EUR limit applies to equipment, software and services on one document combined.
- Meals on a hotel invoice are checked against the meal limit, separately from the room price.

## What I would improve with more time

**Pipeline**

- Automated tests for the rules and for API error handling.
- Saving progress after each document, so an interrupted run can continue.
- Cross-checking the total against the text of the PDF, independently of the AI.
- One shared rate limiter for the batch run and the UI, and a login for the UI.

**Running on Kubernetes**

- `Deployment` and `Service` for the frontend and the backend, with an `Ingress` in front of the frontend.
  The backend would stay at one replica until its files move to a database and the rate limiter is shared.
- `CronJob` for the batch run, because it finishes its work and exits, unlike a long-running service.
- `Secret` for the API key, passed to the pods as an environment variable instead of the `.env` file.
- `ConfigMap` for `policy.json`, so limits can be changed without building a new image.
- `PersistentVolumeClaim` for documents and results, with a `StorageClass` that creates the volumes
  automatically. The PDFs do not fit in a `ConfigMap`, which is limited to 1 MiB.
- Images in a container registry, built by CI, plus health checks and resource limits for each pod.

## Protecting against regressions (bonus)

A small change to the prompt, or a new model version, can fix one document and silently break another. I would
protect the pipeline like this:

1. **Golden set.** Keep these 40 documents with the correct category, amount and decision, confirmed by a
   person and not copied from the pipeline's own output. Add every mistake found later as a new case.
2. **Automatic comparison.** On every change to the prompt, model or rules, CI runs the pipeline on the golden
   set and lists each difference, for example `claim 13: expected REJECTED, got APPROVED`.
3. **Clear pass criteria.** Amounts, categories and decisions must match exactly. A wrong `APPROVED` is the most
   serious error, because money is paid without a check, so it always blocks the change. The wording of the
   explanation may differ and is not compared.
4. **AI and rules tested separately.** The rules get unit tests with fixed facts and no AI, including edges such
   as exactly 200.00 and 200.01 EUR. For the AI, the extracted facts are compared, which shows whether a
   difference comes from the reading or from the rules.
5. **Repeated runs.** The model can answer differently each time, so the set runs several times and unstable
   documents are reported.
6. **Pinned model version.** Production uses an exact version instead of `-latest`, which can change without
   notice. A new version is adopted only after it passes the golden set.
7. **Monitoring.** After release, watch the share of each decision and how often reviewers disagree. A sudden
   change is a sign of a problem the golden set did not cover.
