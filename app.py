"""
app.py — FastAPI backend for audio collection app + n8n API.
Endpoints:
  GET  /                     → serves the HTML form
  POST /upload               → accepts audio file + name + phone, extracts properties, stores
  GET  /submissions          → returns all submissions as JSON
  GET  /api/persons          → search people by phone (for auto-fill)
  GET  /api/persons/unclassified → people without skill_category (n8n polls this)
  GET  /api/persons/{id}     → single person details
  POST /api/persons/{id}/category → write skill_category back (n8n calls this)
  GET  /api/stats            → quick dashboard stats
"""

import hashlib
import math
import os
import re
import sqlite3
import struct
import uuid
import wave
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "consultbae.db"
UPLOAD_DIR = ROOT / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

app = FastAPI(title="ConsultBae Audio Collector")
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")


# ---------- helpers ----------

def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def normalize_phone(raw: str) -> str | None:
    """Same logic as ingest.py — strip to last 10 digits."""
    if not raw:
        return None
    digits = re.sub(r'[^\d]', '', raw.strip())
    if len(digits) > 10 and digits.startswith('91'):
        digits = digits[2:]
    if len(digits) >= 10:
        return digits[-10:]
    return None


def synthetic_phone(email: str) -> str:
    """Same as ingest.py — deterministic phone from email."""
    h = hashlib.md5(email.encode()).hexdigest()
    num = int(h[:7], 16) % 10_000_000
    return f"000{num:07d}"


def extract_audio_properties(file_path: str) -> dict:
    """
    Extract audio properties without ffmpeg.
    For WAV: uses wave module for exact values.
    For WebM/other: parses EBML header for basic info, falls back to heuristics.
    Returns dict with duration, sample_rate, bitrate, loudness, noise_estimate.
    """
    file_size = os.path.getsize(file_path)
    ext = Path(file_path).suffix.lower()

    if ext == ".wav":
        return _extract_wav(file_path, file_size)
    else:
        return _extract_generic(file_path, file_size)


def _extract_wav(file_path: str, file_size: int) -> dict:
    """Extract properties from WAV using stdlib wave module."""
    try:
        with wave.open(file_path, "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()  # bytes per sample
            sample_rate = wf.getframerate()
            n_frames = wf.getnframes()
            duration = n_frames / sample_rate if sample_rate > 0 else 0

            # Read all audio data for loudness calculation
            raw_data = wf.readframes(n_frames)
            # Parse samples based on bit depth
            if sample_width == 2:
                fmt = f"<{n_frames * channels}h"
                samples = struct.unpack(fmt, raw_data)
            elif sample_width == 1:
                samples = list(raw_data)  # unsigned 8-bit
            else:
                samples = []

            # RMS loudness
            if samples:
                max_amp = 32768 if sample_width == 2 else 128
                rms = (sum(s * s for s in samples) / len(samples)) ** 0.5
                loudness_db = round(20 * math.log10(rms / max_amp), 2) if rms > 0 else -100.0
            else:
                loudness_db = -100.0

            # Bitrate
            bitrate = (file_size * 8) / duration if duration > 0 else 0
            bitrate_kbps = round(bitrate / 1000, 1)

            # Noise estimate from RMS variance over chunks
            noise_est = _estimate_noise(samples, max_amp) if samples else "unknown"

            return {
                "duration_sec": round(duration, 2),
                "sample_rate_hz": sample_rate,
                "bitrate_kbps": bitrate_kbps,
                "loudness_db": loudness_db,
                "noise_estimate": noise_est,
            }
    except Exception as e:
        return {"error": f"WAV parse failed: {e}"}


def _extract_generic(file_path: str, file_size: int) -> dict:
    """
    For non-WAV (WebM, OGG, etc.): try to parse EBML/WebM header for duration/samplerate.
    Falls back to file-size-based estimates.
    """
    try:
        with open(file_path, "rb") as f:
            header = f.read(64)

        # WebM/EBML detection: starts with 0x1A 0x45 0xDF 0xA3
        is_webm = header[:4] == b'\x1a\x45\xdf\xa3'

        # Try to find duration and sample rate from EBML elements
        duration_sec = None
        sample_rate = None

        if is_webm:
            # Search for common EBML element IDs in the header
            # Duration element: 0x44 0x89 (float, 8 bytes)
            for i in range(len(header) - 10):
                if header[i:i+2] == b'\x44\x89':
                    try:
                        val = struct.unpack('>d', header[i+2:i+10])[0]
                        if 0 < val < 3600:  # reasonable duration
                            duration_sec = val
                    except struct.error:
                        pass
                # SamplingFrequency element: 0xB5 (float, 8 bytes)
                if header[i] == 0xB5:
                    try:
                        val = struct.unpack('>d', header[i+1:i+9])[0]
                        if 8000 <= val <= 96000:  # reasonable sample rate
                            sample_rate = int(val)
                    except struct.error:
                        pass

        # Fallback estimates
        if duration_sec is None:
            # Rough estimate: WebM audio ~16kbps avg
            duration_sec = (file_size * 8) / 16000 if file_size > 0 else 0
        if sample_rate is None:
            sample_rate = 48000  # WebM default

        bitrate = (file_size * 8) / duration_sec if duration_sec > 0 else 0
        bitrate_kbps = round(bitrate / 1000, 1)

        return {
            "duration_sec": round(duration_sec, 2),
            "sample_rate_hz": sample_rate,
            "bitrate_kbps": bitrate_kbps,
            "loudness_db": None,  # can't compute without full decode
            "noise_estimate": "unknown",
        }
    except Exception as e:
        return {"error": f"Audio parse failed: {e}"}


def _estimate_noise(samples, max_amp):
    """Simple noise estimate: coefficient of variation of RMS over 500ms chunks."""
    if not samples or max_amp == 0:
        return "unknown"
    # Normalize to [-1, 1]
    normed = [s / max_amp for s in samples]
    chunk_size = max(1, len(normed) // 10)  # ~10 chunks
    rms_values = []
    for i in range(0, len(normed), chunk_size):
        chunk = normed[i:i+chunk_size]
        rms = (sum(s * s for s in chunk) / len(chunk)) ** 0.5
        rms_values.append(rms)
    if len(rms_values) < 2:
        return "unknown"
    mean_rms = sum(rms_values) / len(rms_values)
    if mean_rms == 0:
        return "silence"
    variance = sum((r - mean_rms) ** 2 for r in rms_values) / len(rms_values)
    cv = (variance ** 0.5) / mean_rms
    if cv > 0.5:
        return "low"
    elif cv > 0.2:
        return "medium"
    else:
        return "high"


# ---------- routes ----------

@app.get("/", response_class=HTMLResponse)
async def index():
    """Serve the audio collection form."""
    html_path = ROOT / "templates" / "audio_form.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


@app.get("/api/persons")
async def search_persons(phone: str = ""):
    """Search people by phone prefix (for auto-fill on the form)."""
    if not phone or len(phone) < 3:
        return JSONResponse(content=[])
    db = get_db()
    rows = db.execute(
        "SELECT id, canonical_name, canonical_phone, canonical_email, city FROM people WHERE canonical_phone LIKE ?",
        (f"%{phone}%",)
    ).fetchall()
    db.close()
    return JSONResponse(content=[dict(r) for r in rows])


@app.post("/upload")
async def upload_audio(
    file: UploadFile = File(...),
    name: str = Form(""),
    phone: str = Form(""),
):
    """Accept audio file, extract properties, link to person or create new."""
    # Validate file
    if not file.filename:
        return JSONResponse(status_code=400, content={"error": "No file provided"})

    # Save to uploads/
    ext = Path(file.filename).suffix or ".webm"
    unique_name = f"{uuid.uuid4().hex}{ext}"
    file_path = UPLOAD_DIR / unique_name

    contents = await file.read()
    with open(file_path, "wb") as f:
        f.write(contents)

    # Extract audio properties
    props = extract_audio_properties(str(file_path))
    if "error" in props:
        return JSONResponse(status_code=422, content={"error": props["error"]})

    # Normalize phone
    norm_phone = normalize_phone(phone)

    # Find or create person
    db = get_db()
    person_id = None

    if norm_phone:
        # Try to find existing person by phone
        row = db.execute(
            "SELECT id FROM people WHERE canonical_phone = ?", (norm_phone,)
        ).fetchone()
        if row:
            person_id = row["id"]

    if not person_id:
        # Create new person
        display_name = name.strip() if name.strip() else "Anonymous"
        insert_phone = norm_phone if norm_phone else synthetic_phone(f"{name}:{uuid.uuid4()}")
        cur = db.execute(
            """INSERT INTO people (canonical_phone, canonical_name, canonical_email)
               VALUES (?, ?, ?)""",
            (insert_phone, display_name, None)
        )
        person_id = cur.lastrowid

    # Insert submission
    cur = db.execute(
        """INSERT INTO audio_submissions
           (people_id, file_path, file_name, duration_sec, sample_rate_hz,
            bitrate_kbps, loudness_db, noise_estimate)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (person_id, str(file_path), file.filename,
         props["duration_sec"], props["sample_rate_hz"],
         props["bitrate_kbps"], props["loudness_db"], props["noise_estimate"])
    )
    submission_id = cur.lastrowid
    db.commit()
    db.close()

    return JSONResponse(content={
        "id": submission_id,
        "person_id": person_id,
        "file_name": file.filename,
        **props
    })


@app.get("/submissions")
async def list_submissions():
    """List all submissions with person info and audio properties."""
    db = get_db()
    rows = db.execute("""
        SELECT
            a.id, a.file_name, a.file_path, a.duration_sec,
            a.sample_rate_hz, a.bitrate_kbps, a.loudness_db,
            a.noise_estimate, a.submitted_at,
            p.canonical_name, p.canonical_phone
        FROM audio_submissions a
        LEFT JOIN people p ON a.people_id = p.id
        ORDER BY a.submitted_at DESC
    """).fetchall()
    db.close()
    # Convert to list of dicts, extracting just the filename for audio src
    result = []
    for r in rows:
        d = dict(r)
        # file_path is absolute; extract just the filename for the URL
        d["audio_url"] = "/uploads/" + Path(d["file_path"]).name
        result.append(d)
    return JSONResponse(content=result)


# ---------- n8n automation endpoints ----------

@app.get("/api/persons/unclassified")
async def unclassified_persons():
    """Get all people without a skill_category — n8n polls this."""
    db = get_db()
    rows = db.execute(
        "SELECT id, canonical_name, skills FROM people WHERE skill_category IS NULL AND skills IS NOT NULL AND skills != ''"
    ).fetchall()
    db.close()
    return JSONResponse(content=[dict(r) for r in rows])


@app.get("/api/persons/{person_id}")
async def get_person(person_id: int):
    """Get a single person's details."""
    db = get_db()
    row = db.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
    db.close()
    if not row:
        return JSONResponse(status_code=404, content={"error": "Person not found"})
    return JSONResponse(content=dict(row))


@app.post("/api/persons/{person_id}/category")
async def update_category(person_id: int, category: str = Form(...)):
    """Write skill_category back for a person — n8n calls this after LLM classification."""
    db = get_db()
    db.execute(
        "UPDATE people SET skill_category = ?, updated_at = datetime('now') WHERE id = ?",
        (category, person_id)
    )
    db.commit()
    db.close()
    return JSONResponse(content={"id": person_id, "skill_category": category})


@app.get("/api/stats")
async def stats():
    """Quick stats for the dashboard."""
    db = get_db()
    total = db.execute("SELECT COUNT(*) as c FROM people").fetchone()["c"]
    classified = db.execute("SELECT COUNT(*) as c FROM people WHERE skill_category IS NOT NULL").fetchone()["c"]
    submissions = db.execute("SELECT COUNT(*) as c FROM audio_submissions").fetchone()["c"]
    db.close()
    return JSONResponse(content={
        "total_people": total,
        "classified": classified,
        "unclassified": total - classified,
        "audio_submissions": submissions,
    })


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
