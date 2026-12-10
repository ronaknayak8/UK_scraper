import argparse
import csv
import json
import os
from collections import Counter
from dotenv import find_dotenv, load_dotenv
from apify_client import ApifyClient

from core.scorer import normalize_apify_item, aggregate_by_handle, extract_contacts, score_account
from core.database import init_db, upsert_lead, export_client_deliverables
from fetchers.enrich_links import enrich_missing_links

load_dotenv(find_dotenv(usecwd=True))

RAW_JSON_PATH = "data/1_raw_apify.json"
RAW_CSV_PATH = "data/1_raw_apify.csv"
CLIENT_CSV_PATH = "data/2_client_uk_trades.csv"

RAW_CSV_COLUMNS = [
    "handle",
    "display_name",
    "bio_exact",
    "email_raw",
    "phone_raw",
    "bio_link",
    "location_created",
    "followers",
    "video_hashtags",
    "post_desc",
    "profile_url",
    "sample_video_url",
]


def get_dataset_id(run) -> str:
    dataset_id = getattr(run, "default_dataset_id", None)
    if not dataset_id and isinstance(run, dict):
        dataset_id = run.get("defaultDatasetId")
    if not dataset_id:
        raise RuntimeError(f"Missing dataset ID in Apify run response: {run}")
    return dataset_id


def save_raw_csv(normalized_posts: list[dict]) -> None:
    os.makedirs("data", exist_ok=True)
    with open(RAW_CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=RAW_CSV_COLUMNS)
        w.writeheader()
        for p in normalized_posts:
            contacts = extract_contacts(p)
            w.writerow({
                "handle": p["handle"],
                "display_name": p["display_name"],
                "bio_exact": p["bio_exact"],
                "email_raw": contacts["email"],
                "phone_raw": contacts["phone"],
                "bio_link": p["bio_link"],
                "location_created": p["location_created"],
                "followers": p["followers"],
                "video_hashtags": p["video_hashtags"],
                "post_desc": p["post_desc"],
                "profile_url": p["profile_url"],
                "sample_video_url": p["sample_video_url"],
            })


def main():
    parser = argparse.ArgumentParser(description="Option B UK Tradespeople Client Pipeline")
    parser.add_argument("--limit", type=int, default=None, help="Override videos per hashtag (default from seeds.json = 25)")
    parser.add_argument("--reprocess", action="store_true", help="Skip Apify API; re-score cached data/1_raw_apify.json ($0)")
    parser.add_argument("--skip-enrich", action="store_true", help="Skip $0 clickable link enrichment step")
    parser.add_argument("--enrich-only", action="store_true", help="Only resume $0 clickable link enrichment on existing leads.db")
    parser.add_argument("--max-enrich", type=int, default=0, help="Optional cap on profiles enriched in one run (0 = all)")
    args = parser.parse_args()

    with open("config/seeds.json", "r", encoding="utf-8") as f:
        cfg = json.load(f)["apify_option_b"]

    conn = init_db()

    if not args.enrich_only:
        # STEP 1: Fetch from Apify OR load cached raw JSON
        if args.reprocess:
            if not os.path.exists(RAW_JSON_PATH):
                print(f"[!] Cached file not found: {RAW_JSON_PATH}. Run without --reprocess first.")
                return
            with open(RAW_JSON_PATH, "r", encoding="utf-8") as f:
                raw_items = json.load(f)
            print(f"[Step 1] Loaded {len(raw_items)} cached raw posts from {RAW_JSON_PATH} ($0 spent)")
        else:
            token = os.getenv("APIFY_TOKEN")
            if not token:
                print("[!] Missing APIFY_TOKEN environment variable.")
                return

            limit = args.limit or cfg["results_per_hashtag"]
            hashtags = cfg["hashtags"]
            run_input = {
                "hashtags": hashtags,
                "resultsPerPage": limit,
                "proxyCountryCode": cfg["proxy_country_code"],
                "excludePinnedPosts": False,
                "scrapeRelatedVideos": False,
                "shouldDownloadVideos": False,
                "shouldDownloadCovers": False,
                "shouldDownloadSubtitles": False,
                "shouldDownloadAvatars": False,
            }

            print(
                f"[Step 1] Launching Option B Apify Run -> {len(hashtags)} tags x {limit} videos "
                f"(~{len(hashtags) * limit} raw posts, proxy={run_input['proxyCountryCode']})..."
            )
            client = ApifyClient(token)
            run = client.actor("clockworks/tiktok-scraper").call(run_input=run_input)
            dataset_id = get_dataset_id(run)
            raw_items = list(client.dataset(dataset_id).iterate_items())

            os.makedirs("data", exist_ok=True)
            with open(RAW_JSON_PATH, "w", encoding="utf-8") as f:
                json.dump(raw_items, f, indent=2, ensure_ascii=False)
            print(f"[✓] Cached {len(raw_items)} raw Apify items -> {RAW_JSON_PATH}")

        # Save raw CSV for full transparency
        normalized_posts = [normalize_apify_item(i) for i in raw_items if (i.get("authorMeta") or {}).get("name")]
        save_raw_csv(normalized_posts)
        print(f"[✓] Saved raw unfiltered sheet -> {RAW_CSV_PATH} ({len(normalized_posts)} posts)")

        # STEP 2: Aggregate repeat posts per user & run Dual-Score Brain
        unique_profiles = aggregate_by_handle(normalized_posts)
        tiers = Counter()
        roles = Counter()

        for prof in unique_profiles:
            scored = score_account(prof)
            upsert_lead(conn, scored)
            tiers[scored["confidence_tier"]] += 1
            if scored["confidence_tier"] != "REJECT":
                roles[scored["trade_role"]] += 1

        conn.commit()
        print(f"\n[Step 2 - Brain Complete] {len(normalized_posts)} posts -> {len(unique_profiles)} unique users")
        print(f"  Shortlist breakdown: {dict(tiers)}")
        print(f"  Trades shortlisted:  {dict(roles)}")

    # STEP 3: $0 Clickable Bio-Link Enrichment
    if not args.skip_enrich:
        checked, found = enrich_missing_links(conn, max_profiles=args.max_enrich)
        print(f"[✓] Enricher checked {checked} profiles -> found {found} clickable website/bio links ($0)")

    # STEP 4: Export Final Client CSV + Per-Trade Sheets
    total_exported, trade_counts = export_client_deliverables(conn, master_path=CLIENT_CSV_PATH)
    conn.close()

    print("\n================ CLIENT SHOWCASE READY ================")
    print(f"Raw Apify CSV:          {RAW_CSV_PATH}")
    print(f"Final Client CSV:       {CLIENT_CSV_PATH} ({total_exported} verified UK leads)")
    print(f"Per-trade splits:       data/exports/ -> {trade_counts}")
    print("=======================================================")


if __name__ == "__main__":
    main()