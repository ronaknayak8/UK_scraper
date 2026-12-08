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
NON_UK_COUNTRIES = {"US", "AU", "CA", "NZ", "ZA", "IE", "IN", "PH", "BR", "MX"}


def normalize_record(raw: dict, source: str = "recon_csv") -> dict:
    """Translates recon.csv rows OR raw Apify JSON into one unified schema."""
    if source == "apify":
        author = raw.get("authorMeta") or {}
        handle = (author.get("name") or "").lstrip("@")
        raw_tags = raw.get("hashtags") or []
        tags_str = " ".join(
            f"#{t.get('name', '').lower()}" for t in raw_tags if isinstance(t, dict) and t.get("name")
        )
        bio_link = author.get("bioLink")
        if isinstance(bio_link, dict):
            bio_link = bio_link.get("link") or ""

        return {
            "account_id": str(author.get("id") or handle),
            "handle": f"@{handle}" if handle else "",
            "display_name": author.get("nickName") or "",
            "bio_exact": (author.get("signature") or "").replace("\n", " | ").strip(),
            "bio_link": bio_link or "",
            "followers": int(author.get("fans") or 0),
            "video_count": int(author.get("video") or 0),
            "location_created": (raw.get("locationCreated") or "").upper(),
            "last_post_date": (raw.get("createTimeISO") or "")[:10],
            "video_hashtags": tags_str,
            "post_desc": (raw.get("text") or "").replace("\n", " ").strip(),
            "profile_url": author.get("profileUrl") or (f"https://www.tiktok.com/@{handle}" if handle else ""),
            "source": "apify",
        }

    # Default: recon.csv / DIY batch_recon.py schema
    handle = (raw.get("handle") or "").lstrip("@")
    def _to_int(val):
        try:
            return int(str(val).strip())
        except (ValueError, TypeError):
            return 0

    return {
        "account_id": str(raw.get("account_id") or handle),
        "handle": f"@{handle}" if handle else "",
        "display_name": raw.get("display_name") or "",
        "bio_exact": raw.get("bio_exact") or "",
        "bio_link": "" if (raw.get("bio_link") or "").upper() == "NONE" else (raw.get("bio_link") or ""),
        "followers": _to_int(raw.get("followers")),
        "video_count": _to_int(raw.get("video_count")),
        "location_created": (raw.get("location_created") or "").upper(),
        "last_post_date": raw.get("last_post_date") or "",
        "video_hashtags": raw.get("video_hashtags") or "",
        "post_desc": raw.get("post_desc") or "",
        "profile_url": raw.get("profile_url") or (f"https://www.tiktok.com/@{handle}" if handle else ""),
        "source": "diy_recon",
    }


def extract_contacts(rec: dict) -> dict:
    """Scans bio, link, caption, AND hashtags (catches #07... numbers)."""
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
    """Word-boundary match for short words like 'uk', substring match for emojis/phrases."""
    if not term.isascii() or " " in term or len(term) > 4:
        return term in text
    return bool(re.search(rf"\b{re.escape(term)}\b", text))


def classify_trade(text: str) -> tuple[str, list[str]]:
    """Assigns primary trade role by counting keyword hits per trade."""
    hits = {}
    matched_terms = {}
    for role, keywords in SEEDS["trade_roles"].items():
        found = [kw for kw in keywords if _contains_term(text, kw)]
        if found:
            hits[role] = len(found)
            matched_terms[role] = found

    if not hits:
        return "unknown", []

    sorted_roles = sorted(hits.items(), key=lambda x: x[1], reverse=True)
    top_role, top_count = sorted_roles[0]

    # Mark multi_trade if a second trade also has strong independent matches
    if len(sorted_roles) >= 2 and sorted_roles[1][1] >= 2 and sorted_roles[1][1] == top_count:
        return "multi_trade", matched_terms[top_role] + matched_terms[sorted_roles[1][0]]

    return top_role, matched_terms[top_role]


def score_account(rec: dict) -> dict:
    """Scores UK likelihood, detects noise traps, extracts contacts, and classifies trade."""
    contacts = extract_contacts(rec)

    combined = " ".join([
        rec.get("handle", ""),
        rec.get("display_name", ""),
        rec.get("bio_exact", ""),
        rec.get("bio_link", ""),
        rec.get("video_hashtags", "").replace("#", " "),
        rec.get("post_desc", ""),
    ]).lower()

    score = 0
    reasons = []

    # 1. Country metadata signal (strong, not an absolute kill on US)
    country = rec.get("location_created", "")
    if country == "GB":
        score += 5
        reasons.append("country:GB(+5)")
    elif country in NON_UK_COUNTRIES:
        score -= 4
        reasons.append(f"country:{country}(-4)")

    # 2. Direct UK contact signals
    if contacts["phone"]:
        score += 4
        reasons.append("uk_phone(+4)")
    if contacts["has_uk_domain"]:
        score += 4
        reasons.append("uk_domain(+4)")

    # 3. UK accreditations, brands, flags (+4 each, capped at +8)
    strong_hits = [s for s in SEEDS["uk_strong_signals"] if _contains_term(combined, s)]
    if strong_hits:
        pts = min(len(strong_hits) * 4, 8)
        score += pts
        reasons.append(f"uk_strong:{','.join(strong_hits[:3])}(+{pts})")

    # 4. UK trade slang & UK-tagged hashtags (+2 each, capped at +6)
    med_hits = [s for s in SEEDS["uk_medium_signals"] if _contains_term(combined, s)]
    if med_hits:
        pts = min(len(med_hits) * 2, 6)
        score += pts
        reasons.append(f"uk_jargon:{','.join(med_hits[:3])}(+{pts})")

    # 5. UK cities/counties (+2 each, capped at +4)
    loc_hits = [loc for loc in SEEDS["uk_locations"] if _contains_term(combined, loc)]
    if loc_hits:
        pts = min(len(loc_hits) * 2, 4)
        score += pts
        reasons.append(f"uk_loc:{','.join(loc_hits[:3])}(+{pts})")

    # 6. Non-UK text penalties (-5 each)
    neg_hits = [n for n in SEEDS["non_uk_penalties"] if _contains_term(combined, n)]
    if neg_hits:
        pts = len(neg_hits) * 5
        score -= pts
        reasons.append(f"non_uk:{','.join(neg_hits[:2])}(-{pts})")

    # 7. Noise/DIY-homeowner/agency trap check
    noise_hits = [b for b in SEEDS["noise_blacklist"] if _contains_term(combined, b)]
    if noise_hits:
        score -= 8
        reasons.append(f"noise:{','.join(noise_hits[:2])}(-8)")

    trade_role, role_terms = classify_trade(combined)

    # Final decision tiers
    if noise_hits or trade_role == "unknown" and score < 4:
        uk_tier = "REJECT"
    elif score >= 4:
        uk_tier = "CONFIRMED_UK"
    elif score >= 2:
        uk_tier = "REVIEW_UK"
    else:
        uk_tier = "REJECT"

    enriched = dict(rec)
    enriched.update({
        "trade_role": trade_role,
        "uk_score": score,
        "uk_tier": uk_tier,
        "email": contacts["email"],
        "phone": contacts["phone"],
        "location_clue": ", ".join(loc_hits[:3]),
        "score_reasons": " | ".join(reasons),
        "role_clues": ", ".join(role_terms[:4]),
    })
    return enriched