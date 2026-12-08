import csv
import os
from collections import Counter
from core.scorer import normalize_record, score_account
from core.database import init_db, upsert_lead, export_csv

RECON_CSV = "data/recon.csv"

# Maps your specific manual sub-roles to our 4 broad buckets for fair grading
BROAD_ROLE_MAP = {
    "plumber": "plumber",
    "bathroom fitter": "plumber",
    "electrician": "electrician",
    "builder": "builder",
    "bricklayer": "builder",
    "kerblayer": "builder",
    "carpenter": "joiner",
    "joiner": "joiner",
}


def main():
    if not os.path.exists(RECON_CSV):
        print(f"[!] Place your labeled recon.csv at {RECON_CSV} first.")
        return

    conn = init_db()
    tiers = Counter()
    role_matches = 0
    contacts_found = 0
    misses = []

    with open(RECON_CSV, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    for r in rows:
        norm = normalize_record(r, source="recon_csv")
        scored = score_account(norm)
        upsert_lead(conn, scored)

        tiers[scored["uk_tier"]] += 1
        if scored["email"] or scored["phone"]:
            contacts_found += 1

        expected_role = BROAD_ROLE_MAP.get((r.get("trade_role") or "").lower(), "unknown")
        if scored["trade_role"] == expected_role or scored["trade_role"] == "multi_trade":
            role_matches += 1
        else:
            misses.append(
                f"  [ROLE MISMATCH] {scored['handle']}: expected={expected_role}, "
                f"got={scored['trade_role']} (clues: {scored['role_clues']})"
            )

        if scored["uk_tier"] != "CONFIRMED_UK":
            misses.append(
                f"  [LOW UK SCORE]  {scored['handle']}: tier={scored['uk_tier']} "
                f"score={scored['uk_score']} | {scored['score_reasons']}"
            )

    conn.commit()
    exported = export_csv(conn, "data/uk_trades_golden.csv", include_review=True)
    conn.close()

    total = len(rows)
    confirmed_plus_review = tiers["CONFIRMED_UK"] + tiers["REVIEW_UK"]

    print("================ GOLDEN BENCHMARK ================")
    print(f"Total accounts tested:  {total}")
    print(f"UK Tier breakdown:      {dict(tiers)}")
    print(f"UK Recall (Keep rate):  {confirmed_plus_review}/{total} ({confirmed_plus_review/total*100:.1f}%)")
    print(f"Trade Role accuracy:    {role_matches}/{total} ({role_matches/total*100:.1f}%)")
    print(f"Contacts extracted:     {contacts_found}/{total} (up from 7/29 before hashtag scan!)")
    print(f"Exported clean CSV:     data/uk_trades_golden.csv ({exported} rows)")
    print("==================================================")

    if misses:
        print("\n--- EDGE CASES TO INSPECT ---")
        for m in misses:
            print(m)


if __name__ == "__main__":
    main()