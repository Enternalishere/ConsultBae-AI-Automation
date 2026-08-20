-- ConsultBae Data Pipeline — Schema
-- people: one row per deduplicated real human
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_phone TEXT UNIQUE NOT NULL,        -- normalized to last-10 digits
    canonical_email TEXT,                         -- normalized lowercase local@domain
    canonical_name TEXT NOT NULL,
    city TEXT,
    experience_years REAL,
    current_ctc_lpa REAL,                        -- normalized to lakhs-per-annum
    applied_date TEXT,
    skills TEXT,                                  -- comma-separated, normalized
    worker_rate_hourly REAL,                      -- normalized to per-hour INR
    worker_status TEXT,                           -- normalized to Active/Inactive/Paused
    verified TEXT,                                -- from CBNexus: Y/N/yes/no
    projects_completed INTEGER,
    skill_category TEXT,                          -- written by n8n LLM flow
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

-- source_records: every raw row from every source, with provenance
CREATE TABLE IF NOT EXISTS source_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,                    -- filename
    row_number INTEGER NOT NULL,                  -- 1-indexed data row in source
    raw_name TEXT,
    raw_email TEXT,
    raw_phone TEXT,
    raw_city TEXT,
    raw_other TEXT,                               -- JSON blob of remaining fields
    matched_people_id INTEGER,
    FOREIGN KEY (matched_people_id) REFERENCES people(id)
);

-- audio_submissions: for Task 3
CREATE TABLE IF NOT EXISTS audio_submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    people_id INTEGER,
    file_path TEXT NOT NULL,
    file_name TEXT,
    duration_sec REAL,
    sample_rate_hz INTEGER,
    bitrate_kbps REAL,
    loudness_db REAL,
    noise_estimate TEXT,
    submitted_at TEXT DEFAULT (datetime('now')),
    FOREIGN KEY (people_id) REFERENCES people(id)
);

-- n8n LLM flow writes skill_category back into people table
