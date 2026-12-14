import argparse
import json
import os
import re
from difflib import SequenceMatcher
from fetch_data import fetch_crm_accounts, scrape_all_communities

CRM_FILE = "crm_accounts.json"
WEB_FILE = "web_communities.json"
PROPOSALS_FILE = "proposals.json"
DECISIONS_FILE = "decisions.json"


def norm_text(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def norm_street(s: str) -> str:
    s = (s or "").lower()
    replacements = {
        r"\bstreet\b": "st", r"\broad\b": "rd", r"\bavenue\b": "ave",
        r"\bboulevard\b": "blvd", r"\bdrive\b": "dr", r"\blane\b": "ln",
        r"\bway\b": "way", r"\bparkway\b": "pkwy", r"\bhighway\b": "hwy",
        r"\bnorth\b": "n", r"\bsouth\b": "s", r"\beast\b": "e", r"\bwest\b": "w",
    }
    for pat, rep in replacements.items():
        s = re.sub(pat, rep, s)
    return re.sub(r"[^a-z0-9]", "", s)


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, norm_text(a), norm_text(b)).ratio()


def load_decisions() -> dict:
    if os.path.exists(DECISIONS_FILE):
        with open(DECISIONS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def find_bellhaven_parent(crm_accounts: list[dict]) -> dict:
    for acc in crm_accounts:
        if "bellhaven" in acc["name"].lower() and not acc.get("parent_id"):
            return acc
    raise RuntimeError("Bellhaven corporate parent account not found in CRM.")


def score_match(web: dict, acc: dict) -> tuple[float, list[str]]:
    reasons = []
    score = 0.0
    if norm_street(web.get("street")) and norm_street(web.get("street")) == norm_street(acc.get("billing_street")):
        score += 0.55
        reasons.append("Exact normalized street match")
    if norm_text(web.get("city")) == norm_text(acc.get("billing_city")) and norm_text(web.get("state")) == norm_text(acc.get("billing_state")):
        score += 0.20
        reasons.append("City/State match")
    if (web.get("zip") or "")[:5] == (acc.get("billing_zip") or "")[:5] and web.get("zip"):
        score += 0.10
        reasons.append("ZIP match")
    name_sim = similarity(web.get("name"), acc.get("name"))
    if name_sim >= 0.65:
        score += 0.25 * name_sim
        reasons.append(f"Name similarity {name_sim:.0%}")
    return score, reasons


def refresh_snapshots() -> tuple[list[dict], list[dict]]:
    crm = fetch_crm_accounts()
    web = scrape_all_communities()
    with open(CRM_FILE, "w", encoding="utf-8") as f:
        json.dump(crm, f, indent=2)
    with open(WEB_FILE, "w", encoding="utf-8") as f:
        json.dump(web, f, indent=2)
    return crm, web


def generate_proposals(crm_accounts: list[dict], web_communities: list[dict]) -> list[dict]:
    decisions = load_decisions()
    parent = find_bellhaven_parent(crm_accounts)
    parent_id = parent["account_id"]
    parent_name = parent["name"]

    facility_accounts = [
        a for a in crm_accounts
        if a["account_id"] != parent_id and (a.get("billing_street") or a.get("parent_id"))
    ]

    matched_account_ids = set()
    proposals = []

    for web in web_communities:
        scored = []
        for acc in facility_accounts:
            sc, reasons = score_match(web, acc)
            if sc >= 0.65:
                scored.append((sc, reasons, acc))
        scored.sort(key=lambda x: x[0], reverse=True)

        # Case 1: Missing from CRM
        if not scored:
            pid = f"CREATE::{norm_text(web['name'])}::{norm_street(web['street'])}"
            if pid not in decisions:
                proposals.append({
                    "proposal_id": pid,
                    "category": "New Community (Missing from CRM)",
                    "action_type": "POST_NEW_ACCOUNT",
                    "target_account_id": None,
                    "web_evidence": web,
                    "crm_before": None,
                    "reasons": ["Listed on Bellhaven website; no matching CRM facility found."],
                    "payload": {
                        "name": web["name"],
                        "parent_id": parent_id,
                        "billing_street": web["street"],
                        "billing_city": web["city"],
                        "billing_state": web["state"],
                        "billing_zip": web["zip"],
                        "care_type": ", ".join(web["care_offerings"]) or "Assisted Living",
                        "phone": web.get("phone") or None,
                        "status": "Active",
                        "note": f"Added via Bellhaven website reconciliation ({web['url']}).",
                    },
                })
            continue

        # Pick surviving account if duplicate CRM rows exist
        if len(scored) > 1:
            scored.sort(
                key=lambda x: (
                    (x[2].get("lifetime_revenue") or 0) > 0,
                    (x[2].get("outstanding_ar") or 0) > 0,
                    x[2].get("status") == "Active",
                    x[2].get("parent_id") == parent_id,
                    x[0],
                ),
                reverse=True,
            )

        best_score, best_reasons, primary = scored[0]
        matched_account_ids.add(primary["account_id"])

        # Case 2: Duplicate CRM accounts for this facility
        for dup_score, dup_reasons, dup in scored[1:]:
            matched_account_ids.add(dup["account_id"])
            if dup.get("status") == "Inactive" and dup.get("duplicate_of_account") == primary["account_id"]:
                continue
            pid = f"DUP::{dup['account_id']}::INTO::{primary['account_id']}"
            if pid not in decisions:
                proposals.append({
                    "proposal_id": pid,
                    "category": "Duplicate CRM Account",
                    "action_type": "PATCH_DUPLICATE",
                    "target_account_id": dup["account_id"],
                    "web_evidence": web,
                    "crm_before": dup,
                    "reasons": [
                        f"Duplicate of surviving account {primary['name']} ({primary['account_id']}).",
                        *dup_reasons,
                    ],
                    "payload": {
                        "status": "Inactive",
                        "duplicate_of_account": primary["account_id"],
                        "note": f"Marked Inactive as duplicate of {primary['account_id']} ({primary['name']}).",
                    },
                })

        # Case 3: Surviving primary account updates & CHOW Billing SOP
        wrong_parent = primary.get("parent_id") != parent_id
        name_diff = norm_text(primary.get("name")) != norm_text(web.get("name"))
        inactive_status = primary.get("status") != "Active"

        if not (wrong_parent or name_diff or inactive_status):
            continue

        rev = float(primary.get("lifetime_revenue") or 0)
        ar = float(primary.get("outstanding_ar") or 0)

        if wrong_parent and rev > 0 and ar > 0:
            if primary.get("chow_current_account"):
                continue
            pid = f"CHOW::{primary['account_id']}::{norm_text(web['name'])}"
            if pid not in decisions:
                proposals.append({
                    "proposal_id": pid,
                    "category": "CHOW Billing SOP (Preserve Old + Create New)",
                    "action_type": "CHOW_SPLIT",
                    "target_account_id": primary["account_id"],
                    "web_evidence": web,
                    "crm_before": primary,
                    "reasons": [
                        f"Parent mismatch: currently '{primary.get('parent_name')}' ({primary.get('parent_id')}) instead of '{parent_name}' ({parent_id}).",
                        f"SOP Triggered: lifetime_revenue=${rev:,.2f} (>0) AND outstanding_ar=${ar:,.2f} (>0).",
                        "Preserving old account untouched (except chow_current_account) and creating new account under Bellhaven.",
                        *best_reasons,
                    ],
                    "new_account_payload": {
                        "name": web["name"],
                        "parent_id": parent_id,
                        "billing_street": web["street"] or primary.get("billing_street"),
                        "billing_city": web["city"] or primary.get("billing_city"),
                        "billing_state": web["state"] or primary.get("billing_state"),
                        "billing_zip": web["zip"] or primary.get("billing_zip"),
                        "care_type": ", ".join(web["care_offerings"]) or primary.get("care_type"),
                        "phone": web.get("phone") or primary.get("phone"),
                        "status": "Active",
                        "note": f"Created via CHOW SOP from prior account {primary['account_id']}.",
                    },
                })
        else:
            patch_body = {}
            change_notes = list(best_reasons)
            if wrong_parent:
                patch_body["parent_id"] = parent_id
                change_notes.append(
                    f"Safe to re-parent directly (lifetime_revenue=${rev:,.2f}, outstanding_ar=${ar:,.2f})."
                )
            if name_diff:
                patch_body["name"] = web["name"]
                change_notes.append(f"Name update: '{primary['name']}' -> '{web['name']}'.")
            if inactive_status:
                patch_body["status"] = "Active"
                change_notes.append(f"Status update: '{primary.get('status')}' -> 'Active'.")
            patch_body["note"] = f"Reconciled with Bellhaven website ({web['url']})."

            pid = f"UPDATE::{primary['account_id']}::{','.join(sorted(patch_body.keys()))}"
            if pid not in decisions:
                proposals.append({
                    "proposal_id": pid,
                    "category": "Account Update (Re-parent / Rename / Activate)",
                    "action_type": "PATCH_ACCOUNT",
                    "target_account_id": primary["account_id"],
                    "web_evidence": web,
                    "crm_before": primary,
                    "reasons": change_notes,
                    "payload": patch_body,
                })

    # Case 4: CRM accounts currently under Bellhaven parent that are NOT on the website
    for acc in facility_accounts:
        if acc["account_id"] in matched_account_ids:
            continue
        if acc.get("parent_id") == parent_id and acc.get("status") == "Active":
            pid = f"DEPARTED::{acc['account_id']}"
            if pid not in decisions:
                proposals.append({
                    "proposal_id": pid,
                    "category": "Departed / Unlisted Under Bellhaven",
                    "action_type": "PATCH_DEPARTED",
                    "target_account_id": acc["account_id"],
                    "web_evidence": None,
                    "crm_before": acc,
                    "reasons": [
                        f"Account is Active under Bellhaven ({parent_id}) in CRM, but no matching location appears among the {len(web_communities)} Bellhaven website communities.",
                    ],
                    "payload": {
                        "status": "Inactive",
                        "note": "Facility no longer listed on Bellhaven Senior Living website; marked Inactive pending verification.",
                    },
                })

    with open(PROPOSALS_FILE, "w", encoding="utf-8") as f:
        json.dump(proposals, f, indent=2)
    return proposals


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true", help="Re-fetch live CRM accounts and website communities first")
    args = parser.parse_args()

    if args.refresh or not (os.path.exists(CRM_FILE) and os.path.exists(WEB_FILE)):
        print("Refreshing CRM accounts and website communities...")
        crm, web = refresh_snapshots()
    else:
        crm = json.load(open(CRM_FILE, encoding="utf-8"))
        web = json.load(open(WEB_FILE, encoding="utf-8"))

    props = generate_proposals(crm, web)
    print(f"Generated {len(props)} pending proposals.")

def facility_accounts_filter(crm_accounts: list[dict], parent_id: str) -> list[dict]:
    return [
        a for a in crm_accounts
        if a.get("account_id") != parent_id and (a.get("billing_street") or a.get("parent_id"))
    ]
