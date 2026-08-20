# Data Issues Report

Auto-generated during ingestion. Each issue documents what was found,
where, how many rows affected, what action was taken, and why.

---

## Issue 1: Abbreviated name duplicate: "R. Verma" and "Rohit Verma" are the same person (id...

| Field | Detail |
|-------|--------|
| **What** | Abbreviated name duplicate: "R. Verma" and "Rohit Verma" are the same person (identical email, phone, city, skills, CTC, experience) |
| **Where** | source1_naukri_applicants.csv rows 25 (R. Verma) and 30 (Rohit Verma) |
| **Rows affected** | 2 |
| **Action** | Merged into single person "Rohit Verma" (kept longer canonical name) |
| **Why** | Same email (rohit.verma13@mailtest.example.org) + same phone (9000000294) proves identity. Matching on email caught this without special logic. |

## Issue 2: Repeated header row ("Name,Phone Number,...") appearing mid-file as data

| Field | Detail |
|-------|--------|
| **What** | Repeated header row ("Name,Phone Number,...") appearing mid-file as data |
| **Where** | source3_cbnexus_contacts.csv row 16 (second occurrence of header) |
| **Rows affected** | 1 |
| **Action** | Skipped — detected by checking if row matches header values |
| **Why** | Two file batches were concatenated; header row is not a person record |

## Issue 3: Blank row with only commas (,,,,,)

| Field | Detail |
|-------|--------|
| **What** | Blank row with only commas (,,,,,) |
| **Where** | source2_gig_workers.csv row 12 |
| **Rows affected** | 1 |
| **Action** | Dropped — not a real person record |
| **Why** | All fields empty; would create a null person with no identity |

## Issue 4: Corrupted/shifted row: "react, javascript, mysql",ISHA.CHOPRA95@... — skill_tags...

| Field | Detail |
|-------|--------|
| **What** | Corrupted/shifted row: "react, javascript, mysql",ISHA.CHOPRA95@... — skill_tags leaked into email column |
| **Where** | source2_gig_workers.csv row 20 |
| **Rows affected** | 1 |
| **Action** | Dropped — duplicate of legitimate Isha Chopra row (row 7) with shifted columns |
| **Why** | The @ symbol is absent from the email field (first column contains comma-separated skills). Detectable by checking if email field contains @; if not, skip. |

## Issue 5: Nikhil Chopra appears twice in source1 with near-decoy emails: nikhil.chopra70@e...

| Field | Detail |
|-------|--------|
| **What** | Nikhil Chopra appears twice in source1 with near-decoy emails: nikhil.chopra70@example.com and alt.nikhil.chopra70@example.com, identical phone (09000000103) and other fields |
| **Where** | source1_naukri_applicants.csv rows 26 and 36 |
| **Rows affected** | 2 |
| **Action** | Merged into single person; canonical email = nikhil.chopra70@example.com (without alt. prefix) |
| **Why** | Same phone → same person. Kept the email without the "alt." prefix as it appears to be the primary account. Merged skills from both rows. |

## Issue 6: Name-collision trap: two different "Arjun Mehta" records with different phones (...

| Field | Detail |
|-------|--------|
| **What** | Name-collision trap: two different "Arjun Mehta" records with different phones (...131 vs ...272) and different emails |
| **Where** | source1 row 20 (arjun.mehta9@example.in, ...131) and source3 row 30 (phone ...272) |
| **Rows affected** | 2 |
| **Action** | Kept as 2 separate people — phone is different |
| **Why** | Same name ≠ same person. Normalized phone (...131 vs ...272) proves they are different individuals. Matching on phone correctly keeps them separate. |

## Issue 7: Name-collision trap: two different "Deepak Nair" records — deepak.nair44@example...

| Field | Detail |
|-------|--------|
| **What** | Name-collision trap: two different "Deepak Nair" records — deepak.nair44@example.com (Bengaluru, all 3 sources) vs deepak.nair57@example.in (New Delhi, source2 only) |
| **Where** | source1, source2, source3 (deepak.nair44) vs source2 row 32 (deepak.nair57) |
| **Rows affected** | 2 |
| **Action** | Kept as 2 separate people — different emails, no phone overlap |
| **Why** | Different emails, different cities. deepak.nair57 has no phone match to deepak.nair44 in any source. |

## Issue 8: Gurgaon/GURGAON/gurugram city name variants

| Field | Detail |
|-------|--------|
| **What** | Gurgaon/GURGAON/gurugram city name variants |
| **Where** | source1, source2, source3 — multiple rows |
| **Rows affected** | 8+ |
| **Action** | Normalized all to "Gurugram" |
| **Why** | Same city, different spellings. Gurugram is the official name. |

## Issue 9: Delhi/New Delhi/Delhi NCR treated as same city

| Field | Detail |
|-------|--------|
| **What** | Delhi/New Delhi/Delhi NCR treated as same city |
| **Where** | source1, source2, source3 — multiple rows |
| **Rows affected** | 10+ |
| **Action** | Normalized all to "Delhi" |
| **Why** | Judgment call: they all refer to the same metro area for matching purposes. Canonical value is "Delhi" (shortest unambiguous form). |

## Issue 10: Inconsistent CTC units: some absolute ₹ (417964), some LPA (4.2, 8.3, 11.2)

| Field | Detail |
|-------|--------|
| **What** | Inconsistent CTC units: some absolute ₹ (417964), some LPA (4.2, 8.3, 11.2) |
| **Where** | source1_naukri_applicants.csv — ~15 rows with LPA values |
| **Rows affected** | 15+ |
| **Action** | Converted all to LPA: values < 100 treated as LPA, values ≥ 100 treated as absolute ₹ / 100000 |
| **Why** | Threshold of 100 is safe: no real CTC would be ₹4-12 absolute, and no LPA would be >100 for junior roles |

## Issue 11: Inconsistent rate units: mixes /hr and k/month

| Field | Detail |
|-------|--------|
| **What** | Inconsistent rate units: mixes /hr and k/month |
| **Where** | source2_gig_workers.csv — 10+ rows with k/month format |
| **Rows affected** | 10+ |
| **Action** | Normalized all to hourly INR: k/month values ÷ 160 |
| **Why** | 160 hours = standard 4-week month of 40hr weeks. Unified unit enables comparison. |

## Issue 12: Phone format chaos: +91, leading 0, dashes, spaces all present

| Field | Detail |
|-------|--------|
| **What** | Phone format chaos: +91, leading 0, dashes, spaces all present |
| **Where** | All three source files |
| **Rows affected** | 30+ |
| **Action** | Stripped all non-digit chars, removed leading 91 country code, kept last 10 digits |
| **Why** | Standard normalization — +91-9000000131, 09000000131, 9000000131 all become 9000000131 |

## Issue 13: Skill tag casing/format inconsistency: n8n/N8N, REST APIs/rest apis, Web Scrapin...

| Field | Detail |
|-------|--------|
| **What** | Skill tag casing/format inconsistency: n8n/N8N, REST APIs/rest apis, Web Scraping/web scraping |
| **Where** | All three source files |
| **Rows affected** | all rows with skills |
| **Action** | Lowercased for matching, title-cased for display with canonical skill names |
| **Why** | Same skill stored as different strings would fragment the skill vocabulary |

## Issue 14: ALL CAPS names and emails in source2 and source3

| Field | Detail |
|-------|--------|
| **What** | ALL CAPS names and emails in source2 and source3 |
| **Where** | source2_gig_workers.csv (IS🅰.CHOPRA95@..., VARUN.SAXENA21@...) and source3 (RITU SHARMA, SAHIL MALHOTRA, etc.) |
| **Rows affected** | 15+ |
| **Action** | Lowercased emails for matching, title-cased names for display |
| **Why** | Case-insensitive matching on emails; title-case for human readability |
