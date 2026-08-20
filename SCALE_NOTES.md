# Scale Notes: 5,000 Gig Workers Over a Weekend

## What Breaks First

### 1. SQLite Write Contention (CRITICAL)
SQLite uses file-level locking. With 5,000 concurrent uploads all writing to the same `.db` file, writes will queue up and timeout. The WAL mode helps but doesn't eliminate this at scale. **This is the first thing to break.**

### 2. Synchronous Audio Processing
Currently, `pydub`/wave parsing runs inline during the upload request. A 30-second WAV at 48kHz/16-bit mono is ~2.8MB — parsing takes 50-200ms. At 5,000 uploads over a weekend, that's fine. But if they come in bursts (e.g., 100 in one minute during an onboarding session), the server will bottleneck on CPU-bound audio analysis.

### 3. Storage Growth
5,000 workers × ~2MB average audio = ~10GB on local disk. Fine for a demo. In production, local disk on a Render/Railway instance is ephemeral — restarting the dyno loses everything.

### 4. Concurrent Upload Bandwidth
Free tiers on Render/Railway cap at ~100Mbps egress. 5,000 × 2MB = 10GB total upload. Spread over a weekend, bandwidth isn't the bottleneck — it's the compute per upload.

## What Changes Before Launch

| Problem | Solution | Effort |
|---------|----------|--------|
| SQLite write contention | Switch to PostgreSQL (managed: Supabase, Neon, or Railway's built-in) | Low — swap connection string, run migrations |
| Synchronous processing | Push audio files to object storage, process via background queue (Celery + Redis, or BullMQ on Node side) | Medium — decouple upload from extraction |
| Ephemeral storage | S3-compatible object storage (Cloudflare R2 free tier: 10GB stored, 10M reads/mo free) | Low — boto3 upload in the endpoint |
| Dedup on retry | Add phone-based dedup at submission time: if phone already has a submission within 24h, return the existing one instead of creating a new | Low — one SQL query before insert |
| No rate limiting | Add per-IP rate limiting (slowapi or nginx) to prevent abuse | Low |

## Rough Cost Shape

| Item | 5,000 workers | Monthly |
|------|---------------|---------|
| PostgreSQL (Neon free tier) | 0.5GB storage | $0 (free tier) |
| Object storage (R2) | 10GB audio | $0 (free tier covers) |
| OpenAI API (gpt-4o-mini, skill tagging) | ~5,000 calls × $0.0002 | ~$1 |
| Compute (Render free tier) | 512MB RAM, 1 shared CPU | $0 (free tier) or $7/mo starter |
| **Total** | | **$0-8/month** |

The real cost isn't infra — it's the LLM calls if you scale to 50k+ workers or add more complex classification. At that point, batch the skill tagging (process 100 people per LLM call with a prompt like "classify these 100 skill lists") to cut API costs by 100x.
