from collections import defaultdict

APPROVED, REJECTED, MANUAL_REVIEW = "APPROVED", "REJECTED", "MANUAL_REVIEW"
CENT = 0.005


def category_totals(facts):
    totals = defaultdict(float)
    for item in facts["line_items"]:
        totals[item["category"]] += item["amount"]
    return totals


def main_category(facts):
    totals = category_totals(facts)
    return max(totals, key=lambda category: abs(totals[category]))


def document_key(facts):
    return (
        facts["vendor"].strip().lower(),
        facts["document_number"].lower().replace("no.", "").strip(),
        round(facts["total_amount"], 2),
    )


def is_night(time_text, hours):
    try:
        hour = int(time_text.split(":")[0])
    except (AttributeError, ValueError):
        return False
    return hour >= hours["from"] or hour < hours["to"]


def decide(claim, facts, duplicate_ids, policy):
    limits = policy["limits"]
    totals = category_totals(facts)
    total = facts["total_amount"]
    claimed = float(claim["amount_eur"])
    items = facts["line_items"]

    if duplicate_ids:
        others = ", ".join(duplicate_ids)
        return MANUAL_REVIEW, (
            f"The same document ({facts['vendor']}, {facts['document_number']}) is also attached to "
            f"claim {others}. Check which claim is valid and make sure it is paid only once.")
    if facts["is_credit_note"] or total < 0:
        return MANUAL_REVIEW, (
            f"This is a credit note for {total:.2f} EUR. Check that the original expense was "
            "reimbursed and that the refund is deducted from it.")
    if facts["currency"].upper() != "EUR":
        return MANUAL_REVIEW, (
            f"The document is in {facts['currency']}, not EUR. Check the exchange rate and the EUR amount.")
    if abs(sum(item["amount"] for item in items) - total) > CENT:
        return MANUAL_REVIEW, (
            f"The line items do not add up to the document total of {total:.2f} EUR. "
            "Check the amounts on the document.")

    violations = []
    if abs(claimed - total) > CENT:
        violations.append(f"the claimed amount of {claimed:.2f} EUR does not match "
                          f"the document total of {total:.2f} EUR")

    for flag, label in (("is_alcohol", "alcohol"), ("is_personal", "personal items")):
        flagged = [item for item in items if item[flag]]
        if flagged:
            names = ", ".join(item["description"] for item in flagged)
            violations.append(f"the document contains {label} ({names}), which is not reimbursed")

    if totals["meal"] > 0:
        named_client = facts["is_client_meal"] and facts["client_name"]
        limit = limits["client_meal_max_eur"] if named_client else limits["meal_max_eur"]
        kind = "a client meal" if named_client else "a meal"
        if totals["meal"] > limit + CENT:
            violations.append(f"the meal cost {totals['meal']:.2f} EUR, over the "
                              f"{limit:.2f} EUR limit for {kind}")

    if totals["accommodation"] > 0 and facts["nights"] > 0:
        per_night = totals["accommodation"] / facts["nights"]
        limit = limits["accommodation_max_eur_per_night"]
        if per_night > limit + CENT:
            violations.append(f"the accommodation cost {per_night:.2f} EUR per night, over the "
                              f"{limit:.2f} EUR limit")

    if violations:
        return REJECTED, f"Rejected because {'; and '.join(violations)}."

    checks = []
    if totals["accommodation"] > 0 and facts["nights"] <= 0:
        checks.append("The number of nights is not stated; check the price per night.")

    work_total = totals["equipment"] + totals["software"] + totals["services"]
    limit = limits["equipment_software_services_max_eur"]
    if work_total > limit + CENT:
        checks.append(f"Equipment, software and services cost {work_total:.2f} EUR, over the "
                      f"{limit:.2f} EUR limit; check that the purchase was needed and authorised.")

    if facts["transport_type"] == "taxi" and is_night(facts["document_time"], policy["taxi_night_hours"]):
        checks.append(f"The taxi ride was at {facts['document_time']}, an unusual time for business; "
                      "check with the employee what the ride was for.")

    only_public_transport = facts["transport_type"] == "public" and set(totals) == {"transport"}
    if not facts["purpose_is_clear"] and not only_public_transport:
        checks.append(f"The business purpose is not clear from the description \"{claim['description']}\" "
                      "and the document; ask the employee what was bought and why.")
    elif not facts["claim_matches_document"]:
        checks.append(f"The description \"{claim['description']}\" does not match what was bought; "
                      "check that the right document is attached.")

    if checks:
        return MANUAL_REVIEW, " ".join(checks)

    return APPROVED, f"{facts['summary'].strip()} The amount matches the claim and is within policy."
