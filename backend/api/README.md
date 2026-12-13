# BRC Analytics API Service

FastAPI REST API service for BRC Analytics.

## Features

- FastAPI REST API
- Redis caching with TTL support
- Health check endpoints
- Docker deployment with nginx reverse proxy
- uv for dependency management

## Quick Start

### Development (Local)

```bash
cd backend/api
uv sync
uv run uvicorn app.main:create_app --factory --reload
```

API documentation: http://localhost:8000/api/docs

### Gene data (local)

The gene endpoints read a gene snapshot, a DuckDB file. The servers download the one pinned in `app/data/genes/snapshot-pin.json`, but its bucket only accepts the servers, so on a laptop you build a snapshot from NCBI's public files and point the API at it. From the repository root, with [uv](https://docs.astral.sh/uv/) installed:

```bash
uv run python -m catalog_build.genes.build_gene_snapshot --out ~/genes.duckdb
```

It builds every assembly listed in `catalog/source/gene-sources.yml`. To build others, pass your own list with `--sources`.

Then set `GENE_SNAPSHOT_PATH` to the file's absolute path in `backend/api/.env` and start the API as above. `GET /api/v1/health` shows `"genes": {"status": "ready", "source": "local", …}`. Without it, gene requests return 503 "Gene data is unavailable". See [the gene snapshot release design](../../catalog/docs/gene-catalog/gene-snapshot-release-design.md) for how the servers get theirs.

The Variation tab's alignments are pinned the same way, in `app/data/genes/alignments-pin.json`, and written by `catalog_build.genes.publish_gene_alignments`. To serve a local ZIP of them instead, set `GENE_ALIGNMENTS_PATH`; it is read as the pin says.

### Production (Docker)

Docker Compose orchestration is managed from the parent `/backend` directory.

```bash
cd backend

# Create environment file
cp api/.env.example api/.env
# Edit api/.env if needed (defaults work for local development)

# Build with version from package.json
./docker-build.sh

# Start all services (nginx + api + redis)
docker compose up -d

# Check service health
curl http://localhost:8080/api/v1/health

# View logs
docker compose logs -f backend

# Rebuild after code changes
docker compose up -d --build

# Stop all services
docker compose down
```

Services:

- nginx: http://localhost:8080 (reverse proxy, public-facing)
- API service: internal only, accessible via nginx
- API docs: http://localhost:8080/api/docs
- redis: internal only

## API Endpoints

### Health & Monitoring

- `GET /api/v1/health` - Overall service health status
- `GET /api/v1/cache/health` - Redis cache connectivity check
- `GET /api/v1/version` - API version and environment information

### Genes

Read from the gene snapshot (see [Gene data (local)](#gene-data-local)); 503 while it is unavailable.

- `GET /api/v1/genes/search?q=&assembly=&limit=` - Genes found by the start of their locus tag, name, symbol, old locus tag, NCBI Gene ID, transcript ID or protein accession (accessions with or without their version), or of a word of the products of their transcripts or coding sequences. Case-insensitive, and surrounding punctuation is ignored; with several words, each must match, the last as a prefix, except stop words and words of 1 or 2 characters, which are left out. Best match first, each gene once, with what it matched on; `limit` is 10 by default and at most 50, and `truncated` says there were more.
- `GET /api/v1/genes/{gene_uid}` - One gene
- `GET /api/v1/genes/{gene_uid}/bionym` - The claims in a gene's BioNym graph
- `GET /api/v1/genes/{gene_uid}/variation` - Where a _P. vivax_ P01 gene's protein differs between strains, from Anton's per-gene alignments; 404 if there is no alignment of the gene's coding DNA, 503 while the alignments or the gene snapshot are unavailable. Temporary, until Rico's alignments replace Anton's (#2114).
- `GET /api/v1/genes/{gene_uid}/variation/alignment?sequence=protein|codon` - That gene's aligned FASTA file, as published

### Assets

Bundles of files Galaxy workflows made for an assembly, read from the manifests in `app/data/assets/bundles/`. See [the Galaxy asset catalog](docs/galaxy-asset-catalog.md).

- `GET /api/v1/assets/assemblies/{accession}` - The assembly's bundles, by producer, latest first; an empty list if it has none
- `GET /api/v1/assets/bundles/{bundle_id}` - One bundle's manifest, with a stable URL for each file
- `GET /api/v1/assets/files/bundles/{bundle_id}/{filename}` - 302 to a file, index or RO-Crate of one bundle; cached for a day
- `GET /api/v1/assets/files/{accession}/{producer}/v{version}/{filename}` - 302 to a file of that producer version's newest bundle; cached for an hour
- `GET /api/v1/assets/files/{accession}/{producer}/latest/{filename}` - 302 to a file of the producer's latest bundle; cached for 5 minutes

The three file routes answer HEAD too.

### Documentation

- `GET /api/docs` - Interactive Swagger UI
- `GET /api/redoc` - ReDoc API documentation

### Logan search submission

- `POST /api/v1/galaxy/kmindex/submit` - search for a sequence, up to 5,000 bases
- `POST /api/v1/galaxy/kmindex/submit-gene` - search for a gene, by its
  `gene_uid`. Its longest coding sequence is read from the gene snapshot and
  sent whole, whatever its length; 404 when the gene has none.

### Logan search downloads

- `GET /api/v1/galaxy/kmindex/jobs/{job_id}/export?format=tsv|parquet` - every
  run a search matched, joined to its SRA metadata. Written when the results
  are first merged, and only when `KMINDEX_EXPORT_DIR` is set and the SRA
  mirror is available.
- `GET /api/v1/galaxy/kmindex/jobs/{job_id}/query.fasta` - the FASTA the search
  ran, exactly as it went to Galaxy, as `logan-<job_id>-query.fasta`. Read back
  off the Galaxy job's input dataset and cached in Redis for 30 days; it never
  needs the export and never starts a merge. A job-cache copy answers with its
  original's query. The same FASTA is written into the parquet export's footer
  (below), so the query is kept for as long as the export is. Anyone with the
  job id can fetch it, the same as the job's results.

The parquet export also carries the search's provenance in its footer
key-value metadata, so the columns and the TSV are unaffected:

| Key                      | Value                                                    |
| ------------------------ | -------------------------------------------------------- |
| `logan.metadata_version` | `1`                                                      |
| `logan.query_fasta`      | The query FASTA, header and sequence, as Galaxy holds it |
| `logan.indexes`          | The indexes searched, as a JSON array                    |
| `logan.threshold`        | Minimum shared k-mer fraction                            |
| `logan.zvalue`           | kmindex z-value                                          |
| `logan.kmer_size`        | k-mer size (31)                                          |
| `logan.tool_id`          | The kmindex_query tool id                                |
| `logan.tool_version`     | Its version                                              |
| `logan.galaxy_url`       | The Galaxy the search ran on                             |
| `logan.search_date`      | When Galaxy created the job, ISO 8601 UTC                |

A value Galaxy didn't report is left out rather than written empty. The job
id is deliberately not there: it's in the filename already, and it opens the
search's results page. Exports written before this shipped have no footer and
keep serving as they are; they pick one up the next time the job is merged.
`query.fasta` covers them in the meantime.

## MCP Server

The API embeds a Model Context Protocol server at `/api/v1/mcp/`, giving AI
clients (Claude Desktop, Claude Code, Cursor, Galaxy MCP) direct access to the
BRC catalog, sequencing-data search, context resources, and guided prompts.

**Catalog tools** (`search_organisms`, `get_organism`, `get_assemblies`,
`get_assembly_details`, `list_workflow_categories`, `get_workflows_in_category`,
`get_compatible_workflows`, `get_workflow_details`, `check_compatibility`,
`resolve_workflow_inputs`) -- organisms, assemblies, workflows, and
compatibility checks (in-memory, always available).

**ENA tools** (`search_ena`, `search_ena_keywords`) -- live sequencing-run
search against the European Nucleotide Archive.

**SRA mirror tools** (`search_sra`, `sra_data_summary`, `get_sra_study_runs`) --
fast structured search over a local mirror of SRA run metadata covering every
public run as of its build. Opt-in: registered only when `SRA_MIRROR_PATH`
points at a built mirror file; a default deploy exposes only the catalog and
ENA tools.

**Logan search tools** (`logan_submit`, `logan_list_indexes`, `logan_queue`,
`logan_job_status`, `logan_cohort`, `logan_hits`) -- start Logan/kmindex
sequence searches and read their results. Opt-in: registered only when
`GALAXY_API_KEY` is set. `logan_submit` runs keyless callers as anonymous
searches (per-IP submit pool, `BRC Logan MCP` history, recorded as source
`mcp`) and callers sending a valid partner `X-API-Key` header through the
partner submit path (`app/services/logan_jobs.py`). On a cache miss for a
finished job, `logan_cohort` and `logan_hits` start the merge in the background
and answer `building` -- partner lane for key holders, native lane without
queueing for everyone else. That native lane is the web's single merge slot,
so an anonymous MCP merge still makes a web user's cold merge wait behind it.
The assistant's copies of the read tools stay cache-only.

Every MCP request is charged to a rate limit (`app/core/mcp_rate_limit.py`): a
valid partner key spends that partner's budget, anything else the shared
per-IP pool.

**Catalog resources** (`brc://catalog/summary`, `brc://catalog/categories`,
`brc://catalog/workflows`, `brc://catalog/organisms/{taxonomy_id}`) -- read-only
structured context documents for models.

**Prompts** (`plan_pathogen_analysis`) -- guided workflow templates.

## Configuration

Environment variables (see `.env.example`):

```bash
# Redis
REDIS_URL=redis://localhost:6379/0

# Application
CORS_ORIGINS=http://localhost:3000,http://localhost
LOG_LEVEL=INFO
```

### Galaxy

`GALAXY_API_URL` and `GALAXY_API_KEY` name the Galaxy that kmindex/Logan
searches are submitted to and the service-account key BRC holds there. Leaving
the key empty turns the Galaxy endpoints (and the Logan MCP tools) off.

`GALAXY_LEGACY_API_URL` and `GALAXY_LEGACY_API_KEY` are optional and only
matter after `GALAXY_API_URL` has been moved to a different server: they name
the Galaxy jobs used to be submitted to, so the job ids handed out back then
keep answering. With them set, any request about an existing job whose id is
16 characters -- status, results, summary, export, the partner API, the MCP
and assistant Logan tools -- is read from the legacy Galaxy with the legacy
service key. Everything else goes to the primary: every submit, the index list
and queue, and every 32-character id. A signed-in user's bearer is never sent
to the legacy Galaxy.

Because legacy reads use the service key, they cover the searches that ran on
the service account there: anonymous, partner and MCP ones. A search a
signed-in user ran on the old Galaxy under their own account belongs to that
user there, and the service key can't see it. Prod had login off while it was
on Galaxy Test, so it has none of those.

The rule is the length of the encoded id. Galaxy encodes ids as Blowfish
blocks, so a database id of up to seven digits comes out as 16 hex characters
and anything larger as 32. Galaxy Test's job ids are all 16 characters and
usegalaxy.org's are all 32, so length says which server holds a job without
trying one and falling back to the other. That only holds while the legacy
server's ids are shorter than the primary's; don't point the legacy settings
at a Galaxy that hands out 32-character ids. Setting the URL without the key
refuses to start.

```bash
GALAXY_API_URL=https://usegalaxy.org/api
GALAXY_API_KEY=...
# Optional: keep Galaxy Test job ids readable after the move
GALAXY_LEGACY_API_URL=https://test.galaxyproject.org/api
GALAXY_LEGACY_API_KEY=...
```

## Assistant conversation logging

Assistant sessions live in Redis with a 2 hour TTL, so without a durable sink
there is no record of what users asked or how the assistant answered. When
`DATABASE_URL` is set, each turn is also written to the `assistant_turn_log`
table: the user's message, the reply, this turn's tool calls and their returns,
the analysis-tracker snapshot, token counts, latency, and the model that
produced it. A turn in a session opened from a Logan search also records that
search's Galaxy job id in `logan_job_id` (indexed; NULL otherwise), so every
turn about one search can be found without reading transcripts.

Failed turns are recorded too, with `outcome='error'` and the exception class
in `error_kind` -- otherwise the corpus would only contain the requests that
happened to work, which is the opposite of what a beta needs. Each turn carries
a `turn_id` that is also set as a Sentry tag (`assistant.turn_id`), so an
exception over there joins to the prompt that caused it.

```bash
ASSISTANT_TURN_LOGGING_ENABLED=true            # false stops recording turns
ASSISTANT_TURN_LOG_RETENTION_DAYS=90           # deletion window
ASSISTANT_TURN_LOG_PURGE_ENABLED=true          # false disables the sweep
ASSISTANT_TURN_LOG_PURGE_INTERVAL_HOURS=6      # how often the sweep runs
ASSISTANT_TURN_LOG_TIMEOUT_SECONDS=2           # bound on a single write
ASSISTANT_TURN_LOG_MAX_TRANSCRIPT_BYTES=65536  # per-row transcript cap
```

The write is awaited in the request and is fail-open, so a missing, slow, or
broken database costs the user nothing -- failures go to the log and to Sentry,
and the reply is returned regardless. An insert is a few milliseconds against a
turn that spends seconds in inference, and `ASSISTANT_TURN_LOG_TIMEOUT_SECONDS`
bounds the worst case. With no `DATABASE_URL` nothing is recorded and the app
warns once at startup.

`transcript` holds this turn's pydantic-ai messages including tool calls and
returns, capped at `ASSISTANT_TURN_LOG_MAX_TRANSCRIPT_BYTES`. Tool returns are
unbounded, and one broad catalog query would otherwise bloat the row, the WAL,
and every backup. Messages are kept in order until the budget runs out, so the
prompt and first tool calls always survive; `transcript_truncated` marks rows
where trailing messages were dropped.

Note `turn_index` is a best-effort ordering hint read from Redis session
metadata, not a unique sequence -- concurrent requests on one session can share
a value. Order by `created_at`; use `turn_id` as the unique handle.

**Retention.** The app runs the sweep itself every
`ASSISTANT_TURN_LOG_PURGE_INTERVAL_HOURS` (see `app/services/turn_log.py`), so
the 90-day deletion the UI promises doesn't depend on anyone installing a cron
job. The purge is an idempotent
`DELETE ... WHERE created_at < cutoff`, so running it in several workers is
harmless. The script is for manual use:

```bash
python -m scripts.purge_assistant_turn_logs --dry-run   # count what would go
python -m scripts.purge_assistant_turn_logs --days 30   # one-off shorter window
```

Database backups can retain deleted content past the window; align backup
retention with what `/learn/assistant` tells users.

**Privacy.** Messages are free text and may contain whatever a user typed, so
the table is treated as user data: it lives in the app database under the same
access controls as `saved_analyses`, is not exposed through any API endpoint,
and is readable only by maintainers with direct database access. Authenticated
turns carry a `user_id`; anonymous turns are grouped by `session_id` only, with
no IP or other network identifier stored. `logan_job_id` is the same id as
`kmindex_submissions.galaxy_job_id`, so an anonymous turn about a search can be
joined to that submission and, when the search was submitted signed in, to the
submitter's `user_id`. Anyone holding a search's results link can open an
assistant session about it, so turns that share a job id may come from
different people, and need not be the submitter's. Deleting a user nulls the `user_id`
rather than deleting the rows, matching `workflow_runs`. Users are told
conversations are logged during the beta on the assistant page and in
`/learn/assistant`.

### Reviewing the beta corpus

```sql
-- Recent prompts and replies
SELECT created_at, session_id, user_message, assistant_reply
FROM assistant_turn_log
WHERE outcome = 'success'
ORDER BY created_at DESC
LIMIT 50;

-- One conversation end to end
SELECT created_at, outcome, user_message, assistant_reply
FROM assistant_turn_log
WHERE session_id = :session_id
ORDER BY created_at;

-- Every turn about one Logan search
SELECT created_at, session_id, user_message, assistant_reply
FROM assistant_turn_log
WHERE logan_job_id = :job_id
ORDER BY created_at;

-- What's breaking, and on which prompts
SELECT error_kind, count(*), min(created_at), max(created_at)
FROM assistant_turn_log
WHERE outcome = 'error'
GROUP BY error_kind
ORDER BY count(*) DESC;

-- Turns per session, to see where people drop off
SELECT turns, count(*) AS sessions FROM (
  SELECT session_id, count(*) AS turns
  FROM assistant_turn_log
  WHERE session_id IS NOT NULL
  GROUP BY session_id
) t
GROUP BY turns
ORDER BY turns;

-- Cost and latency by model
SELECT model, count(*) AS turns, sum(total_tokens) AS tokens,
       round(avg(latency_ms)) AS avg_ms
FROM assistant_turn_log
GROUP BY model;
```

## Testing

```bash
# Run e2e tests
npm run test:e2e:api

# Or with Playwright directly
npx playwright test tests/e2e/api/03-api-health.spec.ts
```

## Architecture

```
nginx (port 80)
  ├── /api/* → FastAPI backend (port 8000)
  └── /* → Next.js static files

FastAPI backend
  └── Redis cache (port 6379)
```
