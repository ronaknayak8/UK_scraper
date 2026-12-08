import csv
import os
import sqlite3

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "leads.db")

EXPORT_COLUMNS = [
    "account_id",
    "handle",
    "display_name",
    "trade_role",
    "uk_tier",
    "uk_score",
    "location_created",
    "location_clue",
    "email",
    "phone",
    "bio_link",
    "followers",
    "video_count",
    "last_post_date",
    "bio_exact",
    "profile_url",
    "score_reasons",
    "source",
]


def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leads (
            handle TEXT PRIMARY KEY,
            account_id TEXT,
            display_name TEXT,
            trade_role TEXT,
            uk_tier TEXT,
            uk_score INTEGER,
            location_created TEXT,
            location_clue TEXT,
            email TEXT,
            phone TEXT,
            bio_link TEXT,
            followers INTEGER,
            video_count INTEGER,
            last_post_date TEXT,
            bio_exact TEXT,
            profile_url TEXT,
            score_reasons TEXT,
            source TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_account_id ON leads(account_id)")
    conn.commit()
    return conn


def upsert_lead(conn: sqlite3.Connection, lead: dict) -> None:
    """Upserts on lowercase handle and upgrades account_id whenever a real numeric ID arrives."""
    clean_lead = {**lead, "handle": (lead.get("handle") or "").strip().lower()}
    if not clean_lead["handle"]:
        return

    conn.execute("""
        INSERT INTO leads (
            handle, account_id, display_name, trade_role, uk_tier, uk_score,
            location_created, location_clue, email, phone, bio_link,
            followers, video_count, last_post_date, bio_exact, profile_url,
            score_reasons, source
        ) VALUES (
            :handle, :account_id, :display_name, :trade_role, :uk_tier, :uk_score,
            :location_created, :location_clue, :email, :phone, :bio_link,
            :followers, :video_count, :last_post_date, :bio_exact, :profile_url,
            :score_reasons, :source
        )
        ON CONFLICT(handle) DO UPDATE SET
            account_id = CASE
                WHEN excluded.account_id GLOB '[0-9]*' THEN excluded.account_id
                ELSE COALESCE(NULLIF(leads.account_id, ''), excluded.account_id)
            END,
            display_name = COALESCE(NULLIF(excluded.display_name, ''), leads.display_name),
            trade_role = CASE WHEN excluded.trade_role != 'unknown' THEN excluded.trade_role ELSE leads.trade_role END,
            uk_tier = CASE WHEN excluded.uk_score > leads.uk_score THEN excluded.uk_tier ELSE leads.uk_tier END,
            uk_score = MAX(leads.uk_score, excluded.uk_score),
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
            score_reasons = CASE WHEN excluded.uk_score > leads.uk_score THEN excluded.score_reasons ELSE leads.score_reasons END,
            updated_at = CURRENT_TIMESTAMP
    """, clean_lead)


def export_csv(conn: sqlite3.Connection, out_path: str, include_review: bool = True) -> int:
    tiers = ("CONFIRMED_UK", "REVIEW_UK") if include_review else ("CONFIRMED_UK",)
    placeholders = ",".join("?" for _ in tiers)
    cur = conn.execute(
        f"SELECT {', '.join(EXPORT_COLUMNS)} FROM leads "
        f"WHERE uk_tier IN ({placeholders}) "
        f"ORDER BY uk_score DESC, followers DESC",
        tiers,
    )
    rows = cur.fetchall()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(EXPORT_COLUMNS)
        writer.writerows(rows)
    return len(rows)