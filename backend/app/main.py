import csv
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

from .ai import AIConfigError, AIError, GeminiClient
from .rules import MANUAL_REVIEW, decide, document_key, main_category

DATA = Path("data")
OUTPUT = Path("output")
COLUMNS = ["id", "category", "amount_eur", "decision", "reasoning"]
MAX_CONSECUTIVE_FAILURES = 3


def load_claims():
    with open(DATA / "claims.csv", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def read_documents(claims, client, rules, facts, errors):
    failures_in_a_row = 0
    for position, claim in enumerate(claims, 1):
        print(f"[{position}/{len(claims)}] claim {claim['id']}: {claim['document']}")
        yield position
        path = DATA / "documents" / claim["document"]
        if not path.is_file():
            errors[claim["id"]] = "the PDF file is missing"
            continue
        if failures_in_a_row >= MAX_CONSECUTIVE_FAILURES:
            errors[claim["id"]] = "the AI service is unavailable"
            continue
        try:
            facts[claim["id"]] = client.extract(path.read_bytes(), claim, rules)
            failures_in_a_row = 0
        except AIError as exc:
            print(f"    giving up: {exc}")
            errors[claim["id"]] = str(exc)
            failures_in_a_row += 1


def hash_documents(claims):
    paths = {claim["id"]: DATA / "documents" / claim["document"] for claim in claims}
    return {claim_id: hashlib.sha256(path.read_bytes()).hexdigest()
            for claim_id, path in paths.items() if path.is_file()}


def find_duplicates(hashes, facts):
    groups = defaultdict(set)
    for claim_id, digest in hashes.items():
        groups[digest].add(claim_id)
    for claim_id, claim_facts in facts.items():
        groups[document_key(claim_facts)].add(claim_id)
    duplicates = defaultdict(set)
    for ids in groups.values():
        for claim_id in ids:
            duplicates[claim_id] |= ids - {claim_id}
    return {claim_id: sorted(others, key=int) for claim_id, others in duplicates.items()}


def write_results(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def build_row(claim, facts, error, duplicate_ids, policy):
    if facts is None:
        return {
            "id": claim["id"], "category": "other",
            "amount_eur": f"{float(claim['amount_eur']):.2f}", "decision": MANUAL_REVIEW,
            "reasoning": f"The document could not be processed automatically ({error}). Check the whole "
                         "document by hand; the amount shown is the claimed one.",
        }
    decision, reasoning = decide(claim, facts, duplicate_ids, policy)
    return {
        "id": claim["id"], "category": main_category(facts),
        "amount_eur": f"{facts['total_amount']:.2f}", "decision": decision, "reasoning": reasoning,
    }


def load_extracted(claims):
    path = OUTPUT / "extracted.json"
    if not path.is_file():
        sys.exit("output/extracted.json does not exist yet. Run the full pipeline first.")
    facts = json.loads(path.read_text(encoding="utf-8"))
    errors = {c["id"]: "it was not read in the last full run" for c in claims if c["id"] not in facts}
    return facts, errors


def create_client():
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        sys.exit("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
    model = os.environ.get("GEMINI_MODEL") or "gemini-flash-lite-latest"
    print(f"Model: {model}")
    return GeminiClient(api_key, model, float(os.environ.get("REQUESTS_PER_MINUTE") or 12))


def main():
    policy = json.loads((DATA / "policy.json").read_text(encoding="utf-8"))
    claims = load_claims()
    print(f"Loaded {len(claims)} claims")

    if "--rules-only" in sys.argv[1:]:
        facts, errors = load_extracted(claims)
    else:
        facts, errors = {}, {}
        try:
            for _ in read_documents(claims, create_client(), policy["rules"], facts, errors):
                pass
        except AIConfigError as exc:
            sys.exit(f"The AI service refused the request, check the key and model name. {exc}")

    duplicates = find_duplicates(hash_documents(claims), facts)
    rows = [build_row(claim, facts.get(claim["id"]), errors.get(claim["id"]),
                      duplicates.get(claim["id"], []), policy) for claim in claims]

    OUTPUT.mkdir(exist_ok=True)
    (OUTPUT / "extracted.json").write_text(
        json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    write_results(OUTPUT / "results.csv", rows)

    counts = Counter(row["decision"] for row in rows)
    print("Done: " + ", ".join(f"{name} {count}" for name, count in sorted(counts.items())))
    print("Saved output/results.csv")


if __name__ == "__main__":
    main()
