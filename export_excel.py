import json
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from reconcile import (
    CRM_FILE,
    WEB_FILE,
    build_proposals,
    facility_accounts_filter,
    find_bellhaven_parent,
    score_match,
)

with open(CRM_FILE, encoding="utf-8") as f:
    crm = json.load(f)
with open(WEB_FILE, encoding="utf-8") as f:
    web = json.load(f)

parent = find_bellhaven_parent(crm)
parent_id = parent["account_id"]
facilities = facility_accounts_filter(crm, parent_id)

wb = openpyxl.Workbook()

ws_sbs = wb.active
ws_sbs.title = "Side_by_Side"
ws_sbs.append([
    "Comparison Status",
    "Web Community Name",
    "CRM Account Name",
    "Web Street",
    "CRM Street",
    "Web City/State/Zip",
    "CRM City/State/Zip",
    "Web Care Offerings",
    "CRM Care Type",
    "CRM Parent Name",
    "CRM Parent ID",
    "CRM Status",
    "Lifetime Revenue",
    "Outstanding AR",
    "CRM Account ID",
])

# Labels come from the same logic as the review app, so the two always agree.
# Decisions are ignored here because the sheet shows the current state of the CRM.
by_id = {a["account_id"]: a for a in crm}
by_account = {}
created = set()
for p in build_proposals(crm, web, decisions={}):
    if p["action_type"] == "POST_NEW_ACCOUNT":
        created.add(p["web_evidence"]["url"])
    else:
        by_account[p["target_account_id"]] = p


def place(city, state, zip_code):
    return f"{city or ''}, {state or ''} {zip_code or ''}".strip(", ")


def add_row(status, w, a):
    w, a = w or {}, a or {}
    ws_sbs.append([
        status,
        w.get("name", ""),
        a.get("name", ""),
        w.get("street", ""),
        a.get("billing_street", ""),
        place(w.get("city"), w.get("state"), w.get("zip")),
        place(a.get("billing_city"), a.get("billing_state"), a.get("billing_zip")),
        ", ".join(w.get("care_offerings") or []),
        a.get("care_type", ""),
        a.get("parent_name", ""),
        a.get("parent_id", ""),
        a.get("status", ""),
        a.get("lifetime_revenue", ""),
        a.get("outstanding_ar", ""),
        a.get("account_id", ""),
    ])


def label(p):
    if p is None:
        return "ALIGNED"
    if p["action_type"] == "CHOW_SPLIT":
        return "CHOW SPLIT NEEDED (Rev>0 & AR>0)"
    parts = []
    if "parent_id" in p["payload"]:
        parts.append("WRONG PARENT (Re-parent)")
    if "name" in p["payload"]:
        parts.append("NAME MISMATCH")
    if "billing_zip" in p["payload"]:
        parts.append("ZIP MISMATCH")
    if "status" in p["payload"]:
        parts.append(f"CRM STATUS: {p['crm_before'].get('status')}")
    return " + ".join(parts)


for w in web:
    if w["url"] in created:
        add_row("MISSING IN CRM", w, None)
        continue
    matches = []
    for a in facilities:
        sc, _ = score_match(w, a)
        if sc >= 0.65:
            matches.append((sc, a))
    dups = [a for _, a in matches if a.get("duplicate_of_account") or by_account.get(a["account_id"], {}).get("action_type") == "PATCH_DUPLICATE"]
    old_chow = [a for _, a in matches if a.get("chow_current_account")]
    survivors = [a for _, a in matches if a not in dups and a not in old_chow]
    for a in survivors:
        add_row(label(by_account.get(a["account_id"])), w, a)
    for a in dups:
        keep = a.get("duplicate_of_account") or by_account[a["account_id"]]["payload"]["duplicate_of_account"]
        add_row(f"DUPLICATE (of {by_id[keep]['name']}, {keep})", w, a)
    for a in old_chow:
        add_row("OLD CHOW ACCOUNT (Preserved)", w, a)

for acc_id, p in by_account.items():
    if p["action_type"] == "PATCH_CHOW_LINK":
        add_row(f"SOLD: CHOW LINK NEEDED (to {p['payload']['chow_current_account']})", None, by_id[acc_id])
    elif p["action_type"] == "PATCH_DEPARTED":
        add_row("UNLISTED ON WEBSITE (Needs Review)", None, by_id[acc_id])
ws_web = wb.create_sheet("Web_Communities_35")
ws_web.append(["name", "street", "city", "state", "zip", "phone", "care_offerings", "url"])
for w in web:
    ws_web.append([
        w.get("name", ""),
        w.get("street", ""),
        w.get("city", ""),
        w.get("state", ""),
        w.get("zip", ""),
        w.get("phone", ""),
        ", ".join(w.get("care_offerings") or []),
        w.get("url", ""),
    ])

ws_crm = wb.create_sheet("CRM_Accounts_121")
crm_headers = list(crm[0].keys())
ws_crm.append(crm_headers)
for a in crm:
    ws_crm.append([a.get(k, "") for k in crm_headers])

header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
header_font = Font(color="FFFFFF", bold=True)

for ws in [ws_sbs, ws_web, ws_crm]:
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center")
    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)

wb.save("bellhaven_data_review.xlsx")
print("Saved bellhaven_data_review.xlsx with 3 tabs.")
