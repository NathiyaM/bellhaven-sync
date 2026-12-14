# Bellhaven CRM reconciliation

Compares the Bellhaven Senior Living website with the CRM, proposes corrections, and lets a reviewer approve or reject each one. Nothing is written to the CRM without approval.

The short version of the approach is in [WRITEUP.md](WRITEUP.md).

## Run it

Needs Python 3.12 and your own CRM token.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Create a file named `.env` in this folder with one line. It is ignored by git.

```
BELLHAVEN_TOKEN=your-token-here
```

```powershell
.\.venv\Scripts\python.exe reconcile.py --refresh
.\.venv\Scripts\python.exe -m streamlit run app.py
```

The first command reads the website and CRM and builds the review queue. The second opens the review app at http://localhost:8501.

## Files

| File | What it does |
|---|---|
| `fetch_data.py` | Scrapes the website and reads CRM accounts |
| `reconcile.py` | Matches the two and builds the proposals |
| `app.py`, `summary.py`, `styles.css` | The review app. Only `app.py` writes to the CRM, after approval |
| `export_excel.py` | Puts the same findings in `bellhaven_data_review.xlsx` |
| `proposals.json` | The current queue |
| `decisions.json` | What was approved or rejected. Created by the first decision |
| `.github/workflows/daily-reconcile.yml` | The daily schedule |

## How matching works

Each website location is scored against every CRM facility. A total of 0.65 or more is a match.

| Evidence | Points |
|---|---|
| Same street, after normalizing words such as "Northwest" and "NW" | 0.55 |
| Same phone | 0.30 |
| Similar name (65% or more) | up to 0.25 |
| Same city and state | 0.20 |
| Same ZIP | 0.10 |

Street counts most because a facility keeps its address when it is sold and renamed. Phone helps when the CRM holds a PO Box, as with Ashtabula.

## What gets proposed

| Finding | Proposed change |
|---|---|
| On the website, not in the CRM | Create an account under Bellhaven |
| Old name or wrong ZIP | Correct it |
| Wrong parent, without both revenue and money owed | Move the account to Bellhaven |
| Wrong parent, with revenue and money owed | Billing rule (CHOW), below |
| Several accounts for one facility | Keep one. Set the others to Inactive with `duplicate_of_account` |
| Under Bellhaven, not on the website | Needs Review, unless a new owner's account exists |

**Billing rule (CHOW).** When `lifetime_revenue` and `outstanding_ar` are both above zero, the old account keeps its parent. The app creates a new account under the correct parent and sets only `chow_current_account` on the old one.

**Choosing which duplicate to keep.** In order: has revenue, has money owed, is active, is already under Bellhaven, matches the website best, then account ID so every run gives the same answer.

## Judgement calls

- **Sandusky:** not on the Bellhaven website, and Millstone Health Partners has an active account at the same address. It has $130,000 in revenue and $5,200 owed, so the old account is only linked to the Millstone one. No new account is needed.
- **Alliance and Coldwater:** not on the website, with no sign of a sale or closure, so the app proposes Needs Review with a note, not Inactive. Coldwater was approved. Alliance was rejected because there was not enough data to confirm whether it was sold or closed, so it stays Active until someone verifies it.
- **Kettering:** three active accounts at one address, none under Bellhaven and none with revenue. They tie on every rule, so the account ID decides. The kept account is renamed and moved to Bellhaven.
- **Care types:** a CRM account holds one care type. Extra ones from the website go in the note when the account is being changed anyway (Findlay). Erie needs no other change, so its extra care type is not recorded.
- **Ashtabula:** the CRM has a PO Box and the website has a street address. The phone, city and name match, so it counts as correct and the PO Box is kept.
- **Union Square:** the CRM has a "Union Square Senior Living" in the same city, but its street, phone and owner are different. It is treated as another facility, so a new account is proposed.

**Review result:** 27 proposals approved and 1 rejected (Alliance). Every decision is in `decisions.json`.

## Safe to run every day

- Every proposal has a fixed ID built from the account and the change. Decided IDs are never proposed again.
- If the CRM already has the right values, nothing is proposed. In a simulation, a second run after approving all 28 gave 0 proposals, and so did a second run after rejecting all 28.
- Before updating an account, the app reads it again and stops if it changed since the proposal was built.
- Retrying a failed approval reuses an account that was already created instead of adding a second one.
- If the scraper finds fewer than 25 communities or cannot read a page, the run stops, so missing pages are not mistaken for closed facilities.

**Schedule.** The workflow is set for 13:00 UTC (5 AM PST, 6 AM during daylight time). It only reads from the CRM and updates the queue. To turn it on, add a repository secret named `BELLHAVEN_TOKEN`.

## Known gaps

- **Phone numbers:** 17 of the 31 matched facilities have a different phone on the website. The app shows this but does not propose a change, because it is not clear which number is right.
- **Decisions are a local file:** `decisions.json` must be committed after each review so the daily job knows what was decided. With several reviewers, this should be a database.
- **No editing:** a reviewer can approve or reject, but not change a value first.
- **No automated tests in this repository.**

## What I'd build next

1. A way to confirm the right phone number when the website and CRM differ.
2. Batch approve and reject: select several proposals, or a whole group such as all name fixes, and decide them at once. Each account would still be checked before it is written.
3. Editing a value before approving.
4. A shared database for decisions.
5. Automated tests.
