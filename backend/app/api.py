import hashlib
import json
import math
from datetime import date
from threading import Lock

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from .ai import AIConfigError, AIError
from .main import (DATA, OUTPUT, build_row, create_client, find_duplicates, hash_documents,
                   load_claims, read_documents, write_results)

MAX_PDF_BYTES = 10 * 1024 * 1024
STATE = OUTPUT / "ui_claims.json"
RESULTS = OUTPUT / "ui_results.csv"
TEST_RESULTS = OUTPUT / "ui_test_results.csv"
BUSY = "Another check is still running. Try again when it is finished."
CONFIG_ERROR = "The AI service refused the request. Check the API key and model."

app = FastAPI(title="Expense pipeline")
policy = json.loads((DATA / "policy.json").read_text(encoding="utf-8"))
client = create_client()
OUTPUT.mkdir(exist_ok=True)
lock = Lock()


def read_pdf(upload):
    pdf = upload.file.read(MAX_PDF_BYTES + 1)
    if len(pdf) > MAX_PDF_BYTES:
        raise HTTPException(413, f"{upload.filename} is larger than 10 MB.")
    if not pdf.startswith(b"%PDF-"):
        raise HTTPException(400, f"{upload.filename} is not a PDF.")
    return pdf


def with_document(rows, claims):
    return [{**row, "document": claim["document"]} for row, claim in zip(rows, claims)]


def csv_response(path):
    if not path.is_file():
        raise HTTPException(404, "There are no results yet.")
    return FileResponse(path, media_type="text/csv", filename="results.csv")


@app.get("/api/health")
def health():
    return {"status": "ok"}


def match_test_claims(documents):
    claims = load_claims()
    hashes = hash_documents(claims)
    selected, unknown = {}, []
    for upload in documents:
        digest = hashlib.sha256(read_pdf(upload)).hexdigest()
        matches = [claim for claim in claims if hashes.get(claim["id"]) == digest]
        if not matches:
            unknown.append(upload.filename)
            continue
        claim = next((c for c in matches if c["document"] == upload.filename), matches[0])
        selected[claim["id"]] = claim
    if unknown:
        raise HTTPException(400, f"Not in the test data: {', '.join(unknown)}. "
                                 "Use the New claim mode for other documents.")
    return list(selected.values()), hashes


@app.post("/api/test/check")
def check_test_documents(documents: list[UploadFile] = File()):
    claims, hashes = match_test_claims(documents)

    def stream():
        if not lock.acquire(blocking=False):
            yield json.dumps({"error": BUSY}) + "\n"
            return
        try:
            facts, errors = {}, {}
            for position in read_documents(claims, client, policy["rules"], facts, errors):
                yield json.dumps({"position": position, "total": len(claims),
                                  "document": claims[position - 1]["document"]}) + "\n"
            duplicates = find_duplicates(hashes, facts)
            rows = [build_row(claim, facts.get(claim["id"]), errors.get(claim["id"]),
                              duplicates.get(claim["id"], []), policy) for claim in claims]
            write_results(TEST_RESULTS, rows)
            yield json.dumps({"results": with_document(rows, claims)}) + "\n"
        except AIConfigError as exc:
            print(f"AI configuration error: {exc}")
            yield json.dumps({"error": CONFIG_ERROR}) + "\n"
        finally:
            lock.release()

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.get("/api/test/results.csv")
def download_test_results():
    return csv_response(TEST_RESULTS)


def load_entries():
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE.is_file() else []


def build_rows(entries):
    duplicates = find_duplicates(
        {entry["claim"]["id"]: entry["sha256"] for entry in entries},
        {entry["claim"]["id"]: entry["facts"] for entry in entries})
    return [build_row(entry["claim"], entry["facts"], None,
                      duplicates[entry["claim"]["id"]], policy) for entry in entries]


def save(entries):
    rows = build_rows(entries)
    STATE.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    write_results(RESULTS, rows)
    return with_document(rows, [entry["claim"] for entry in entries])


@app.get("/api/claims")
def list_claims():
    entries = load_entries()
    return with_document(build_rows(entries), [entry["claim"] for entry in entries])


@app.post("/api/claims")
def add_claim(
    document: UploadFile = File(),
    employee: str = Form(min_length=1, max_length=100),
    submitted_date: date = Form(),
    amount_eur: float = Form(),
    description: str = Form(min_length=1, max_length=500),
):
    pdf = read_pdf(document)
    if not math.isfinite(amount_eur):
        raise HTTPException(400, "The amount is not valid.")
    if not lock.acquire(blocking=False):
        raise HTTPException(409, BUSY)
    try:
        entries = load_entries()
        claim = {
            "id": str(len(entries) + 1), "employee": employee,
            "submitted_date": submitted_date.isoformat(), "amount_eur": f"{amount_eur:.2f}",
            "description": description, "document": document.filename or "document.pdf",
        }
        facts = client.extract(pdf, claim, policy["rules"])
        entries.append({"claim": claim, "sha256": hashlib.sha256(pdf).hexdigest(), "facts": facts})
        return save(entries)
    except AIConfigError as exc:
        print(f"AI configuration error: {exc}")
        raise HTTPException(502, CONFIG_ERROR)
    except AIError as exc:
        raise HTTPException(503, f"The AI service is not available right now ({exc}). Try again later.")
    finally:
        lock.release()


@app.delete("/api/claims")
def clear_claims():
    if not lock.acquire(blocking=False):
        raise HTTPException(409, BUSY)
    try:
        return save([])
    finally:
        lock.release()


@app.get("/api/results.csv")
def download_results():
    return csv_response(RESULTS)
