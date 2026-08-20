# n8n Skill Tagging Flow

## Quick Start

```bash
# Option A: Docker (recommended)
docker run -d --name n8n -p 5678:5678 \
  -v ~/.n8n:/home/node/.n8n \
  -e N8N_BASIC_AUTH_ACTIVE=true \
  -e N8N_BASIC_AUTH_USER=admin \
  -e N8N_BASIC_AUTH_PASSWORD=changeme \
  n8nio/n8n

# Option B: npx (requires Node 18+)
npx n8n
```

Then open http://localhost:5678, import `flow.json` from this directory.

## Setup Steps

1. Start n8n (Docker or npx)
2. In n8n UI: Settings → Credentials → Add "OpenAI API" credential with your API key
3. Import `flow.json` (copy-paste the JSON or use Import from File)
4. Open the "LLM Classify Skills" node → select your OpenAI credential
5. Activate the workflow

## What It Does

1. **Polls** `GET http://127.0.0.1:8000/api/persons/unclassified` every minute
2. **Splits** the results into individual items
3. **Calls OpenAI** (gpt-4o-mini) with the person's skill list → classifies into: automation-heavy, web-dev, data, full-stack, or other
4. **Writes back** the category via `POST http://127.0.0.1:8000/api/persons/{id}/category`

## Before Importing

Replace `REPLACE_WITH_YOUR_CREDENTIAL_ID` in the flow.json with your actual OpenAI credential ID from n8n, or just re-select the credential in the node editor after importing.

## Categories

| Category | Description |
|----------|-------------|
| automation-heavy | n8n, Zapier, Selenium, Web Scraping dominant |
| web-dev | React, FastAPI, JavaScript, MySQL dominant |
| data | Python, Pandas, SQL, MongoDB dominant |
| full-stack | Mix of frontend + backend + data |
| other | Doesn't fit the above |
