import json
import os
import re
import time
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://analyst-assessment-production.up.railway.app"
API_BASE = f"{BASE_URL}/api/v1"


def load_token() -> str:
    """Read the CRM token from the environment, or from a local .env file that is not committed."""
    token = os.environ.get("BELLHAVEN_TOKEN", "").strip()
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not token and os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key == "BELLHAVEN_TOKEN":
                    token = value.strip()
    if not token:
        raise RuntimeError("Set BELLHAVEN_TOKEN in the environment or in a .env file next to fetch_data.py.")
    return token


TOKEN = load_token()

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/json",
    "User-Agent": "BellhavenReconciler/1.0",
}


def fetch_crm_accounts() -> list[dict]:
    """Fetch all accounts from the sandbox CRM API."""
    accounts = []
    page = 1
    while True:
        resp = requests.get(
            f"{API_BASE}/accounts",
            headers=HEADERS,
            params={"page": page, "page_size": 100},
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            accounts.extend(payload)
            break
        batch = payload.get("items") or payload.get("data") or payload.get("accounts") or payload.get("results") or []
        accounts.extend(batch)
        if not batch or len(accounts) >= payload.get("total", len(accounts)):
            break
        page += 1
    return accounts


def scrape_community_detail(url: str) -> dict:
    """Scrape a community page for structured address, phone, and care offerings."""
    resp = requests.get(url, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    name_el = soup.find("h1")
    name = name_el.get_text(strip=True) if name_el else ""
    lines = [line.strip() for line in soup.get_text("\n", strip=True).split("\n") if line.strip()]

    street = city = state = zip_code = phone = ""
    care_offerings = []

    for i, line in enumerate(lines):
        if line == "Address" and i + 2 < len(lines):
            street = lines[i + 1]
            m = re.match(r"^([^,]+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)$", lines[i + 2])
            if m:
                city, state, zip_code = m.groups()
        elif line == "Phone" and i + 1 < len(lines):
            phone = lines[i + 1]

    # Each care offering is its own badge, so read every badge and not only the first line.
    for dt in soup.find_all("dt"):
        if dt.get_text(strip=True) == "Care Offerings":
            dd = dt.find_next_sibling("dd")
            care_offerings = [b.get_text(strip=True) for b in dd.select(".badge")] if dd else []

    # Stop instead of saving a half-read page: blanks here would become bad proposals.
    missing = [k for k, v in {"name": name, "street": street, "zip": zip_code, "care offerings": care_offerings}.items() if not v]
    if missing:
        raise RuntimeError(f"Could not read {', '.join(missing)} from {url}. The page layout may have changed.")

    return {
        "name": name,
        "url": url,
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "phone": phone,
        "care_offerings": care_offerings,
    }


def scrape_all_communities() -> list[dict]:
    """Crawl homepage + /communities pagination so all 35 communities are captured."""
    community_urls = set()
    seed_pages = [f"{BASE_URL}/", f"{BASE_URL}/communities"]
    page = 2

    for url in seed_pages:
        resp = requests.get(url, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for a in soup.select('a[href^="/communities/"]'):
            if a["href"].rstrip("/") != "/communities":
                community_urls.add(urljoin(BASE_URL, a["href"]))

    while True:
        list_url = f"{BASE_URL}/communities?page={page}"
        resp = requests.get(list_url, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=15)
        if resp.status_code == 404:
            break
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        links = {
            urljoin(BASE_URL, a["href"])
            for a in soup.select('a[href^="/communities/"]')
            if a["href"].rstrip("/") != "/communities"
        }
        if not (links - community_urls):
            break
        community_urls.update(links)
        page += 1
        time.sleep(0.15)

    results = []
    for url in sorted(community_urls):
        results.append(scrape_community_detail(url))
        time.sleep(0.1)
    return results


if __name__ == "__main__":
    crm_accounts = fetch_crm_accounts()
    web_communities = scrape_all_communities()
    with open("crm_accounts.json", "w", encoding="utf-8") as f:
        json.dump(crm_accounts, f, indent=2)
    with open("web_communities.json", "w", encoding="utf-8") as f:
        json.dump(web_communities, f, indent=2)
    print(f"Saved {len(crm_accounts)} CRM accounts and {len(web_communities)} website communities.")
