# WireMock Cloud Request Log Scraper

A lightweight cron-friendly utility that incrementally downloads the request
journal from a [WireMock Cloud](https://wiremock.io) mock API and stores the
entries as line-delimited JSON (JSONL) files for later processing.

## Features

- **Incremental fetching** – only requests newer than the last successful run
  are downloaded on each invocation.
- **Pagination** – transparently pages through the API when more entries exist
  than the configured batch size.
- **Deduplication** – a sliding window of seen request IDs prevents writing
  the same entry twice, even across the timestamp boundary between runs.
- **Date-partitioned output** – entries are appended to
  `logs/requests-YYYY-MM-DD.jsonl`, one file per calendar day (UTC).
- **Atomic state writes** – progress is saved via a temporary file + rename to
  avoid corruption on interruption.

## Requirements

- Python 3.10+
- A [WireMock Cloud](https://app.wiremock.cloud) account and API key

## Setup

```bash
# 1. Clone / enter the project directory
cd wmc-request-log-scrapper

# 2. Create and activate a virtual environment (recommended)
python3 -m venv .venv
source .venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure credentials
cp .env.example .env
$EDITOR .env          # set WMC_API_KEY and WMC_MOCK_API_ID at minimum
```

### Required environment variables

| Variable | Description |
|---|---|
| `WMC_API_KEY` | Your WireMock Cloud API key (from [Account → Security](https://app.wiremock.cloud/account/security)) |
| `WMC_MOCK_API_ID` | The ID of the mock API to scrape (visible in the URL when viewing the mock API) |

### Optional environment variables

| Variable | Default | Description |
|---|---|---|
| `WMC_OUTPUT_DIR` | `./logs` | Directory where JSONL files are written |
| `WMC_STATE_FILE` | `./state.json` | Path to the scraper state file |
| `WMC_BATCH_SIZE` | `1000` | Number of entries fetched per API request |
| `WMC_DEDUP_WINDOW` | `2000` | Number of recent IDs kept in state for deduplication |
| `WMC_INITIAL_SINCE` | *(empty)* | ISO 8601 start date for the very first run (e.g. `2024-01-01T00:00:00Z`). Leave blank to start from the most recent entries. |

## Running manually

```bash
python scraper.py
```

## Viewing collected logs

A browser-based viewer is included that mirrors the WireMock Cloud request log
UI — split-panel layout with a filterable request list on the left and full
request/response detail on the right.

```bash
python viewer.py
```

Then open **http://localhost:5001** in your browser.  The viewer reads all
`logs/requests-*.jsonl` files and honours the same `WMC_OUTPUT_DIR` env var as
the scraper.

To use a different port:

```bash
PORT=8080 python viewer.py
```

## Scheduling with cron

Run every 5 minutes, writing logs to an absolute path:

```cron
*/5 * * * * cd /path/to/wmc-request-log-scrapper && /path/to/.venv/bin/python scraper.py >> /var/log/wmc-scraper.log 2>&1
```

Or with an absolute Python path and environment variables inline:

```cron
*/5 * * * * WMC_API_KEY=xxx WMC_MOCK_API_ID=yyy /path/to/.venv/bin/python /path/to/wmc-request-log-scrapper/scraper.py
```

Find the full path to your virtual environment Python:

```bash
which python   # inside the activated venv, or:
echo "$(pwd)/.venv/bin/python"
```

## Output format

Each line in a JSONL file is one JSON object matching the structure returned
by the WireMock Cloud API:

```jsonc
{
  "id": "45760a03-eebb-4387-ad0d-bb89b5d3d662",
  "request": {
    "url": "/api/users/42",
    "absoluteUrl": "https://abc123.wiremockapi.cloud/api/users/42",
    "method": "GET",
    "clientIp": "1.2.3.4",
    "headers": { "Authorization": "Bearer ..." },
    "cookies": {},
    "browserProxyRequest": false,
    "loggedDate": 1715612461000,
    "loggedDateString": "2024-05-13T15:41:01Z",
    "bodyAsBase64": "",
    "body": ""
  },
  "responseDefinition": {
    "status": 200,
    "fromConfiguredStub": true,
    "transformers": [],
    "transformerParameters": {}
  }
}
```

## State file

`state.json` is created automatically and tracks:

- `since` – the `loggedDateString` of the newest entry seen so far; passed as
  the `since` query parameter on the next run.
- `seen_ids` – a rolling window of the last `WMC_DEDUP_WINDOW` request IDs
  used to deduplicate entries at the `since` timestamp boundary.

You can reset the scraper by deleting `state.json` (or setting `since` to a
specific date manually).

## Pagination notes

The WireMock Cloud request journal API supports two query parameters:
`limit` and `since`.  There is no offset/cursor parameter.  The scraper
handles multi-page fetches within a single run by:

1. Fetching up to `WMC_BATCH_SIZE` entries starting from `since`.
2. If a full page is returned, advancing `since` to the oldest entry's
   timestamp and fetching the next page.
3. Stopping when a partial page is returned (no more entries in the window).
4. Deduplicating by request ID to handle entries that fall exactly on the
   boundary timestamp.

If every entry in a page shares the same timestamp (extremely unlikely in
practice), the scraper logs a warning and stops early to prevent an infinite
loop.  Increasing `WMC_BATCH_SIZE` reduces the likelihood of this situation.
