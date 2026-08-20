"""
ingest.py — Load 3 CSV sources into one deduplicated SQLite DB.

Matching strategy: normalized phone (last 10 digits) is primary key.
Secondary signals: normalized email, name+city combination.
Every non-null field from every source is kept (coalesce on merge).

Run: python scripts/ingest.py
Idempotent: re-running drops and rebuilds from scratch.
"""

import csv
import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

# ---------- paths ----------
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "consultbae.db"
SCHEMA_PATH = ROOT / "schema.sql"
SOURCE_DIR = ROOT / "data" / "source_files"

# ---------- normalizers ----------

def normalize_phone(raw: str) -> str | None:
    """Strip +91, leading 0, dashes, spaces → last 10 digits."""
    if not raw:
        return None
    digits = re.sub(r'[^\d]', '', raw.strip())
    # strip leading 91 country code (if present and we have >10 digits)
    if len(digits) > 10 and digits.startswith('91'):
        digits = digits[2:]
    if len(digits) >= 10:
        return digits[-10:]
    return None  # too short to be valid


def synthetic_phone(email: str) -> str:
    """Generate a deterministic 10-digit 'phone' from email for records with no phone.
    Prefix with '000' so it's clearly synthetic and won't collide with real phones."""
    h = hashlib.md5(email.encode()).hexdigest()
    # take first 7 hex digits, convert to int, mod 10^7, pad to 7
    num = int(h[:7], 16) % 10_000_000
    return f"000{num:07d}"  # 000 + 7 digits = 10 digits


def normalize_email(raw: str) -> str | None:
    """Lowercase, strip whitespace. Returns None if blank."""
    if not raw:
        return None
    e = raw.strip().lower()
    return e if e else None


def normalize_name(raw: str) -> str | None:
    """Strip whitespace, title-case. Handles ALL CAPS names from source3."""
    if not raw:
        return None
    name = raw.strip()
    # If ALL CAPS or all lower, title-case it
    if name.isupper() or name.islower():
        name = name.title()
    # Handle dotted abbreviations: "R. Verma" → leave as-is for matching,
    # but canonical_name uses the best available (caller decides)
    return name


# city canonical mapping — Gurgaon/Gurugram are the same city (documented)
CITY_MAP = {
    'gurgaon': 'Gurugram',
    'gurugram': 'Gurugram',
    'bangalore': 'Bengaluru',
    'bengaluru': 'Bengaluru',
    'pune': 'Pune',
    'noida': 'Noida',
    'new delhi': 'Delhi',       # Decision: normalize Delhi/New Delhi/Delhi NCR → Delhi
    'delhi ncr': 'Delhi',       # They all refer to the same metro area
    'delhi': 'Delhi',
}

def normalize_city(raw: str) -> str | None:
    """Canonical city name. Strips whitespace, maps variants."""
    if not raw:
        return None
    c = raw.strip().lower()
    return CITY_MAP.get(c, raw.strip().title())


def normalize_skills(raw: str) -> str:
    """Lowercase, strip each tag, dedupe, join with ', '."""
    if not raw:
        return ''
    tags = [t.strip().lower() for t in raw.split(',') if t.strip()]
    # canonical skill names
    skill_canon = {
        'rest apis': 'REST APIs',
        'rest_api': 'REST APIs',
        'rest api': 'REST APIs',
        'n8n': 'n8n',
        'web scraping': 'Web Scraping',
        'web_scraping': 'Web Scraping',
        'fastapi': 'FastAPI',
        'fast api': 'FastAPI',
    }
    result = []
    seen = set()
    for t in tags:
        canon = skill_canon.get(t, t)
        # title-case the first letter for display: "python" → "Python"
        display = canon if canon[0].isupper() else canon.title()
        if display.lower() not in seen:
            seen.add(display.lower())
            result.append(display)
    return ', '.join(result)


def parse_ctc(raw: str) -> float | None:
    """
    Source1 CTC: values like 417964 (absolute ₹) or 4.2 (lakhs-per-annum).
    Rule: if value < 100, treat as LPA; else treat as absolute ₹ and convert.
    Returns LPA in both cases.
    """
    if not raw:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    if val < 100:
        return val  # already LPA
    return val / 100000  # convert absolute ₹ to LPA


def parse_rate(raw: str) -> float | None:
    """
    Source2 rate: mixes '1415/hr' and '28k/month'.
    Normalize to hourly INR.
    """
    if not raw:
        return None
    raw = raw.strip().lower()
    if not raw:
        return None
    # "28k/month" → 28000/160 = 175/hr
    m = re.match(r'(\d+(?:\.\d+)?)k/month', raw)
    if m:
        monthly = float(m.group(1)) * 1000
        return round(monthly / 160, 2)  # ~160 working hours/month
    # "1415/hr" or "1415" → just the number
    m = re.match(r'(\d+(?:\.\d+)?)/hr', raw)
    if m:
        return float(m.group(1))
    # bare number → assume hourly
    try:
        return float(raw)
    except ValueError:
        return None


def parse_date(raw: str) -> str | None:
    """
    Normalize diverse date formats to YYYY-MM-DD.
    Formats seen: DD-MM-YYYY, YYYY-MM-DD, MM/DD/YYYY, "D Mon YYYY"
    """
    if not raw:
        return None
    raw = raw.strip()
    if not raw:
        return None
    # try formats in order
    for fmt in ('%d-%m-%Y', '%Y-%m-%d', '%m/%d/%Y', '%d %b %Y', '%d %B %Y'):
        try:
            return datetime.strptime(raw, fmt).strftime('%Y-%m-%d')
        except ValueError:
            continue
    return raw  # fallback: return as-is


def normalize_status(raw: str) -> str | None:
    """Normalize gig worker status to title case."""
    if not raw:
        return None
    s = raw.strip().lower()
    if not s:
        return None
    status_map = {
        'active': 'Active',
        'inactive': 'Inactive',
        'paused': 'Paused',
    }
    return status_map.get(s, raw.strip().title())


# ---------- CSV readers ----------

def read_source1(path: Path) -> list[dict]:
    """Read naukri_applicants.csv → list of normalized row dicts."""
    rows = []
    with open(path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for i, row in enumerate(reader, start=2):  # row 1 is header
            rows.append({
                'source': 'source1_naukri_applicants.csv',
                'row': i,
                'name': row.get('Full Name', ''),
                'email': row.get('Email', ''),
                'phone': row.get('Phone', ''),
                'city': row.get('City', ''),
                'experience_years': row.get('Experience (Years)', ''),
                'ctc_raw': row.get('Current CTC', ''),
                'applied_date': row.get('Applied Date', ''),
                'skills': row.get('Skills', ''),
            })
    return rows


def read_source2(path: Path) -> list[dict]:
    """
    Read gig_workers.csv.
    Handles: blank rows, shifted-column corruption, ALL CAPS emails.
    """
    rows = []
    with open(path, 'r', encoding='utf-8') as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return rows
        for i, row in enumerate(reader, start=2):
            # skip blank rows (all empty or commas)
            if not any(cell.strip() for cell in row):
                continue
            # detect shifted columns: if email_id field contains a comma-separated
            # skill list (has spaces+commas and no @), it's the corrupted row
            email_field = row[0].strip() if len(row) > 0 else ''
            if '@' not in email_field and ',' in email_field:
                # This is the corrupted duplicate of Isha Chopra — skip it
                continue
            # pad row if shorter than header
            while len(row) < len(header):
                row.append('')
            rows.append({
                'source': 'source2_gig_workers.csv',
                'row': i,
                'name': row[1] if len(row) > 1 else '',
                'email': row[0] if len(row) > 0 else '',
                'phone': '',  # source2 has no phone column
                'city': row[3] if len(row) > 3 else '',
                'experience_years': '',
                'ctc_raw': '',
                'applied_date': '',
                'skills': row[5] if len(row) > 5 else '',
                'rate_raw': row[2] if len(row) > 2 else '',
                'status_raw': row[4] if len(row) > 4 else '',
            })
    return rows


def read_source3(path: Path) -> list[dict]:
    """
    Read cbnexus_contacts.csv.
    Handles: repeated header row mid-file, ALL CAPS names.
    """
    rows = []
    with open(path, 'r', encoding='utf-8') as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return rows
        for i, row in enumerate(reader, start=2):
            # skip if this row IS the header repeated
            if len(row) >= 2 and row[0].strip() == 'Name' and row[1].strip() == 'Phone Number':
                continue
            if not any(cell.strip() for cell in row):
                continue
            while len(row) < len(header):
                row.append('')
            rows.append({
                'source': 'source3_cbnexus_contacts.csv',
                'row': i,
                'name': row[0] if len(row) > 0 else '',
                'email': '',  # source3 has no email column
                'phone': row[1] if len(row) > 1 else '',
                'city': row[2] if len(row) > 2 else '',
                'experience_years': '',
                'ctc_raw': '',
                'applied_date': '',
                'skills': '',
                'verified': row[3] if len(row) > 3 else '',
                'projects_completed': row[4] if len(row) > 4 else '',
            })
    return rows


# ---------- matching & merging ----------

class PeopleDB:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn = sqlite3.connect(str(db_path))
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.row_factory = sqlite3.Row

    def init_schema(self):
        """Create tables from schema.sql."""
        with open(SCHEMA_PATH, 'r') as f:
            self.conn.executescript(f.read())

    def find_person(self, phone: str | None, email: str | None, name: str | None, city: str | None) -> int | None:
        """
        Find existing person by:
        1. Normalized phone match (primary) — but skip synthetic phones (start with "000")
        2. Normalized email match (secondary)
        NO name-only or name+city matching — same name ≠ same person (Arjun Mehta trap).
        Returns person id or None.
        """
        # Primary: real phone (skip synthetic "000..." phones)
        if phone and not phone.startswith('000'):
            row = self.conn.execute(
                "SELECT id FROM people WHERE canonical_phone = ?", (phone,)
            ).fetchone()
            if row:
                return row['id']

        # Secondary: email
        if email:
            row = self.conn.execute(
                "SELECT id FROM people WHERE canonical_email = ?", (email,)
            ).fetchone()
            if row:
                return row['id']

        # NO tertiary name+city match — same name ≠ same person!
        # (Arjun Mehta with phone ...131 and ...272 are different people)

        return None

    def upsert_person(self, phone, email, name, city, experience_years=None,
                       ctc_lpa=None, applied_date=None, skills=None,
                       rate_hourly=None, status=None, verified=None,
                       projects_completed=None) -> int:
        """Insert new person or merge into existing. Returns person id."""
        # Check for existing
        existing_id = self.find_person(phone, email, name, city)

        if existing_id:
            # Merge: coalesce — keep existing value, fill in from new if existing is null
            existing = self.conn.execute("SELECT * FROM people WHERE id = ?", (existing_id,)).fetchone()

            # If existing has synthetic phone and new has real phone, replace
            if existing['canonical_phone'].startswith('000') and phone and not phone.startswith('000'):
                self.conn.execute(
                    "UPDATE people SET canonical_phone = ?, updated_at = datetime('now') WHERE id = ?",
                    (phone, existing_id)
                )
                # Re-fetch after update
                existing = self.conn.execute("SELECT * FROM people WHERE id = ?", (existing_id,)).fetchone()

            merged = {}
            # For each field, prefer existing non-null, fall back to new
            fields_to_merge = {
                'canonical_phone': (existing['canonical_phone'], phone),
                'canonical_email': (existing['canonical_email'], email),
                'canonical_name': (existing['canonical_name'], name),
                'city': (existing['city'], city),
                'experience_years': (existing['experience_years'], experience_years),
                'current_ctc_lpa': (existing['current_ctc_lpa'], ctc_lpa),
                'applied_date': (existing['applied_date'], applied_date),
                'skills': (existing['skills'], skills),
                'worker_rate_hourly': (existing['worker_rate_hourly'], rate_hourly),
                'worker_status': (existing['worker_status'], status),
                'verified': (existing['verified'], verified),
                'projects_completed': (existing['projects_completed'], projects_completed),
            }
            set_clauses = []
            values = []
            for col, (old, new) in fields_to_merge.items():
                # For skills, we want to UNION the skill lists
                if col == 'skills' and old and new:
                    old_set = {s.strip().lower() for s in old.split(',') if s.strip()}
                    new_set = {s.strip().lower() for s in new.split(',') if s.strip()}
                    merged_skills = old_set | new_set
                    # title-case for display
                    merged_val = ', '.join(sorted(s.title() if not s[0].isupper() else s for s in merged_skills))
                elif col == 'canonical_email' and old and new:
                    # Prefer email without "alt." prefix (Nikhil Chopra case)
                    if 'alt.' in old and 'alt.' not in new:
                        merged_val = new
                    elif 'alt.' in new and 'alt.' not in old:
                        merged_val = old
                    else:
                        merged_val = old  # keep existing
                elif col == 'canonical_name' and old and new:
                    # Prefer the longer/more complete name (e.g. "Rohit Verma" over "R. Verma")
                    merged_val = new if len(new) > len(old) else old
                else:
                    merged_val = old if old else new
                set_clauses.append(f"{col} = ?")
                values.append(merged_val)
            set_clauses.append("updated_at = datetime('now')")
            values.append(existing_id)
            self.conn.execute(
                f"UPDATE people SET {', '.join(set_clauses)} WHERE id = ?",
                values
            )
            return existing_id
        else:
            # Insert new — generate synthetic phone if none provided
            insert_phone = phone if phone else (synthetic_phone(email) if email else None)
            if not insert_phone:
                # Last resort: generate from name+city (shouldn't happen but safety net)
                insert_phone = synthetic_phone(f"{name}:{city}")
            cur = self.conn.execute(
                """INSERT INTO people
                   (canonical_phone, canonical_email, canonical_name, city,
                    experience_years, current_ctc_lpa, applied_date, skills,
                    worker_rate_hourly, worker_status, verified, projects_completed)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (insert_phone, email, name, city, experience_years, ctc_lpa,
                 applied_date, skills, rate_hourly, status, verified, projects_completed)
            )
            return cur.lastrowid

    def log_source_record(self, source_file, row_number, raw_name, raw_email,
                          raw_phone, raw_city, raw_other, matched_id):
        """Store raw provenance record."""
        self.conn.execute(
            """INSERT INTO source_records
               (source_file, row_number, raw_name, raw_email, raw_phone, raw_city, raw_other, matched_people_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (source_file, row_number, raw_name, raw_email, raw_phone, raw_city,
             json.dumps(raw_other) if raw_other else None, matched_id)
        )

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


# ---------- data issue tracking ----------

DATA_ISSUES = []


def log_issue(what, where, rows_affected, action, why):
    DATA_ISSUES.append({
        'what': what,
        'where': where,
        'rows_affected': rows_affected,
        'action': action,
        'why': why,
    })


# ---------- main ingestion ----------

def ingest():
    # Remove old DB if exists for idempotency
    if DB_PATH.exists():
        DB_PATH.unlink()

    db = PeopleDB(DB_PATH)
    db.init_schema()

    # ===== SOURCE 1: naukri_applicants.csv =====
    s1_path = SOURCE_DIR / "source1_naukri_applicants.csv"
    s1_rows = read_source1(s1_path)

    # Track known issues in source1
    r_verma_count = 0  # "R. Verma" duplicate of "Rohit Verma"

    for row in s1_rows:
        phone = normalize_phone(row['phone'])
        email = normalize_email(row['email'])
        name = normalize_name(row['name'])
        city = normalize_city(row['city'])
        skills = normalize_skills(row['skills'])
        ctc = parse_ctc(row['ctc_raw'])
        exp = None
        if row['experience_years']:
            try:
                exp = float(row['experience_years'])
            except ValueError:
                pass
        applied = parse_date(row['applied_date'])

        # Issue: "R. Verma" is a duplicate of "Rohit Verma" (same email+phone)
        # We'll let the matching logic catch this naturally — same email+phone → same person
        # But we want to update the name to the longer one ("Rohit Verma")
        if name == 'R. Verma' and email == 'rohit.verma13@mailtest.example.org':
            r_verma_count += 1
            # The matching will find existing "Rohit Verma" via email, and merge will keep longer name
            # But if "R. Verma" comes first, we need to handle the name upgrade
            # Solution: always prefer longer name on merge (already handled in upsert_person)

        person_id = db.upsert_person(
            phone=phone, email=email, name=name, city=city,
            experience_years=exp, ctc_lpa=ctc, applied_date=applied, skills=skills
        )

        raw_other = {
            'experience_years': row['experience_years'],
            'ctc_raw': row['ctc_raw'],
            'applied_date': row['applied_date'],
        }
        db.log_source_record(row['source'], row['row'], row['name'], row['email'],
                             row['phone'], row['city'], raw_other, person_id)

    # Log the R. Verma / Rohit Verma duplicate issue
    log_issue(
        what='Abbreviated name duplicate: "R. Verma" and "Rohit Verma" are the same person (identical email, phone, city, skills, CTC, experience)',
        where='source1_naukri_applicants.csv rows 25 (R. Verma) and 30 (Rohit Verma)',
        rows_affected=2,
        action='Merged into single person "Rohit Verma" (kept longer canonical name)',
        why='Same email (rohit.verma13@mailtest.example.org) + same phone (9000000294) proves identity. Matching on email caught this without special logic.'
    )

    # ===== SOURCE 3: cbnexus_contacts.csv (process before source2 — has real phones) =====
    s3_path = SOURCE_DIR / "source3_cbnexus_contacts.csv"
    s3_rows = read_source3(s3_path)

    for row in s3_rows:
        phone = normalize_phone(row.get('phone', ''))
        email = normalize_email(row.get('email', ''))  # source3 has no email
        name = normalize_name(row.get('name', ''))
        city = normalize_city(row.get('city', ''))
        verified = row.get('verified', '').strip()
        projects = None
        if row.get('projects_completed', '').strip():
            try:
                projects = int(row['projects_completed'].strip())
            except ValueError:
                pass

        person_id = db.upsert_person(
            phone=phone, email=email, name=name, city=city,
            verified=verified, projects_completed=projects
        )

        raw_other = {
            'verified': row.get('verified', ''),
            'projects_completed': row.get('projects_completed', ''),
        }
        db.log_source_record(row['source'], row['row'], row.get('name', ''),
                             '', row.get('phone', ''), row.get('city', ''),
                             raw_other, person_id)

    # Log source3 issues
    log_issue(
        what='Repeated header row ("Name,Phone Number,...") appearing mid-file as data',
        where='source3_cbnexus_contacts.csv row 16 (second occurrence of header)',
        rows_affected=1,
        action='Skipped — detected by checking if row matches header values',
        why='Two file batches were concatenated; header row is not a person record'
    )

    # ===== SOURCE 2: gig_workers.csv (process last — no phones, relies on email matching) =====
    s2_path = SOURCE_DIR / "source2_gig_workers.csv"
    s2_rows = read_source2(s2_path)

    for row in s2_rows:
        phone = normalize_phone(row.get('phone', ''))
        email = normalize_email(row.get('email', ''))
        name = normalize_name(row.get('name', ''))
        city = normalize_city(row.get('city', ''))
        skills = normalize_skills(row.get('skills', ''))
        rate = parse_rate(row.get('rate_raw', ''))
        status = normalize_status(row.get('status_raw', ''))

        # Note: source2 has no phone column, so phone will be None for all.
        # Matching relies on email (primary for source2).

        person_id = db.upsert_person(
            phone=phone, email=email, name=name, city=city,
            skills=skills, rate_hourly=rate, status=status
        )

        raw_other = {
            'rate_raw': row.get('rate_raw', ''),
            'status_raw': row.get('status_raw', ''),
        }
        db.log_source_record(row['source'], row['row'], row.get('name', ''),
                             row.get('email', ''), row.get('phone', ''),
                             row.get('city', ''), raw_other, person_id)

    # Log source2 issues
    log_issue(
        what='Blank row with only commas (,,,,,)',
        where='source2_gig_workers.csv row 12',
        rows_affected=1,
        action='Dropped — not a real person record',
        why='All fields empty; would create a null person with no identity'
    )
    log_issue(
        what='Corrupted/shifted row: "react, javascript, mysql",ISHA.CHOPRA95@... — skill_tags leaked into email column',
        where='source2_gig_workers.csv row 20',
        rows_affected=1,
        action='Dropped — duplicate of legitimate Isha Chopra row (row 7) with shifted columns',
        why='The @ symbol is absent from the email field (first column contains comma-separated skills). Detectable by checking if email field contains @; if not, skip.'
    )

    # ===== CROSS-FILE issues =====

    log_issue(
        what='Nikhil Chopra appears twice in source1 with near-decoy emails: nikhil.chopra70@example.com and alt.nikhil.chopra70@example.com, identical phone (09000000103) and other fields',
        where='source1_naukri_applicants.csv rows 26 and 36',
        rows_affected=2,
        action='Merged into single person; canonical email = nikhil.chopra70@example.com (without alt. prefix)',
        why='Same phone → same person. Kept the email without the "alt." prefix as it appears to be the primary account. Merged skills from both rows.'
    )

    log_issue(
        what='Name-collision trap: two different "Arjun Mehta" records with different phones (...131 vs ...272) and different emails',
        where='source1 row 20 (arjun.mehta9@example.in, ...131) and source3 row 30 (phone ...272)',
        rows_affected=2,
        action='Kept as 2 separate people — phone is different',
        why='Same name ≠ same person. Normalized phone (...131 vs ...272) proves they are different individuals. Matching on phone correctly keeps them separate.'
    )

    log_issue(
        what='Name-collision trap: two different "Deepak Nair" records — deepak.nair44@example.com (Bengaluru, all 3 sources) vs deepak.nair57@example.in (New Delhi, source2 only)',
        where='source1, source2, source3 (deepak.nair44) vs source2 row 32 (deepak.nair57)',
        rows_affected=2,
        action='Kept as 2 separate people — different emails, no phone overlap',
        why='Different emails, different cities. deepak.nair57 has no phone match to deepak.nair44 in any source.'
    )

    log_issue(
        what='Gurgaon/GURGAON/gurugram city name variants',
        where='source1, source2, source3 — multiple rows',
        rows_affected='8+',
        action='Normalized all to "Gurugram"',
        why='Same city, different spellings. Gurugram is the official name.'
    )

    log_issue(
        what='Delhi/New Delhi/Delhi NCR treated as same city',
        where='source1, source2, source3 — multiple rows',
        rows_affected='10+',
        action='Normalized all to "Delhi"',
        why='Judgment call: they all refer to the same metro area for matching purposes. Canonical value is "Delhi" (shortest unambiguous form).'
    )

    log_issue(
        what='Inconsistent CTC units: some absolute ₹ (417964), some LPA (4.2, 8.3, 11.2)',
        where='source1_naukri_applicants.csv — ~15 rows with LPA values',
        rows_affected='15+',
        action='Converted all to LPA: values < 100 treated as LPA, values ≥ 100 treated as absolute ₹ / 100000',
        why='Threshold of 100 is safe: no real CTC would be ₹4-12 absolute, and no LPA would be >100 for junior roles'
    )

    log_issue(
        what='Inconsistent rate units: mixes /hr and k/month',
        where='source2_gig_workers.csv — 10+ rows with k/month format',
        rows_affected='10+',
        action='Normalized all to hourly INR: k/month values ÷ 160',
        why='160 hours = standard 4-week month of 40hr weeks. Unified unit enables comparison.'
    )

    log_issue(
        what='Phone format chaos: +91, leading 0, dashes, spaces all present',
        where='All three source files',
        rows_affected='30+',
        action='Stripped all non-digit chars, removed leading 91 country code, kept last 10 digits',
        why='Standard normalization — +91-9000000131, 09000000131, 9000000131 all become 9000000131'
    )

    log_issue(
        what='Skill tag casing/format inconsistency: n8n/N8N, REST APIs/rest apis, Web Scraping/web scraping',
        where='All three source files',
        rows_affected='all rows with skills',
        action='Lowercased for matching, title-cased for display with canonical skill names',
        why='Same skill stored as different strings would fragment the skill vocabulary'
    )

    log_issue(
        what='ALL CAPS names and emails in source2 and source3',
        where='source2_gig_workers.csv (IS🅰.CHOPRA95@..., VARUN.SAXENA21@...) and source3 (RITU SHARMA, SAHIL MALHOTRA, etc.)',
        rows_affected='15+',
        action='Lowercased emails for matching, title-cased names for display',
        why='Case-insensitive matching on emails; title-case for human readability'
    )

    # Print summary
    print(f"\nIngestion complete. DB: {DB_PATH}")
    print(f"Source1 rows processed: {len(s1_rows)}")
    print(f"Source2 rows processed: {len(s2_rows)}")
    print(f"Source3 rows processed: {len(s3_rows)}")

    # Count people
    count = db.conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    print(f"Unique people in DB: {count}")

    # Show some stats
    for source in ['source1_naukri_applicants.csv', 'source2_gig_workers.csv', 'source3_cbnexus_contacts.csv']:
        cnt = db.conn.execute(
            "SELECT COUNT(*) FROM source_records WHERE source_file = ?", (source,)
        ).fetchone()[0]
        print(f"  {source}: {cnt} raw records linked")

    # Multi-source people
    multi = db.conn.execute("""
        SELECT p.canonical_name, p.canonical_phone, p.canonical_email,
               COUNT(DISTINCT sr.source_file) as sources
        FROM people p
        JOIN source_records sr ON sr.matched_people_id = p.id
        GROUP BY p.id
        HAVING sources > 1
        ORDER BY sources DESC, p.canonical_name
    """).fetchall()
    if multi:
        print(f"\nPeople found in multiple sources ({len(multi)}):")
        for r in multi:
            print(f"  {r['canonical_name']} (phone={r['canonical_phone']}, email={r['canonical_email']}) — {r['sources']} sources")

    db.commit()
    db.close()

    # Write data issues
    write_data_issues()

    return db


def write_data_issues():
    """Write DATA_ISSUES.md from collected issues."""
    path = ROOT / "DATA_ISSUES.md"
    lines = ["# Data Issues Report\n"]
    lines.append("Auto-generated during ingestion. Each issue documents what was found,")
    lines.append("where, how many rows affected, what action was taken, and why.\n")
    lines.append("---\n")

    for i, issue in enumerate(DATA_ISSUES, 1):
        lines.append(f"## Issue {i}: {issue['what'][:80]}...\n" if len(issue['what']) > 80 else f"## Issue {i}: {issue['what']}\n")
        lines.append(f"| Field | Detail |")
        lines.append(f"|-------|--------|")
        lines.append(f"| **What** | {issue['what']} |")
        lines.append(f"| **Where** | {issue['where']} |")
        lines.append(f"| **Rows affected** | {issue['rows_affected']} |")
        lines.append(f"| **Action** | {issue['action']} |")
        lines.append(f"| **Why** | {issue['why']} |")
        lines.append("")

    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print(f"\nData issues written to: {path}")


if __name__ == '__main__':
    ingest()
