MATCHING APPROACH

The scraper reads all 35 communities. Each one is scored against every CRM facility on street, city and state, ZIP, phone and name. Street counts most, because names change when a facility is sold. Addresses are normalized first, so "Northwest" matches "NW". This gave 28 proposals: 4 new accounts, 8 name or ZIP fixes, 4 parent moves, 7 duplicates, 3 billing rule (CHOW) cases and 2 accounts to look into.

Billing rule: Marietta and Tiffin have revenue and money owed, so the old account keeps its parent, a new one is created under Bellhaven, and chow_current_account links them. Sandusky also has both, but it is no longer on the Bellhaven website and another company already has an active account at the same address, so I only add the link.

Judgement calls: Alliance and Coldwater are not on the website, but nothing shows they were sold or closed, so the app proposed Needs Review, not Inactive. I approved that for Coldwater and rejected it for Alliance. Kettering has three accounts and no clear winner. I keep one, move it to Bellhaven and mark the other two as duplicates.

Result: I approved 27 proposals and rejected 1. I rejected Alliance because I did not have enough data to confirm whether it was sold or closed, so it stays Active until someone verifies it.

HOW I USED AI TOOLS

I used Gemini for the first version, and Claude to review it, fix it and build the dashboard. Checking the output mattered. My spreadsheet said Willow Creek and Dayton had the wrong parent when they did not. The code had picked a facility, Bellhaven Meadows of Findlay, as the parent company. Fixing that and the address matching cut "wrong parent" from 22 to 4.

WHAT I'D BUILD NEXT

1. Phone numbers: 17 of the 31 matched facilities show a different phone on the website. The app flags this but does not change it, so I would add a way to confirm the right number.
2. Batch approve and reject: let reviewers select several proposals, or a whole group such as all name fixes, and decide them at once. Each account would still be checked before it is written.
3. Let reviewers edit a value before approving.
4. Store decisions in a shared database instead of a local file.
5. Add automated tests.
