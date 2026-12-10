import base64
import hashlib
import json
import random
import re
import time
from curl_cffi import requests
from core.scorer import score_account
from core.database import upsert_lead

TLS_PROFILES = ["chrome", "safari"]


def _b64_decode(s: str) -> bytes:
    s = s.strip()
    return base64.b64decode(s + "=" * (-len(s) % 4))


def _get_p_class(html: str, elem_id: str) -> str:
    tag_match = re.search(rf'<p[^>]*\bid=["\']{elem_id}["\'][^>]*>', html)
    if not tag_match:
        return ""
    cls_match = re.search(r'\bclass=["\']([^"\']*)["\']', tag_match.group(0))
    return cls_match.group(1) if cls_match else ""


def _solve_slardar_waf(html: str) -> dict[str, str]:
    cs_raw = _get_p_class(html, "cs")
    if not cs_raw:
        return {}
    try:
        data = json.loads(_b64_decode(cs_raw))
        seed = _b64_decode(data["v"]["a"])
        target = _b64_decode(data["v"]["c"])
    except Exception:
        return {}

    base_hash = hashlib.sha256(seed)
    solved = False
    for i in range(1_000_001):
        h = base_hash.copy()
        h.update(str(i).encode())
        if h.digest() == target:
            data["d"] = base64.b64encode(str(i).encode()).decode()
            solved = True
            break
    if not solved:
        return {}

    wci_name = _get_p_class(html, "wci") or "_wafchallengeid"
    cookies = {
        wci_name: base64.b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
    }
    rci_name = _get_p_class(html, "rci")
    rs_value = _get_p_class(html, "rs")
    if rci_name and rs_value:
        cookies[rci_name] = rs_value
    return cookies


def fetch_profile_link_and_bio(handle: str) -> dict:
    """Fetches a public TikTok profile for $0 to pull its clickable bioLink & full bio."""
    clean = handle.lstrip("@").strip()
    url = f"https://www.tiktok.com/@{clean}"
    headers = {"Accept-Language": "en-GB,en;q=0.9"}

    html = ""
    for profile in TLS_PROFILES:
        try:
            with requests.Session(impersonate=profile) as session:
                resp = session.get(url, allow_redirects=True, timeout=20, headers=headers)
                html = resp.text
                if "SlardarWAF" in html or 'id="cs"' in html or "Please wait" in html:
                    waf_cookies = _solve_slardar_waf(html)
                    if waf_cookies:
                        resp = session.get(
                            resp.url,
                            allow_redirects=True,
                            timeout=20,
                            headers=headers,
                            cookies=waf_cookies,
                        )
                        html = resp.text
                break
        except Exception:
            continue

    match = re.search(
        r'<script[^>]*id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
        html,
        re.S,
    )
    if not match:
        return {}

    try:
        scope = json.loads(match.group(1)).get("__DEFAULT_SCOPE__", {})
        user = scope.get("webapp.user-detail", {}).get("userInfo", {}).get("user") or {}
    except json.JSONDecodeError:
        return {}

    if not user:
        return {}

    bio_link = user.get("bioLink")
    if isinstance(bio_link, dict):
        bio_link = bio_link.get("link") or ""

    return {
        "bio_link": (bio_link or "").strip(),
        "bio_exact": (user.get("signature") or "").replace("\n", " | ").strip(),
    }


def enrich_missing_links(conn, max_profiles: int = 0) -> tuple[int, int]:
    """Enriches shortlisted UK leads missing bio_link for $0, checkpointing every row."""
    query = """
        SELECT * FROM leads
        WHERE confidence_tier IN ('HIGH_CONFIDENCE', 'MEDIUM_CONFIDENCE')
          AND (bio_link IS NULL OR bio_link = '')
          AND link_enriched = 0
        ORDER BY
          CASE confidence_tier WHEN 'HIGH_CONFIDENCE' THEN 1 ELSE 2 END,
          followers DESC
    """
    rows = conn.execute(query).fetchall()
    if max_profiles > 0:
        rows = rows[:max_profiles]

    if not rows:
        print("[✓] All shortlisted leads already checked for clickable bio links.")
        return 0, 0

    print(f"\n[Step 3 - $0 Enricher] Fetching clickable bio links for {len(rows)} shortlisted UK leads...")
    checked = 0
    links_found = 0

    for idx, row in enumerate(rows, start=1):
        rec = dict(row)
        handle = rec["handle"]
        extra = fetch_profile_link_and_bio(handle)
        checked += 1

        if extra.get("bio_link"):
            rec["bio_link"] = extra["bio_link"]
            links_found += 1
        if extra.get("bio_exact") and len(extra["bio_exact"]) > len(rec.get("bio_exact") or ""):
            rec["bio_exact"] = extra["bio_exact"]

        rec["link_enriched"] = 1
        # Re-score so newly found .co.uk links or bio contacts immediately upgrade the lead
        rescored = score_account(rec)
        upsert_lead(conn, rescored)
        conn.commit()

        status = f"LINK FOUND: {rec['bio_link']}" if extra.get("bio_link") else "no link on profile"
        print(f"  [{idx}/{len(rows)}] {handle:24s} -> {status}")

        if idx < len(rows):
            time.sleep(random.uniform(1.5, 3.0))

    return checked, links_found