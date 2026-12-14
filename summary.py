"""Numbers and labels for the dashboard. No Streamlit and no API calls in here."""
import re
from datetime import datetime

from reconcile import crm_care_types, norm_street, norm_text, score_match, similarity

WRONG_PARENT = "Wrong parent: move"
WRONG_PARENT_BILLING = "Wrong parent: billing rule (CHOW)"
NAME_OR_ZIP = "Name or ZIP fix"
DUPLICATE = "Duplicate record"
MISSING = "Missing from CRM"
NOT_ON_SITE = "Not on website"
ISSUE_TYPES = [WRONG_PARENT, WRONG_PARENT_BILLING, NAME_OR_ZIP, DUPLICATE, MISSING, NOT_ON_SITE]


def issue_type(prop: dict) -> str:
    action = prop["action_type"]
    if action in ("CHOW_SPLIT", "PATCH_CHOW_LINK"):
        return WRONG_PARENT_BILLING
    if action == "PATCH_DUPLICATE":
        return DUPLICATE
    if action == "POST_NEW_ACCOUNT":
        return MISSING
    if action == "PATCH_DEPARTED":
        return NOT_ON_SITE
    return WRONG_PARENT if "parent_id" in prop["payload"] else NAME_OR_ZIP


CONFIDENCE_LEVELS = ["High", "Medium", "Low"]
NO_MATCH = "No match"


def match_confidence(web: dict | None, acc: dict | None) -> str | None:
    """High: same street and nearly the same name. Medium: same street, different name.
    Low: the street does not match, so the link rests on name, city, ZIP or phone."""
    if not web or not acc:
        return None
    if norm_street(web["street"]) != norm_street(acc.get("billing_street")):
        return "Low"
    return "High" if similarity(web["name"], acc["name"]) >= 0.85 else "Medium"


def main_accounts(crm: list[dict], web: list[dict], issues: list[dict]) -> dict:
    """Each website location's main CRM account, by website address. None means it has no account."""
    duplicates = {p["target_account_id"] for p in issues if p["action_type"] == "PATCH_DUPLICATE"}
    main = {
        p["web_evidence"]["url"]: p["crm_before"] for p in issues
        if p["web_evidence"] and p["action_type"] != "PATCH_DUPLICATE"
    }
    usable = [
        a for a in crm
        if a.get("billing_street") and a["account_id"] not in duplicates
        and not a.get("duplicate_of_account") and not a.get("chow_current_account")
    ]
    for w in web:
        if w["url"] not in main:
            main[w["url"]] = max(usable, key=lambda a: score_match(w, a)[0])
    return main


def confidence_counts(web: list[dict], main: dict) -> dict:
    """Confidence of each location's main account. Locations with no account are left out."""
    counts = {level: 0 for level in CONFIDENCE_LEVELS}
    for w in web:
        level = match_confidence(w, main[w["url"]])
        if level:
            counts[level] += 1
    return counts


def find_open_issues(issues: list[dict], decisions: dict) -> list[dict]:
    """Issues not fixed yet. A rejected issue was left as it is, so it is still open."""
    return [p for p in issues if decisions.get(p["proposal_id"], {}).get("decision") != "approved"]


ACTION_TEXT = {
    WRONG_PARENT: "Change parent to Bellhaven",
    NAME_OR_ZIP: "Correct the name or ZIP",
    DUPLICATE: "Mark Inactive and link to the account to keep",
    MISSING: "Create a new account",
    NOT_ON_SITE: "Set to Needs Review",
}


def action_text(prop: dict) -> str:
    if prop["action_type"] == "CHOW_SPLIT":
        return "Keep old account, create a new one, link them"
    if prop["action_type"] == "PATCH_CHOW_LINK":
        return "Keep old account, link to the new owner's account"
    text = ACTION_TEXT[issue_type(prop)]
    if issue_type(prop) == WRONG_PARENT and "name" in prop["payload"]:
        text += " and rename"
    return text


def action_badge(prop: dict) -> str:
    """A few words for the Action line."""
    if prop["action_type"] == "CHOW_SPLIT":
        return "Create New Account and Link Old One"
    if prop["action_type"] == "PATCH_CHOW_LINK":
        return "Link to New Owner's Account"
    kind = issue_type(prop)
    if kind == WRONG_PARENT:
        return "Change Parent and Rename" if "name" in prop["payload"] else "Change Parent"
    if kind == NAME_OR_ZIP:
        fixes = [word for key, word in (("name", "Name"), ("billing_zip", "ZIP")) if key in prop["payload"]]
        return f"Correct {' and '.join(fixes)}" if fixes else "Update Account"
    return {DUPLICATE: "Mark as Duplicate", MISSING: "Create New Account", NOT_ON_SITE: "Flag for Review"}[kind]


# Views whose list comes from open issues. Each one also filters the proposals.
ISSUE_VIEWS = {
    "Left to review": lambda p: True,
    "Pending": lambda p: True,
}


def decision_rows(decisions: dict, only: str | None = None) -> list[dict]:
    """The decision log, newest first. only is "approved", "rejected" or None for both."""
    rows = [
        {
            "Facility": d.get("facility", ""),
            "Decision": d["decision"].capitalize(),
            "Issue": d.get("issue", ""),
            "When": datetime.fromisoformat(d["timestamp"]).astimezone(),
            "Result": d["detail"],
            "Comment": d.get("comment", ""),
        }
        for d in decisions.values() if only in (None, d["decision"])
    ]
    return sorted(rows, key=lambda r: r["When"], reverse=True)


def account_rows(view: str, crm: list[dict], web: list[dict], main: dict, open_issues: list[dict], pending: list[dict]) -> list[dict]:
    """The accounts behind one tile."""
    issue_for = {p["web_evidence"]["url"]: p for p in open_issues if p["web_evidence"] and p["action_type"] != "PATCH_DUPLICATE"}

    def row(w, a, p):
        w, a = w or {}, a or {}
        return {
            "Facility": w.get("name") or a.get("name", ""),
            "CRM name": a.get("name", ""),
            "Issue": issue_type(p) if p else "",
            "What approval does": action_text(p) if p else "",
            "Website street": w.get("street", ""),
            "CRM street": a.get("billing_street", ""),
            "City": w.get("city") or a.get("billing_city", ""),
            "State": w.get("state") or a.get("billing_state", ""),
            "Parent company": a.get("parent_name", ""),
            "Parent ID": a.get("parent_id", ""),
            "Status": a.get("status", ""),
            "Lifetime revenue": float(a["lifetime_revenue"] or 0) if a else None,
            "Outstanding AR": float(a["outstanding_ar"] or 0) if a else None,
            "CRM account ID": a.get("account_id", ""),
        }

    if view in ISSUE_VIEWS:
        source = pending if view in ("Left to review", "Pending") else open_issues
        return [row(p["web_evidence"], p["crm_before"], p) for p in source if ISSUE_VIEWS[view](p)]
    if view == "CRM records":
        by_account = {p["target_account_id"]: p for p in open_issues if p["target_account_id"]}
        return [row(None, a, by_account.get(a["account_id"])) for a in crm]
    rows = [(w, main[w["url"]], issue_for.get(w["url"])) for w in web]
    if view == "Correct in CRM":
        rows = [r for r in rows if r[2] is None]
    elif view == "Matched to CRM":
        rows = [r for r in rows if r[2] is None or issue_type(r[2]) != MISSING]
    return [row(*r) for r in rows]


def summarize(crm: list[dict], web: list[dict], issues: list[dict], pending: list[dict], decisions: dict) -> dict:
    """issues are all problems found in the snapshot, whatever was decided about them.

    An approved issue is fixed in the CRM, so it no longer counts as open. A rejected one was
    left as it is, so it still does.
    """
    approved = {pid for pid, d in decisions.items() if d["decision"] == "approved"}
    open_issues = find_open_issues(issues, decisions)
    counts = {t: 0 for t in ISSUE_TYPES}
    for p in open_issues:
        counts[issue_type(p)] += 1
    # A duplicate is a problem with the extra record, not with the location's main account.
    wrong_locations = {
        p["web_evidence"]["url"] for p in open_issues
        if p["web_evidence"] and p["action_type"] != "PATCH_DUPLICATE"
    }
    return {
        "matched": len(web) - counts[MISSING],

        "crm_records": len(crm),
        "locations": len(web),
        "correct": len(web) - len(wrong_locations),
        "counts": counts,
        "pending": len(pending),
        "approved": len(approved),
        "rejected": len(decisions) - len(approved),
        "total": len(pending) + len(decisions),
    }


def headline(prop: dict) -> str:
    return (prop["web_evidence"] or prop["crm_before"])["name"]


def _money(value) -> str:
    return f"${float(value or 0):,.0f}"


def _place(city, state, zip_code) -> str:
    return f"{city or ''}, {state or ''} {zip_code or ''}".strip(", ")


def detail(prop: dict, accounts: dict) -> dict:
    """What the detail panel shows: the website, the CRM record as it is now, and what approval leaves behind.

    rows has one line for each field: (label, website, CRM now, after approval, does it change).
    Each of the three values is (text, small text under it). An empty text means there is nothing to show.
    accounts has one line for each account involved, and is empty when there is only one:
    (which account, name, parent, status, old status, revenue, money owed, account id).
    """
    web, before, action = prop["web_evidence"], prop["crm_before"], prop["action_type"]
    makes_new = action in ("POST_NEW_ACCOUNT", "CHOW_SPLIT")
    after = prop["new_account_payload"] if action == "CHOW_SPLIT" else prop["payload"]
    if not makes_new:
        after = {**before, **after}

    def linked(key):
        """An account id shown as that account's name, with the id under it."""
        return lambda a: (_short(accounts.get(a[key], {}).get("name", a[key])), a[key]) if a.get(key) else ("", "")

    def plain(key):
        return lambda a: (a.get(key) or "", "")

    def note(a):
        return re.sub(r"\(https?://[^)]+\)", "(with the website link)", a.get("note") or ""), ""

    fields = [
        ("Name", web and web["name"], plain("name")),
        ("Street", web and web["street"], plain("billing_street")),
        ("City, State, ZIP", web and _place(web["city"], web["state"], web["zip"]),
         lambda a: (_place(a.get("billing_city"), a.get("billing_state"), a.get("billing_zip")), "")),
        ("Phone", web and web["phone"], plain("phone")),
        ("Care Type", web and ", ".join(web["care_offerings"]), plain("care_type")),
        ("Parent Company", web and "Bellhaven Senior Living", linked("parent_id")),
        ("Status", None, plain("status")),
        ("Lifetime Revenue", None, lambda a: (_money(a.get("lifetime_revenue")), "")),
        ("Outstanding AR", None, lambda a: (_money(a.get("outstanding_ar")), "")),
        ("Duplicate Of", None, linked("duplicate_of_account")),
        ("CHOW Link", None, linked("chow_current_account")),
        ("Account ID", None, lambda a: (a.get("account_id") or "Given by the CRM", "")),
        ("Note", None, note),
    ]
    rows = []
    for label, site, get in fields:
        now, then = get(before) if before else ("", ""), get(after)
        if label in ("Duplicate Of", "CHOW Link", "Note") and not now[0] and not then[0]:
            continue
        # The CRM has its own words for care types, so explain a value that looks different from the website's.
        site_small = ""
        if label == "Care Type" and web and crm_care_types(web)[0] != web["care_offerings"][0]:
            site_small = f"{crm_care_types(web)[0]} in the CRM"
        rows.append((label, (site or "", site_small), now, then, not makes_new and now != then))

    def line(label, acc, old_status=None):
        status = acc.get("status", "")
        return (
            label, acc.get("name", ""), _short(accounts.get(acc.get("parent_id"), {}).get("name")) or "None", status,
            old_status if old_status and old_status != status else None, _money(acc.get("lifetime_revenue")), _money(acc.get("outstanding_ar")),
            acc.get("account_id", ""),
        )

    involved = []
    if action == "CHOW_SPLIT":
        involved = [line("Old account (kept)", before), line("New account", after)]
    elif action == "PATCH_CHOW_LINK":
        involved = [line("This account (kept)", before), line("New owner's account", accounts.get(after["chow_current_account"], {}))]
    elif action == "PATCH_DUPLICATE":
        involved = [line("This duplicate", after, before["status"]), line("Account to keep", accounts.get(after["duplicate_of_account"], {}))]
    return {"rows": rows, "accounts": involved}

def _short(name: str | None) -> str:
    return (name or "").replace(" (Parent Account)", "")


def plain_summary(prop: dict, names: dict) -> str:
    """One or two sentences that say what approving does, and why when the values alone do not show it."""
    web, acc, action = prop["web_evidence"] or {}, prop["crm_before"] or {}, prop["action_type"]
    if action == "POST_NEW_ACCOUNT":
        return f"Adds a new account for {web['name']} under Bellhaven Senior Living. It is on the website, and the CRM has no account for it."
    if action == "CHOW_SPLIT":
        return (
            f"Adds a new account under Bellhaven Senior Living and links the old {_short(acc['parent_name'])} account to it. "
            "The old account has revenue and money owed, so billing needs it kept. Nothing else on it changes."
        )
    if action == "PATCH_CHOW_LINK":
        new_owner = names.get(prop["payload"]["chow_current_account"], "the new owner's account")
        return (
            f"Links this account to {new_owner}, which is at the same address under another company. It is no longer on the Bellhaven website. "
            "It has revenue and money owed, so billing needs it kept. Nothing else on it changes."
        )
    if action == "PATCH_DUPLICATE":
        keep = names.get(prop["payload"]["duplicate_of_account"], "the account to keep")
        twin = " (a second account with the same name)" if keep == acc["name"] else ""
        return f"Marks {acc['name']} as Inactive and links it to {keep}{twin}, which stays. Both are at the same address."
    if action == "PATCH_DEPARTED":
        return (
            "Sets the status to Needs Review. The CRM has it as an active Bellhaven account, but it is not on the website, "
            "and nothing shows whether it was sold, closed or renamed."
        )
    parts, new = [], prop["payload"]
    if "parent_id" in new:
        old_parent = _short(acc.get("parent_name"))
        parts.append(f"moves the account from {old_parent} to Bellhaven Senior Living" if old_parent else "puts the account under Bellhaven Senior Living (it has no parent today)")
    if "name" in new:
        parts.append(f"changes the name from {acc['name']} to {new['name']}")
    if "billing_zip" in new:
        parts.append(f"corrects the ZIP from {acc.get('billing_zip') or 'blank'} to {new['billing_zip']}")
    if "status" in new:
        parts.append(f"sets the status to {new['status']}")
    text = " and ".join(parts) or "updates the account"
    if "parent_id" in new:
        text += ". It can move directly, because it does not have both revenue and money owed"
    return text[0].upper() + text[1:] + "."


def checks(prop: dict) -> list[tuple[str, str]]:
    """How the website and the CRM record compare: (text, "yes" | "no" | "info")."""
    web, acc = prop["web_evidence"], prop["crm_before"]
    if not web or not acc:
        return []
    same_phone = norm_text(web["phone"]) == norm_text(acc.get("phone"))
    tests = [
        ("street", norm_street(web["street"]) == norm_street(acc.get("billing_street"))),
        ("city", web["city"].lower() == (acc.get("billing_city") or "").lower()),
        ("ZIP", web["zip"][:5] == (acc.get("billing_zip") or "")[:5]),
    ]
    found = [(f"Same {what}" if same else f"Different {what}", "yes" if same else "no") for what, same in tests]
    found.append(("Same phone", "yes") if same_phone else ("Different phone", "info"))
    alike = round(similarity(web["name"], acc["name"]) * 100)
    found.append(("Same name", "yes") if web["name"] == acc["name"] else (f"Names {alike}% alike", "yes" if alike >= 85 else "info"))
    return found


def has_match(prop: dict) -> str:
    """The confidence filter a proposal falls under."""
    return match_confidence(prop["web_evidence"], prop["crm_before"]) or NO_MATCH


def search_text(prop: dict) -> str:
    """Everything the search box looks through: both names, streets, cities, ZIPs and the account id."""
    web, acc = prop["web_evidence"] or {}, prop["crm_before"] or {}
    parts = [web.get(k) for k in ("name", "street", "city", "zip")]
    parts += [acc.get(k) for k in ("name", "billing_street", "billing_city", "billing_zip", "account_id")]
    return " ".join(p for p in parts if p).lower()
