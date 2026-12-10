import json
import os
import re

SEEDS_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "seeds.json")

with open(SEEDS_PATH, "r", encoding="utf-8") as f:
    SEEDS = json.load(f)

UK_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+44\s?|0)(?:7\d{3}|1\d{3}|2\d{3})[\s.-]?\d{3}[\s.-]?\d{3,4}(?!\d)"
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
UK_DOMAIN_RE = re.compile(r"(?:https?://)?(?:www\.)?[a-z0-9-]+\.(?:co\.uk|org\.uk|uk)\b", re.I)
WEBSITE_RE = re.compile(
    r"(?:https?://[^\s|,;]+|"
    r"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:co\.uk|org\.uk|uk|com|net|org|io|me|ee|gle)(?:/[^\s|,;]*)?)",
    re.I,
)
NON_UK_COUNTRIES = {"US", "AU", "CA", "NZ", "ZA", "IE", "IN", "PH", "BR", "MX"}


def extract_bio_website(text: str) -> str:
    """Extracts a clickable website from bio text while ignoring email domains."""
    cleaned = EMAIL_RE.sub(" ", text or "")
    for match in WEBSITE_RE.findall(cleaned):
        url = match.rstrip(".,);:]!?")
        if "tiktok.com" in url.lower():
            continue
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        return url
    return ""


def normalize_apify_item(raw: dict) -> dict:
    """Normalizes one raw Apify TikTok post into a clean flat dictionary."""
    author = raw.get("authorMeta") or {}
    handle = (author.get("name") or "").lstrip("@").strip()
    post_desc = (raw.get("text") or "").replace("\n", " ").strip()

    tags = []
    for t in raw.get("hashtags") or []:
        if isinstance(t, dict) and t.get("name"):
            tags.append(f"#{t['name'].lstrip('#').lower()}")
        elif isinstance(t, str) and t.strip():
            tags.append(f"#{t.lstrip('#').lower()}")
    for m in re.findall(r"#(\w+)", post_desc):
        tags.append(f"#{m.lower()}")
    tags_str = " ".join(dict.fromkeys(tags))

    bio_link = author.get("bioLink")
    if isinstance(bio_link, dict):
        bio_link = bio_link.get("link") or ""
    bio_exact = (author.get("signature") or "").replace("\n", " | ").strip()
    bio_link = (bio_link or "").strip() or extract_bio_website(bio_exact)

    return {
        "account_id": str(author.get("id") or handle),
        "handle": f"@{handle.lower()}" if handle else "",
        "display_name": (author.get("nickName") or "").strip(),
        "bio_exact": bio_exact,
        "bio_link": bio_link,
        "followers": int(author.get("fans") or 0),
        "video_count": int(author.get("video") or 0),
        "location_created": (raw.get("locationCreated") or "").upper().strip(),
        "last_post_date": (raw.get("createTimeISO") or "")[:10],
        "video_hashtags": tags_str,
        "post_desc": post_desc,
        "sample_video_url": (raw.get("webVideoUrl") or "").strip(),
        "profile_url": f"https://www.tiktok.com/@{handle.lower()}" if handle else "",
        "source": "apify",
        "link_enriched": 1 if bio_link else 0,
    }


def aggregate_by_handle(records: list[dict]) -> list[dict]:
    """Merges multiple scraped posts from the same user into 1 rich profile record before scoring."""
    merged = {}
    for rec in records:
        h = rec.get("handle", "").lower()
        if not h:
            continue
        if h not in merged:
            merged[h] = dict(rec)
            continue

        cur = merged[h]
        # Keep real numeric ID, fullest bio, highest stats, latest post date, and GB country if seen
        if rec["account_id"].isdigit() and not cur["account_id"].isdigit():
            cur["account_id"] = rec["account_id"]
        if len(rec["bio_exact"]) > len(cur["bio_exact"]):
            cur["bio_exact"] = rec["bio_exact"]
        if rec["bio_link"] and not cur["bio_link"]:
            cur["bio_link"] = rec["bio_link"]
            cur["link_enriched"] = 1
        if rec["location_created"] == "GB" or not cur["location_created"]:
            cur["location_created"] = rec["location_created"] or cur["location_created"]
        cur["followers"] = max(cur["followers"], rec["followers"])
        cur["video_count"] = max(cur["video_count"], rec["video_count"])
        if rec["last_post_date"] > cur["last_post_date"]:
            cur["last_post_date"] = rec["last_post_date"]
            if rec["sample_video_url"]:
                cur["sample_video_url"] = rec["sample_video_url"]

        # Combine hashtags & captions across all matched posts
        combined_tags = cur["video_hashtags"].split() + rec["video_hashtags"].split()
        cur["video_hashtags"] = " ".join(dict.fromkeys(combined_tags))
        if rec["post_desc"] and rec["post_desc"] not in cur["post_desc"]:
            cur["post_desc"] = (cur["post_desc"] + " || " + rec["post_desc"]).strip(" |")

    return list(merged.values())


def extract_contacts(rec: dict) -> dict:
    """Scans bio, link, caption, and hashtags (catches #07... UK mobile tags)."""
    searchable = " ".join([
        rec.get("bio_exact", ""),
        rec.get("bio_link", ""),
        rec.get("post_desc", ""),
        rec.get("video_hashtags", "").replace("#", " "),
    ])
    emails = list(dict.fromkeys(EMAIL_RE.findall(searchable)))
    phones = list(dict.fromkeys(p.strip() for p in UK_PHONE_RE.findall(searchable)))
    uk_domains = list(dict.fromkeys(UK_DOMAIN_RE.findall(searchable)))
    return {
        "email": " | ".join(emails),
        "phone": " | ".join(phones),
        "has_uk_domain": bool(uk_domains),
    }


def _contains_term(text: str, term: str) -> bool:
    if not term.isascii() or " " in term or len(term) > 4:
        return term in text
    return bool(re.search(rf"\b{re.escape(term)}\b", text))


def cross_check_trade(rec: dict) -> tuple[str, int, list[str], list[str]]:
    """
    Cross-checks trade keywords across 3 independent fields:
      1. username + display_name (+2)
      2. bio + bio_link          (+2)
      3. post hashtags + caption (+1)
    Returns (trade_role, trade_match_score, matched_fields, matched_keywords).
    """
    identity_text = f"{rec.get('handle', '')} {rec.get('display_name', '')}".lower()
    bio_text = f"{rec.get('bio_exact', '')} {rec.get('bio_link', '')}".lower()
    post_text = f"{rec.get('video_hashtags', '').replace('#', ' ')} {rec.get('post_desc', '')}".lower()

    results = {}
    for role, keywords in SEEDS["trade_roles"].items():
        id_hits = [kw for kw in keywords if _contains_term(identity_text, kw)]
        bio_hits = [kw for kw in keywords if _contains_term(bio_text, kw)]
        post_hits = [kw for kw in keywords if _contains_term(post_text, kw)]

        fields = []
        field_score = 0
        if id_hits:
            fields.append("username")
            field_score += 2
        if bio_hits:
            fields.append("bio")
            field_score += 2
        if post_hits:
            fields.append("tags")
            field_score += 1

        all_kw = list(dict.fromkeys(id_hits + bio_hits + post_hits))
        if field_score > 0:
            results[role] = (field_score, len(all_kw), fields, all_kw)

    if not results:
        return "unknown", 0, [], []

    ranked = sorted(results.items(), key=lambda x: (x[1][0], x[1][1]), reverse=True)
    top_role, (top_score, _, top_fields, top_kw) = ranked[0]

    # Mark multi_trade if a second distinct trade is also strongly verified (score >= 3)
    if len(ranked) >= 2 and ranked[1][1][0] >= 3 and ranked[1][1][0] == top_score:
        combined_fields = list(dict.fromkeys(top_fields + ranked[1][1][2]))
        combined_kw = list(dict.fromkeys(top_kw[:3] + ranked[1][1][3][:3]))
        return "multi_trade", top_score, combined_fields, combined_kw

    return top_role, top_score, top_fields, top_kw


def score_account(rec: dict) -> dict:
    """Computes Dual Scores (UK Proof + Cross-Field Trade Proof) and client-ready justification."""
    contacts = extract_contacts(rec)
    combined = " ".join([
        rec.get("handle", ""),
        rec.get("display_name", ""),
        rec.get("bio_exact", ""),
        rec.get("bio_link", ""),
        rec.get("video_hashtags", "").replace("#", " "),
        rec.get("post_desc", ""),
    ]).lower()

    uk_score = 0
    uk_proof_human = []

    country = rec.get("location_created", "")
    if country == "GB":
        uk_score += 5
        uk_proof_human.append("UK post (GB)")
    elif country in NON_UK_COUNTRIES:
        uk_score -= 4
        uk_proof_human.append(f"Non-UK post ({country})")

    if contacts["phone"]:
        uk_score += 4
        uk_proof_human.append("UK phone")
    if contacts["has_uk_domain"]:
        uk_score += 4
        uk_proof_human.append(".uk website")

    strong_hits = [s for s in SEEDS["uk_strong_signals"] if _contains_term(combined, s)]
    if strong_hits:
        uk_score += min(len(strong_hits) * 4, 8)
        uk_proof_human.extend(strong_hits[:2])

    med_hits = [s for s in SEEDS["uk_medium_signals"] if _contains_term(combined, s)]
    if med_hits:
        uk_score += min(len(med_hits) * 2, 6)
        uk_proof_human.extend(med_hits[:2])

    loc_hits = [loc for loc in SEEDS["uk_locations"] if _contains_term(combined, loc)]
    if loc_hits:
        uk_score += min(len(loc_hits) * 2, 4)
        clean_locs = [l.title() for l in loc_hits if l != "uk"]
        if clean_locs:
            uk_proof_human.extend(clean_locs[:2])

    neg_hits = [n for n in SEEDS["non_uk_penalties"] if _contains_term(combined, n)]
    if neg_hits:
        uk_score -= len(neg_hits) * 5

    noise_hits = [b for b in SEEDS["noise_blacklist"] if _contains_term(combined, b)]
    if noise_hits:
        uk_score -= 8

    trade_role, trade_score, matched_fields, matched_kw = cross_check_trade(rec)

    # Final shortlist decision
    if noise_hits or trade_role == "unknown" or uk_score < 2:
        tier = "REJECT"
    elif trade_score == 1 and uk_score < 6:
        # Matched ONLY in post tags with weak UK proof -> likely casual/repost
        tier = "REJECT"
    elif uk_score >= 5 and trade_score >= 3:
        tier = "HIGH_CONFIDENCE"
    else:
        tier = "MEDIUM_CONFIDENCE"

    # Build clean, client-readable explanation for why this lead was shortlisted
    uk_summary = ", ".join(dict.fromkeys(uk_proof_human))[:80] or "UK signals"
    fields_str = " + ".join(matched_fields) if matched_fields else "none"
    kw_str = ", ".join(matched_kw[:4])
    why_shortlisted = f"UK: {uk_summary} | Trade in {fields_str} ({kw_str})"

    clean_loc_clue = ", ".join(l.title() for l in loc_hits if l != "uk")[:40]
    if not clean_loc_clue and country == "GB":
        clean_loc_clue = "UK (Verified)"

    out = dict(rec)
    out.update({
        "trade_role": trade_role,
        "confidence_tier": tier,
        "uk_score": uk_score,
        "trade_match_score": trade_score,
        "matched_fields": fields_str,
        "why_shortlisted": why_shortlisted,
        "email": contacts["email"],
        "phone": contacts["phone"],
        "location_clue": clean_loc_clue,
        "link_enriched": int(rec.get("link_enriched", 0)),
    })
    return out