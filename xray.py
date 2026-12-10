import json, re
from curl_cffi import requests
from fetchers.enrich_links import _solve_slardar_waf

handle = "uk.plumber"
headers = {"Accept-Language": "en-GB,en;q=0.9"}

with requests.Session(impersonate="chrome") as s:
    r = s.get(f"https://www.tiktok.com/@{handle}", headers=headers, timeout=20)
    print(f"1st fetch -> status={r.status_code} | bytes={len(r.text):,} | SlardarWAF={'SlardarWAF' in r.text}")
    html = r.text
    if "SlardarWAF" in html or 'id="cs"' in html:
        cookies = _solve_slardar_waf(html)
        print(f"WAF solved -> {bool(cookies)} | cookies={list(cookies.keys())}")
        if cookies:
            r2 = s.get(r.url, headers=headers, cookies=cookies, timeout=20)
            html = r2.text
            print(f"2nd fetch -> status={r2.status_code} | bytes={len(html):,}")

m = re.search(r'<script[^>]*id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.S)
if not m:
    print("JSON NOT FOUND! First 300 chars:", html[:300].replace("\n", " "))
else:
    ud = json.loads(m.group(1)).get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {})
    user = ud.get("userInfo", {}).get("user") or {}
    print(f"JSON FOUND! statusCode={ud.get('statusCode')} | statusMsg={ud.get('statusMsg')}")
    print(f"User loaded={bool(user)} | bioLink={user.get('bioLink')} | bio={(user.get('signature') or '')[:60]}")
