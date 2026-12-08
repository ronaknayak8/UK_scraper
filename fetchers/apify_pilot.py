import argparse
import json
import os
from collections import Counter
from dotenv import load_dotenv
from apify_client import ApifyClient
from core.scorer import normalize_record, score_account
from core.database import init_db, upsert_lead, export_csv

load_dotenv()

with open("config/seeds.json", "r", encoding="utf-8") as f:
    PILOT_CFG = json.load(f)["apify_pilot"]


def get_dataset_id(run) -> str:
    """Works cleanly on both apify-client v3.x (Run object) and v1/v2 (dict)."""
    if run is None:
        raise RuntimeError("Apify Actor run returned None.")
    dataset_id = getattr(run, "default_dataset_id", None)
    if not dataset_id and isinstance(run, dict):
        dataset_id = run.get("defaultDatasetId")
    if not dataset_id:
        raise RuntimeError(f"Could not find dataset ID in run response: {run}")
    return dataset_id


def main():
    parser = argparse.ArgumentParser(description="Run Apify UK Tradespeople Pilot")
    parser.add_argument(
        "--limit",
        type=int,
        default=PILOT_CFG.get("results_per_hashtag", 10),
        help="Videos per hashtag/query (use 5 for a ~$0.07 smoke test)",
    )
    parser.add_argument(
        "--reprocess",
        action="store_true",
        help="Skip Apify API and re-run scoring on cached data/raw_apify_pilot.json ($0)",
    )
    args = parser.parse_args()

    os.makedirs("data", exist_ok=True)
    raw_path = "data/raw_apify_pilot.json"

    if args.reprocess:
        if not os.path.exists(raw_path):
            print(f"[!] No cached file found at {raw_path}. Run without --reprocess first.")
            return
        with open(raw_path, "r", encoding="utf-8") as f:
            raw_items = json.load(f)
        print(f"[✓] Loaded {len(raw_items)} cached records from {raw_path} ($0 spent)")
    else:
        token = os.getenv("APIFY_TOKEN")
        if not token:
            print("[!] Missing APIFY_TOKEN in .env or Codespaces Secrets.")
            return

        client = ApifyClient(token)
        run_input = {
            "hashtags": PILOT_CFG.get("uk_strict_hashtags", []),
            "resultsPerPage": args.limit,
            "proxyCountryCode": PILOT_CFG.get("proxy_country_code", "GB"),
            "excludePinnedPosts": False,
            "scrapeRelatedVideos": False,
            "shouldDownloadVideos": False,
            "shouldDownloadCovers": False,
            "shouldDownloadSubtitles": False,
            "shouldDownloadAvatars": False,
        }
        if PILOT_CFG.get("search_queries"):
            run_input["searchQueries"] = PILOT_CFG["search_queries"]

        print(
            f"Launching Apify cloud Actor (clockworks/tiktok-scraper)...\n"
            f"  Hashtags: {run_input['hashtags']} | Limit/tag: {args.limit} | Proxy: {run_input['proxyCountryCode']}"
        )
        run = client.actor("clockworks/tiktok-scraper").call(run_input=run_input)
        dataset_id = get_dataset_id(run)
        raw_items = list(client.dataset(dataset_id).iterate_items())

        # Cache raw JSON immediately so tuning filters later costs $0
        with open(raw_path, "w", encoding="utf-8") as f:
            json.dump(raw_items, f, indent=2, ensure_ascii=False)
        print(f"[✓] Saved {len(raw_items)} raw records -> {raw_path}")

    # Feed raw Apify records through our Brain + SQLite deduplicator
    conn = init_db()
    tiers = Counter()
    roles = Counter()
    skipped_no_handle = 0

    for item in raw_items:
        norm = normalize_record(item, source="apify")
        if not norm["handle"]:
            skipped_no_handle += 1
            continue
        scored = score_account(norm)
        upsert_lead(conn, scored)
        tiers[scored["uk_tier"]] += 1
        if scored["uk_tier"] != "REJECT":
            roles[scored["trade_role"]] += 1

    conn.commit()
    exported = export_csv(conn, "data/uk_trades_pilot.csv", include_review=True)
    conn.close()

    print("\n================ PILOT COMPLETE ================")
    print(f"Raw records processed:  {len(raw_items)} (skipped blank: {skipped_no_handle})")
    print(f"UK Tier breakdown:      {dict(tiers)}")
    print(f"Verified trade roles:   {dict(roles)}")
    print(f"Client CSV exported:    data/uk_trades_pilot.csv ({exported} unique leads)")
    print("================================================")


if __name__ == "__main__":
    main()