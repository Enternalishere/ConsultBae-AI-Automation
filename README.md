# ConsultBae Data Pipeline

End-to-end data pipeline: merge 3 messy CSV sources into one deduplicated SQLite DB, classify skills via n8n + LLM, and collect audio submissions from a web app.

## Quick Start

```bash
# 1. Clone and install dependencies
pip install fastapi uvicorn python-multipart requests

# 2. Run the ingestion pipeline (creates data/consultbae.db)
python scripts/ingest.py

# 3. Start the audio collection app
python app.py
# → opens at http://127.0.0.1:8000

# 4. (Optional) Run n8n skill tagging — see n8n/README.md
```

## Project Structure

```
├── app.py                    # FastAPI backend — audio uploads + n8n API endpoints
├── schema.sql                # SQLite schema (people, source_records, audio_submissions)
├── scripts/
│   ├── ingest.py             # Core ingestion: reads 3 CSVs → deduplicated DB
│   ├── verify.py             # Verification queries
│   └── test_app.py           # Integration test for audio upload
├── data/
│   ├── source_files/         # Original CSVs (kept for reference)
│   └── consultbae.db         # Generated SQLite DB
├── templates/
│   └── audio_form.html       # Audio collection frontend (MediaRecorder + file upload)
├── uploads/                  # Uploaded audio files
├── n8n/
│   ├── flow.json             # n8n workflow: LLM skill classification
│   └── README.md             # n8n setup instructions
├── DATA_ISSUES.md            # Every data quality issue found, with row examples
├── SCALE_NOTES.md            # What breaks at 5,000 workers
└── README.md                 # This file
```

## Task 1 — Data Ingestion

`scripts/ingest.py` reads three CSV files and produces one deduplicated `people` table:

- **Primary key**: normalized phone (strip +91, leading 0, dashes, spaces → last 10 digits)
- **Secondary match**: normalized email (lowercase)
- **No name-only matching** — same name ≠ same person (caught the Arjun Mehta trap)
- **Provenance**: every raw CSV row is logged in `source_records` with source file + row number
- **Coalesce merge**: non-null fields from every source are preserved (don't just keep first-seen)

Result: **60 unique people** from 102 raw rows (42 + 30 + 30). 25 people appear in multiple sources.

See [DATA_ISSUES.md](DATA_ISSUES.md) for every planted issue caught and how it was handled.

## Task 2 — n8n Skill Tagging

`n8n/flow.json` is an n8n workflow that:
1. Polls `/api/persons/unclassified` every minute
2. Sends each person's skill list to OpenAI (gpt-4o-mini)
3. Classifies into: `automation-heavy`, `web-dev`, `data`, `full-stack`, `other`
4. Writes the category back via `/api/persons/{id}/category`

See [n8n/README.md](n8n/README.md) for setup (Docker or npx).

## Task 3 — Audio Collection App

`python app.py` serves a web app at http://127.0.0.1:8000:
- Name + phone fields with auto-match (type a phone → finds existing person)
- Record in browser (MediaRecorder API) or upload audio file
- Server-side extraction: duration, sample rate, bitrate, loudness (dB), noise estimate
- All submissions displayed in a table with inline `<audio>` player

### Deploy to Render/Railway

1. Push to GitHub
2. Create a new Web Service → connect repo
3. Build command: `pip install fastapi uvicorn python-multipart requests`
4. Start command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
5. Add a persistent disk for `uploads/` and `data/` if using Render

## Task 4 — Data Issues Report

See [DATA_ISSUES.md](DATA_ISSUES.md) — documents every issue with: what, where, rows affected, action taken, why.

## Task 5 — Scale Notes

See [SCALE_NOTES.md](SCALE_NOTES.md) — what breaks at 5,000 workers and rough cost shape.

---

