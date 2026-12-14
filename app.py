import json
import os
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import pandas as pd
import requests
import streamlit as st
from fetch_data import API_BASE, BASE_URL, HEADERS, fetch_crm_accounts
from reconcile import (
    CRM_FILE,
    DECISIONS_FILE,
    PROPOSALS_FILE,
    WEB_FILE,
    build_proposals,
    generate_proposals,
    load_decisions,
    norm_street,
    refresh_snapshots,
)
from summary import (
    CONFIDENCE_LEVELS,
    ISSUE_TYPES,
    NO_MATCH,
    account_rows,
    checks,
    decision_rows,
    detail,
    find_open_issues,
    has_match,
    headline,
    issue_type,
    main_accounts,
    plain_summary,
    search_text,
    summarize,
)

st.set_page_config(page_title="Bellhaven CRM", page_icon=":material/fact_check:", layout="wide", initial_sidebar_state="expanded")
st.html(Path(__file__).with_name("styles.css"))


def save_decision(prop: dict, decision: str, detail: str = "", comment: str = ""):
    decisions = load_decisions()
    decisions[prop["proposal_id"]] = {
        "facility": headline(prop),
        "issue": issue_type(prop),
        "decision": decision,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "detail": detail,
        "comment": comment.strip(),
    }
    with open(DECISIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(decisions, f, indent=2)

def undo_rejection(proposal_id: str):
    """Put a rejected proposal back in the queue. A rejection never wrote to the CRM, so there is nothing to reverse there."""
    decisions = load_decisions()
    if decisions.get(proposal_id, {}).get("decision") != "rejected":
        return
    del decisions[proposal_id]
    with open(DECISIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(decisions, f, indent=2)
    with open(PROPOSALS_FILE, encoding="utf-8") as f:
        listed = {p["proposal_id"] for p in json.load(f)}
    if proposal_id not in listed:
        # A refresh after the rejection dropped it from the file, so build the list again from the saved data.
        with open(CRM_FILE, encoding="utf-8") as f:
            crm = json.load(f)
        with open(WEB_FILE, encoding="utf-8") as f:
            generate_proposals(crm, json.load(f))
    st.session_state.selected = proposal_id
    st.session_state.pop("result", None)


# If any of these changed since the proposal was built, the evidence on screen is out of date.
CHECKED_FIELDS = [
    "name", "parent_id", "status", "billing_zip", "lifetime_revenue", "outstanding_ar",
    "chow_current_account", "duplicate_of_account",
]


def api(method: str, path: str, body: dict | None = None) -> dict:
    r = requests.request(method, f"{API_BASE}{path}", headers=HEADERS, json=body, timeout=15)
    if not r.ok:
        raise RuntimeError(f"{method} {path} returned {r.status_code}: {r.text[:300]}")
    return r.json()


def check_still_current(prop: dict):
    """Read the live account before writing and stop if it no longer matches the evidence."""
    live = api("GET", f"/accounts/{prop['target_account_id']}")
    before = prop["crm_before"]
    changed = [f for f in CHECKED_FIELDS if (live.get(f) or "") != (before.get(f) or "")]
    if changed:
        raise RuntimeError(f"This account changed since the proposal was built ({', '.join(changed)}). Click Refresh and review it again.")


def create_or_reuse(payload: dict) -> tuple[str, bool]:
    """Create the account, unless an earlier attempt already did. Stops a retry making a second one."""
    for acc in fetch_crm_accounts():
        if (
            acc.get("parent_id") == payload["parent_id"]
            and acc.get("name") == payload["name"]
            and norm_street(acc.get("billing_street")) == norm_street(payload["billing_street"])
            and acc.get("status") == "Active"
        ):
            return acc["account_id"], True
    return api("POST", "/accounts", payload)["account_id"], False


def execute_proposal(prop: dict) -> str:
    action = prop["action_type"]
    if action == "POST_NEW_ACCOUNT":
        new_id, reused = create_or_reuse(prop["payload"])
        return f"{'Found existing' if reused else 'Created'} account {new_id}"

    check_still_current(prop)
    acc_id = prop["target_account_id"]

    if action in ("PATCH_ACCOUNT", "PATCH_DUPLICATE", "PATCH_DEPARTED", "PATCH_CHOW_LINK"):
        api("PATCH", f"/accounts/{acc_id}", prop["payload"])
        return f"Updated account {acc_id}"

    if action == "CHOW_SPLIT":
        new_id, reused = create_or_reuse(prop["new_account_payload"])
        api("PATCH", f"/accounts/{acc_id}", {"chow_current_account": new_id})
        return f"{'Reused' if reused else 'Created'} new account {new_id} and linked old account {acc_id} via chow_current_account"

    raise ValueError(f"Unknown action type: {action}")


def proposed_write(prop: dict) -> dict:
    """Show every write the Approve button will make."""
    if prop["action_type"] == "CHOW_SPLIT":
        return {
            "1. create new account": prop["new_account_payload"],
            "2. update old account": {"chow_current_account": "<id of the new account>"},
        }
    return prop["payload"]


@st.cache_data(max_entries=4, show_spinner=False)
def load_snapshot(versions: tuple) -> tuple[list[dict], list[dict], list[dict], dict]:
    """versions holds the file times, so the cache is dropped whenever the data is refreshed."""
    with open(CRM_FILE, encoding="utf-8") as f:
        crm = json.load(f)
    with open(WEB_FILE, encoding="utf-8") as f:
        web = json.load(f)
    issues = build_proposals(crm, web, decisions={})
    return crm, web, issues, main_accounts(crm, web, issues)


@st.cache_data(ttl=300, max_entries=1, show_spinner=False)
def crm_is_reachable() -> bool:
    """A read of one account, so "Connected" is only shown when it is true."""
    try:
        return requests.get(f"{API_BASE}/accounts", headers=HEADERS, params={"page": 1, "page_size": 1}, timeout=5).ok
    except requests.RequestException:
        return False


def last_refreshed() -> str:
    return f"{datetime.fromtimestamp(os.path.getmtime(CRM_FILE)):%b %d, %Y %I:%M %p}" if os.path.exists(CRM_FILE) else "never"


def icon(name: str) -> str:
    return f'<span class="ico" aria-hidden="true" translate="no">{name}</span>'


def refresh_data():
    """Read the website and the CRM again. Past decisions are kept and nothing is written to the CRM."""
    try:
        with st.spinner("Reading the website and the CRM..."):
            crm, web = refresh_snapshots()
            generate_proposals(crm, web)
    except Exception as e:
        st.error(f"The refresh did not finish. {e}")
        return
    crm_is_reachable.clear()
    st.session_state.pop("result", None)
    st.rerun()


# ---------- Header and number tiles ----------

# key, number, label, icon, what the list shows, hover text
TILES = [
    ("crm", "crm_records", "CRM Records", "database", "CRM records", "Every account in the CRM sandbox, including other companies."),
    ("web", "locations", "Website Locations", "language", "Website locations", "Communities listed on the Bellhaven website."),
    ("matched", "matched", "Matched", "check_circle", "Matched to CRM", "Website locations that already have a CRM account. The rest need a new one."),
    ("correct", "correct", "Correct in CRM", "check_circle", "Correct in CRM", "Website locations whose main CRM account needs no change."),
    ("pending", "pending", "Pending Review", "schedule", "Pending", "Proposals that still need your decision."),
    ("rejected", "rejected", "Rejected", "cancel", "Rejected", "Proposals you rejected. Nothing was changed for these."),
]


def choose_view(view: str | None):
    """Show one tile's accounts, or close the list when the tile is clicked again."""
    st.session_state.view = None if st.session_state.get("view") == view else view


def show_header(title: str, subtitle: str):
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute", key="page_header"):
        st.html(f'<div class="page-title"><h1>{escape(title)}</h1><p>{escape(subtitle)}</p></div>', width="content")
        with st.container(horizontal=True, vertical_alignment="center", width="content"):
            st.html(f'<div class="refreshed">{icon("calendar_month")}Last refreshed: {last_refreshed()}</div>', width="content")
            with st.popover("", icon=":material/settings:", help="Data options", key="settings"):
                clicked = st.button("Refresh data", icon=":material/refresh:", key="refresh_top", width="stretch")
                st.caption("Reads the website and the CRM again and keeps your decisions. The CRM changes only when you approve a proposal.")
    if clicked:
        refresh_data()


def show_tiles(s: dict):
    with st.grid(6, min_column_width=90, gap="xsmall"):
        for key, number, label, icon_name, view, help_text in TILES:
            with st.container(key=f"tile_{key}", gap=None, height="stretch"):
                st.html(
                    f'<div class="tile">{icon(icon_name)}<div><div class="num">{s[number]}</div>'
                    f'<div class="lbl">{label}</div></div></div>'
                )
                st.button(f"Show list: {label}", key=f"view_{key}", on_click=choose_view, args=(view,), help=f"{help_text} Click to see the list.")


def show_accounts(view: str, rows: list[dict]):
    with st.container(border=True, key="account_list"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.subheader(f"{view}: {len(rows)} {'record' if len(rows) == 1 else 'records'}", anchor=False, width="content")
            st.button("Close list", icon=":material/close:", key="close_list", on_click=choose_view, args=(None,))
        if not rows:
            st.caption("Nothing here right now.")
            return
        st.dataframe(
            pd.DataFrame(rows), hide_index=True, key=f"accounts_{view}", height=min(38 + 35 * len(rows), 320),
            column_config={
                "Facility": st.column_config.TextColumn(pinned=True),
                "Lifetime revenue": st.column_config.NumberColumn(format="dollar"),
                "Outstanding AR": st.column_config.NumberColumn(format="dollar"),
                "When": st.column_config.DatetimeColumn(format="MMM D, h:mm A"),
            },
            alt=f"{len(rows)} accounts behind the {view} number",
        )


# ---------- Review queue ----------

def go_to(proposal_id: str | None):
    """Open a proposal from Prev, Next or Next proposal. None opens the first one that matches the filters."""
    st.session_state.selected = proposal_id
    st.session_state.pop("result", None)


def close_result():
    """Changing a filter moves on from the last decision's message, so the filters always have a visible effect."""
    st.session_state.pop("result", None)

def confidence_text(prop: dict) -> str:
    level = has_match(prop)
    return issue_type(prop) if level == NO_MATCH else f"{issue_type(prop)} • {level} confidence"


def show_filters(pending: list[dict]) -> tuple[dict | None, dict]:
    """One line of filters. Returns the proposal to show, and what Prev and Next open."""
    with st.container(horizontal=True, vertical_alignment="center", gap="small", key="filter_bar"):
        term = st.text_input(
            "Search", placeholder="Search facility or ZIP...", type="search", live="300ms", icon=":material/search:",
            key="search", label_visibility="collapsed", on_change=close_result,
        )
        kind = st.selectbox("Issue", ["All issues", *ISSUE_TYPES], key="issue", label_visibility="collapsed", width=250, on_change=close_result)
        levels = ["All", *CONFIDENCE_LEVELS]
        level_counts = {level: sum(level in ("All", has_match(p)) for p in pending) for level in levels}
        level = st.segmented_control(
            "Match confidence", levels, default="All", required=True, key="confidence", label_visibility="collapsed", width="content",
            format_func=lambda v: f"{v} ({level_counts[v]})", on_change=close_result,
            help="How sure the match is. High: same street and name. Medium: same street, different name. Low: street differs. "
            "All also includes facilities with nothing to match, such as new accounts.",
        )
    shown = [
        p for p in pending
        if level in ("All", has_match(p)) and kind in ("All issues", issue_type(p)) and (term or "").strip().lower() in search_text(p)
    ]
    if not shown:
        return None, {}
    at = next((i for i, p in enumerate(shown) if p["proposal_id"] == st.session_state.get("selected")), 0)
    before, after = (shown[i]["proposal_id"] if 0 <= i < len(shown) else None for i in (at - 1, at + 1))
    return shown[at], {"prev": before, "next": after, "position": f"{at + 1} of {len(shown)}"}

# ---------- Detail panel ----------

def table_card(title: str, icon_name: str, rows_html: str, style: str = "") -> str:
    return f'<div class="card {style}"><h3>{icon(icon_name)}{title}</h3>{rows_html}</div>'


def was(old: str | None) -> str:
    return f'<span class="was">Now in CRM: {escape(str(old))}</span>' if old is not None else ""


def show_result(result: dict):
    """What happened to the last decision. The next proposal opens only on a click, so a double click cannot approve it."""
    color, icon_name = ("green", "check_circle") if result["decision"] == "Approved" else ("red", "cancel")
    st.html(f'<div class="detail-head"><h2>{escape(result["facility"])}</h2><span class="pill {color}">{result["decision"]}</span></div>')
    st.html(f'<div class="result {color}">{icon(icon_name)}<div>{escape(result["message"])}</div></div>')
    with st.container(horizontal=True):
        st.button("Next proposal", icon=":material/arrow_forward:", key="next_proposal", type="primary", on_click=go_to, args=(result["next"],))
        if result["decision"] == "Rejected":
            st.button("Undo reject", icon=":material/undo:", key="undo_reject", on_click=undo_rejection, args=(result["id"],))


def show_detail(prop: dict, data: dict, steps: dict):
    names = data["names"]
    pid, info = prop["proposal_id"], detail(prop, data["accounts"])
    with st.container(horizontal=True, vertical_alignment="top", wrap=False, gap="small", key="detail_nav"):
        st.button("Prev", icon=":material/chevron_left:", key="prev", on_click=go_to, args=(steps["prev"],), disabled=not steps["prev"])
        st.html(
            f'<div class="detail-head"><h2>{escape(headline(prop))}</h2>'
            f'<span class="pill gray">{escape(confidence_text(prop))}</span><span class="showing">{steps["position"]}</span></div>'
        )
        st.button(
            "Next", icon=":material/chevron_right:", icon_position="right", key="next", on_click=go_to, args=(steps["next"],),
            disabled=not steps["next"],
        )
    # What approving does comes first, then how well the two records agree.
    url = (prop["web_evidence"] or {}).get("url")
    same_facility = sum(p is not prop and url is not None and (p["web_evidence"] or {}).get("url") == url for p in data["pending"])
    related = f'<p class="related">This facility has {same_facility} more pending {"proposal" if same_facility == 1 else "proposals"}. Search its name to see them together.</p>' if same_facility else ""
    marks = {"yes": "check", "no": "close", "info": "info"}
    chips = "".join(f'<span class="check {kind}">{icon(marks[kind])}{escape(text)}</span>' for text, kind in checks(prop))
    st.html(
        f'<div class="info">{icon("info")}<div><p><strong>If you approve:</strong> {escape(plain_summary(prop, names))}</p>{related}</div></div>'
        + (f'<div class="checks"><span class="showing">Website and CRM:</span>{chips}</div>' if chips else "")
    )

    # The same field sits on one line in all three columns, so the records can be compared straight across.
    new_record = prop["action_type"] in ("POST_NEW_ACCOUNT", "CHOW_SPLIT")
    now_empty = "Not in the CRM" if prop["crm_before"] is None else "Blank"

    def cell(value: tuple[str, str], empty: str, style: str = "") -> str:
        text, small = value
        body = escape(text) if text else f'<span class="none">{empty}</span>'
        return f'<td class="{style}">{body}' + (f'<span class="id">{escape(small)}</span>' if small else "") + "</td>"

    body = "".join(
        f'<tr><th scope="row">{label}</th>{cell(site, "–" if prop["web_evidence"] else "Not listed")}'
        f'{cell(now, now_empty, "now")}{cell(then, "Blank", "change" if changed else "")}</tr>'
        for label, site, now, then, changed in info["rows"]
    )
    source = f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">Open the website page</a>' if url and url.startswith(BASE_URL) else ""
    now_small = "Old account, kept" if prop["action_type"] == "CHOW_SPLIT" else "No account yet" if prop["crm_before"] is None else "Before any change"
    then_small = "New account" if new_record else "Changes are highlighted"
    st.html(
        '<div class="card compare"><table><thead><tr><th scope="col">Field</th>'
        f'<th scope="col">{icon("language")}Website<small>{source or "Not on the website"}</small></th>'
        f'<th scope="col">{icon("database")}Current CRM<small>{now_small}</small></th>'
        f'<th scope="col">{icon("task_alt")}After Approval<small>{then_small}</small></th></tr></thead><tbody>{body}</tbody></table></div>'
    )

    if info["accounts"]:
        heads = ("Account", "Name", "Parent Company", "Status", "Revenue", "AR")
        st.html(table_card(
            "Accounts Involved After Approval", "bar_chart",
            "<table><tr>" + "".join(f'<th scope="col">{h}</th>' for h in heads) + "</tr>" + "".join(
                f'<tr><td>{escape(label)}</td><td>{escape(name)}<span class="id">{escape(acc_id)}</span></td><td>{escape(parent)}</td>'
                f"<td><strong>{escape(status)}</strong>{was(old)}</td><td><strong>{revenue}</strong></td><td><strong>{owed}</strong></td></tr>"
                for label, name, parent, status, old, revenue, owed, acc_id in info["accounts"]
            ) + "</table>",
            "light",
        ))

    with st.expander("View Full Record / API Payload", key="full_record"):
        write_tab, crm_tab, site_tab, why_tab = st.tabs(["Proposed API write", "Current CRM record", "Website", "Matching details"])
        write_tab.json(proposed_write(prop))
        crm_tab.json(prop["crm_before"] or {"info": "No existing CRM record"})
        site_tab.json(prop["web_evidence"] or {"info": "Not present on website"})
        why_tab.markdown("\n".join(f"- {r}" for r in prop["reasons"]).replace("$", "\\$"))

    # The buttons keep their full width and move below the comment box when there is no room beside it.
    with st.container(horizontal=True, vertical_alignment="center", key="decision_bar"):
        comment = st.text_input(
            "Reviewer comment", placeholder="Add a comment (optional)", max_chars=500, key=f"comment_{pid}", label_visibility="collapsed",
        )
        approve = st.button("Approve & Write to CRM", icon=":material/check:", key=f"app_{pid}", type="primary")
        reject = st.button("Reject", icon=":material/close:", key=f"rej_{pid}")
    if approve:
        try:
            msg = execute_proposal(prop)
            save_decision(prop, "approved", msg, comment)
        except Exception as e:
            st.error(f"Nothing was marked as approved. {e}")
        else:
            st.session_state.result = {"id": pid, "facility": headline(prop), "decision": "Approved", "message": msg, "next": steps["next"]}
            st.rerun()
    if reject:
        save_decision(prop, "rejected", "Rejected by reviewer", comment)
        st.session_state.result = {
            "id": pid, "facility": headline(prop), "decision": "Rejected", "message": "Rejected. Nothing was changed in the CRM.",
            "next": steps["next"],
        }
        st.rerun()


def decision_table(rows: list[dict], key: str):
    if not rows:
        st.caption("No decisions yet. Every approval and rejection is listed here, and decided items are not proposed again.")
        return
    st.dataframe(
        pd.DataFrame(rows), hide_index=True, key=key,
        column_config={"When": st.column_config.DatetimeColumn(format="MMM D, h:mm A"), "Comment": st.column_config.TextColumn(width="medium")},
        alt=f"{len(rows)} logged decisions, newest first",
    )


def show_review(data: dict, title: bool = False):
    with st.container(border=True, key="detail_panel"):
        with st.container(gap=None, key="queue_head"):
            if title:
                st.html(f'<div class="queue-title"><h2>Review Queue</h2><span class="pill orange">{len(data["pending"])} Pending</span></div>')
            prop, steps = show_filters(data["pending"]) if data["pending"] else (None, {})
        if "result" in st.session_state:
            show_result(st.session_state.result)
        elif prop:
            show_detail(prop, data, steps)
        elif data["pending"]:
            st.info("No proposals match. Clear the search or the filters.", icon=":material/filter_alt_off:")
        else:
            st.success("All proposals have been reviewed. Check the CRM browser to confirm the changes.", icon=":material/check_circle:")

# ---------- Pages ----------

def load_data() -> dict:
    if not all(os.path.exists(f) for f in (PROPOSALS_FILE, CRM_FILE, WEB_FILE)):
        st.warning("No data yet. Use the refresh button to read the website and the CRM.")
        st.stop()
    with open(PROPOSALS_FILE, encoding="utf-8") as f:
        proposals = json.load(f)
    decisions = load_decisions()
    crm, web, issues, main = load_snapshot((os.path.getmtime(CRM_FILE), os.path.getmtime(WEB_FILE)))
    return {
        "crm": crm, "web": web, "issues": issues, "main": main, "decisions": decisions,
        "pending": [p for p in proposals if p["proposal_id"] not in decisions],
        "names": {a["account_id"]: a["name"] for a in crm},
        "accounts": {a["account_id"]: a for a in crm},
    }


def overview():
    show_header("Bellhaven CRM", "Data Quality & Approval Center")
    data = load_data()
    show_tiles(summarize(data["crm"], data["web"], data["issues"], data["pending"], data["decisions"]))
    view = st.session_state.get("view")
    if view == "Rejected":
        show_accounts(view, decision_rows(data["decisions"], "rejected"))
    elif view:
        open_issues = find_open_issues(data["issues"], data["decisions"])
        show_accounts(view, account_rows(view, data["crm"], data["web"], data["main"], open_issues, data["pending"]))
    show_review(data, title=True)  # The Review Queue page already has this title at the top.


def review_queue():
    show_header("Review Queue", "Check each proposal, then approve or reject it")
    show_review(load_data())


def decision_history():
    show_header("Decision History", "Every approval and rejection, newest first")
    decisions = load_data()["decisions"]
    counts = {v: len(decision_rows(decisions, None if v == "All" else v.lower())) for v in ("All", "Approved", "Rejected")}
    chosen = st.segmented_control(
        "Decision", list(counts), default="All", required=True, key="history_filter", label_visibility="collapsed",
        format_func=lambda v: f"{v} ({counts[v]})",
    )
    decision_table(decision_rows(decisions, None if chosen == "All" else chosen.lower()), "history_full")

    rejected = [pid for pid, d in decisions.items() if d["decision"] == "rejected"]
    if rejected:
        with st.container(horizontal=True, vertical_alignment="bottom", key="restore"):
            chosen_id = st.selectbox(
                "Put a rejected proposal back in the queue", rejected, key="restore_id", width=420,
                format_func=lambda pid: f"{decisions[pid].get('facility', pid)} ({decisions[pid].get('issue', '')})",
            )
            st.button("Put back", icon=":material/undo:", key="restore_go", on_click=undo_rejection, args=(chosen_id,))


LOGO = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="168" height="36" viewBox="0 0 168 36" role="img" aria-label="Bellhaven">'
    '<path d="M22 3C10 8 3 16 5 31C17 29 24 18 22 3Z" fill="#FFFFFF"/><path d="M27 10C28 22 21 31 9 33C20 35 31 26 27 10Z" fill="#7FD1A8"/>'
    '<text x="38" y="26" font-family="Segoe UI, Arial, sans-serif" font-size="23" font-weight="600" fill="#FFFFFF">Bellhaven</text></svg>'
)

st.logo(LOGO, size="large")
current_page = st.navigation([
    st.Page(overview, title="Overview", icon=":material/home:", default=True, help="Key numbers, the review queue and the selected proposal."),
    st.Page(review_queue, title="Review Queue", icon=":material/format_list_bulleted:", help="Only the proposals waiting for a decision."),
    st.Page(decision_history, title="Decision History", icon=":material/history:", help="Everything approved or rejected so far, with comments."),
])
with st.sidebar:
    connected = crm_is_reachable()
    st.html(
        f'<div class="side-status"><span class="dot" style="background:{"#5BD47A" if connected else "#F2A33A"}"></span>'
        f'{"Connected" if connected else "CRM not reachable"}</div>'
    )
current_page.run()
