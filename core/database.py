import csv
import os
import sqlite3

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "leads.db")

CLIENT_COLUMNS = [
    ("profile_url", "Profile Link"),
    ("handle", "Handle"),
    ("display_name", "Business / Name"),
    ("trade_role", "Trade Category"),
    ("confidence_tier", "Shortlist Confidence"),
    ("why_shortlisted", "Why Shortlisted"),
    ("bio_link", "Website / Bio Link"),
    ("email", "Email"),
    ("phone", "Phone"),
    ("location_clue", "UK Location"),
    ("followers", "Followers"),
    ("last_post_date", "Last Active"),
    ("bio_exact", "Bio"),
    ("sample_video_url", "Sample Post Link"),
]


def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leads (
            handle TEXT PRIMARY KEY,
            account_id TEXT,
            display_name TEXT,
            trade_role TEXT,
            confidence_tier TEXT,
            uk_score INTEGER,
            trade_match_score INTEGER,
            matched_fields TEXT,
            why_shortlisted TEXT,
            location_created TEXT,
            location_clue TEXT,
            email TEXT,
            phone TEXT,
            bio_link TEXT,
            followers INTEGER,
            video_count INTEGER,
            last_post_date TEXT,
            bio_exact TEXT,
            video_hashtags TEXT,
            post_desc TEXT,
            sample_video_url TEXT,
            profile_url TEXT,
            source TEXT,
            link_enriched INTEGER DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_tier ON leads(confidence_tier)")
    conn.commit()
    return conn


def upsert_lead(conn: sqlite3.Connection, lead: dict) -> None:
    clean = {**lead, "handle": (lead.get("handle") or "").strip().lower()}
    if not clean["handle"]:
        return

    conn.execute("""
        INSERT INTO leads (
            handle, account_id, display_name, trade_role, confidence_tier,
            uk_score, trade_match_score, matched_fields, why_shortlisted,
            location_created, location_clue, email, phone, bio_link,
            followers, video_count, last_post_date, bio_exact,
            video_hashtags, post_desc, sample_video_url, profile_url,
            source, link_enriched
        ) VALUES (
            :handle, :account_id, :display_name, :trade_role, :confidence_tier,
            :uk_score, :trade_match_score, :matched_fields, :why_shortlisted,
            :location_created, :location_clue, :email, :phone, :bio_link,
            :followers, :video_count, :last_post_date, :bio_exact,
            :video_hashtags, :post_desc, :sample_video_url, :profile_url,
            :source, :link_enriched
        )
        ON CONFLICT(handle) DO UPDATE SET
            account_id = CASE
                WHEN excluded.account_id GLOB '[0-9]*' THEN excluded.account_id
                ELSE COALESCE(NULLIF(leads.account_id, ''), excluded.account_id)
            END,
            display_name = COALESCE(NULLIF(excluded.display_name, ''), leads.display_name),
            trade_role = excluded.trade_role,
            confidence_tier = excluded.confidence_tier,
            uk_score = excluded.uk_score,
            trade_match_score = excluded.trade_match_score,
            matched_fields = excluded.matched_fields,
            why_shortlisted = excluded.why_shortlisted,
            location_created = COALESCE(NULLIF(excluded.location_created, ''), leads.location_created),
            location_clue = COALESCE(NULLIF(excluded.location_clue, ''), leads.location_clue),
            email = COALESCE(NULLIF(excluded.email, ''), leads.email),
            phone = COALESCE(NULLIF(excluded.phone, ''), leads.phone),
            bio_link = COALESCE(NULLIF(excluded.bio_link, ''), leads.bio_link),
            followers = MAX(leads.followers, excluded.followers),
            video_count = MAX(leads.video_count, excluded.video_count),
            last_post_date = MAX(COALESCE(leads.last_post_date, ''), COALESCE(excluded.last_post_date, '')),
            bio_exact = CASE
                WHEN length(excluded.bio_exact) > length(COALESCE(leads.bio_exact, ''))
                THEN excluded.bio_exact ELSE leads.bio_exact
            END,
            video_hashtags = CASE
                WHEN length(COALESCE(excluded.video_hashtags, '')) > length(COALESCE(leads.video_hashtags, ''))
                THEN excluded.video_hashtags ELSE leads.video_hashtags
            END,
            post_desc = CASE
                WHEN length(COALESCE(excluded.post_desc, '')) > length(COALESCE(leads.post_desc, ''))
                THEN excluded.post_desc ELSE leads.post_desc
            END,
            sample_video_url = COALESCE(NULLIF(excluded.sample_video_url, ''), leads.sample_video_url),
            link_enriched = MAX(leads.link_enriched, excluded.link_enriched),
            updated_at = CURRENT_TIMESTAMP
    """, clean)


def _format_client_row(row: sqlite3.Row) -> list:
    formatted = []
    for db_col, _ in CLIENT_COLUMNS:
        val = row[db_col]
        if db_col == "trade_role" and val:
            val = val.replace("_", " ").title()
        elif db_col == "confidence_tier":
            val = "High" if val == "HIGH_CONFIDENCE" else "Medium"
        formatted.append("" if val is None else val)
    return formatted


def export_client_deliverables(
    conn: sqlite3.Connection,
    master_path: str = "data/2_client_uk_trades.csv",
    split_dir: str = "data/exports",
) -> tuple[int, dict]:
    """Exports the clean master client CSV + separate per-trade CSV files."""
    db_cols = ", ".join(col for col, _ in CLIENT_COLUMNS)
    headers = [label for _, label in CLIENT_COLUMNS]

    cur = conn.execute(
        f"SELECT {db_cols} FROM leads "
        f"WHERE confidence_tier IN ('HIGH_CONFIDENCE', 'MEDIUM_CONFIDENCE') "
        f"ORDER BY "
        f"  CASE confidence_tier WHEN 'HIGH_CONFIDENCE' THEN 1 ELSE 2 END, "
        f"  CASE WHEN email != '' OR phone != '' OR bio_link != '' THEN 1 ELSE 2 END, "
        f"  uk_score DESC, followers DESC"
    )
    rows = cur.fetchall()

    os.makedirs(os.path.dirname(master_path), exist_ok=True)
    with open(master_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for r in rows:
            w.writerow(_format_client_row(r))

    # Split into clean per-trade CSVs
    os.makedirs(split_dir, exist_ok=True)
    by_trade = {}
    for r in rows:
        role = (r["trade_role"] or "other").lower()
        by_trade.setdefault(role, []).append(r)

    trade_counts = {}
    for role, trade_rows in by_trade.items():
        trade_path = os.path.join(split_dir, f"{role}.csv")
        with open(trade_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(headers)
            for r in trade_rows:
                w.writerow(_format_client_row(r))
        trade_counts[role] = len(trade_rows)

    return len(rows), trade_counts