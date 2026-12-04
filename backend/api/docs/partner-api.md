# Logan partner API

This API lets a partner service run Logan searches on BRC Analytics. It runs
the same pipeline as the Logan search on brc-analytics.org: `kmindex_query` on Galaxy, with the
per-index outputs merged, FP-corrected and joined to SRA run metadata.

Access is **time-boxed**. Every response carries a `Sunset` header with the
agreed end date. After that date every call returns `410 Gone`.

Base URL: `https://brc-analytics.org/api/v1/partner/logan`

## Authentication

Send your key with every request:

```
X-API-Key: <your key>
```

A missing or wrong key gets `401`. Keep the key on your server. The API is
meant to be called server-to-server, not from a browser.

The same key works on the MCP server at `/api/v1/mcp/`: send it as an
`X-API-Key` header and `logan_submit` runs under your partner budget, exactly
like `POST /jobs` here. See the MCP page on brc-analytics.org for the tools.

## Limits

- 60 submissions per hour.
- 300 requests per minute across all other calls.

Going over either returns `429` with `Retry-After`. The rules for what you can
submit are the same as on brc-analytics.org:

- one FASTA record per search
- up to 5,000 bases
- one or more indexes per search

## The flow

```
POST /jobs                  -> 202 {job_id, status_url, results_url, export_url, query_url}
GET  /jobs/{id}             -> 202 + Retry-After while running, 200 when done
GET  /jobs/{id}/results     -> 202 until merged, then a page of hits
GET  /jobs/{id}/export      -> every hit, as TSV (or parquet)
GET  /jobs/{id}/query.fasta -> the query the search ran, as FASTA
GET  /queue                 -> how backed up searches are right now
```

`status_url`, `results_url`, `export_url` and `query_url` are paths relative
to the host.

### List the indexes

```sh
curl -H "X-API-Key: $KEY" $BASE/indexes
# {"count": 109, "indexes": ["GENOMIC_BCT", "METAGENOMIC_ENV", ...]}
```

### Submit

```sh
curl -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -H "Idempotency-Key: 6f1c...-any-unique-string" \
     -d '{"sequence": ">q\nACGT...", "indexes": ["GENOMIC_BCT"], "threshold": 0.5, "zvalue": 6}' \
     $BASE/jobs
```

| Field       | Default | Meaning                                                              |
| ----------- | ------- | -------------------------------------------------------------------- |
| `sequence`  | --      | One FASTA record, up to 5,000 bases                                  |
| `indexes`   | --      | Index names from `/indexes`                                          |
| `threshold` | 0.5     | Minimum share of k-mers a run must contain (kmindex `-r`), 0.25 to 1 |
| `zvalue`    | 6       | z for findere, kmindex's false-positive filter (`-z`)                |

**Send an `Idempotency-Key`.** A submission can time out after the job has
already started. If you retry with the same key and the same body within 24
hours, you get the original `job_id` back instead of a second search across
every index. A `409` means one of these:

- The key was reused with a different body.
- The first submission is still in flight. Wait a few seconds and send it
  again. If it's still in flight after a minute, it was interrupted and is in
  the same spot as the next case.
- The first submission failed in a way that leaves it unclear whether Galaxy
  started the job. We won't guess, so check your earlier responses, and send a
  new key if you do want to submit again.

If we can't record the key at all, the submit is refused with `503` rather
than run without that protection.

### Poll

```sh
curl -H "X-API-Key: $KEY" $BASE/jobs/$JOB_ID
# 202 {"job_id": "...", "state": "running", "is_complete": false, "is_successful": false, ...}
```

The response is `202` while the job runs and `200` once it has finished,
successfully or not.

**Honor `Retry-After`.** Status only changes every ten seconds or so, and
searches take anywhere from a couple of minutes to more than half an hour when
Galaxy is busy. When a job fails, `error` carries the end of the tool's stderr.

If Galaxy isn't answering, status returns `503` with `Retry-After`. The search
hasn't failed; wait that long and ask again.

A search that is still `queued` hasn't failed: it's waiting for a node on
TACC's Vista cluster, and on a busy day that can take well over an hour. Keep
polling, and use `/queue` to tell people what they're waiting on.

### Queue

```sh
curl -H "X-API-Key: $KEY" $BASE/queue
# {"waiting": 5, "running": 1, "oldest_waiting_minutes": 84.0,
#  "recent_wait_minutes": 12.5, "recent_wait_p90_minutes": 51.0,
#  "recent_searches": 6, "window_minutes": 120, "as_of": "2026-10-15T13:00:00+00:00"}
```

How many searches are waiting to start, and how long recent ones waited. It
covers every search run on the BRC service account, which includes all of
yours, and is refreshed at most once a minute.

- `waiting` / `running` -- searches submitted but not started, and running now.
- `oldest_waiting_minutes` -- how long the longest-waiting search has waited
  so far. This is the live signal: when it's large, a new search will wait too.
- `recent_wait_minutes` / `recent_wait_p90_minutes` -- median and 90th
  percentile wait from submit to start, over `recent_searches` searches that
  finished in the last `window_minutes`. Repeats answered from Galaxy's job
  cache never queued and aren't counted. These lag: a search stuck right now
  only shows up here once it finishes, so read them alongside
  `oldest_waiting_minutes`.

This is a report, not a prediction. Vista's queue is shared with every other
TACC user, and we only see our own jobs in it.

### Results

```sh
curl -H "X-API-Key: $KEY" "$BASE/jobs/$JOB_ID/results?limit=100&offset=0&sort=score"
```

While the job is still running, or its shards are still being merged, this
returns `202` with `Retry-After`. Keep polling it. Once the job is merged it
returns a page of up to 1,000 hits from the top 50,000, plus a summary:

- totals
- a per-index breakdown
- the organism and country cohort
- the export's size and row count

Each hit carries:

- `accession`
- `score`: k-mer coverage, FP-corrected
- `fp_correction`
- `shard`
- `sra`: organism, assay, platform, instrument, library layout, release
  date, country, BioProject, BioSample (null on a mirror built before the
  column existed), study and Mbases

### Export

```sh
# 202, 502 and 504 mean not yet: wait and ask again. Anything else is final.
while :; do
  code=$(curl -s -H "X-API-Key: $KEY" -o hits.tsv -w '%{http_code}' \
    "$BASE/jobs/$JOB_ID/export?format=tsv")
  case "$code" in 202|502|504) sleep 30 ;; *) break ;; esac
done
[ "$code" = 200 ] || { cat hits.tsv; exit 1; }
```

The export holds every hit, not just the top 50,000. It's written when the
results are merged, and asking for it merges the job if nobody has yet, so
you don't need to read `/results` first. While the job is still running, or
another request is merging it, or merges are queued, it answers `202` with
`Retry-After` and a JSON body, so only keep a `200`. The request that starts
the merge waits for it instead, and on a large job that wait can outlast the
proxy, which answers `502` or `504`. Either of those, from the proxy or from
the API when it can't reach Galaxy, also means try again later. The
other answers are final: `404` with `"code": "no_hits"` for a search that
matched nothing, `409` with `"code": "export_too_large"` for one that matched
too many runs to ever have an export, `422` for a failed job, and a plain
`404` for no such job, or no export available for it right now.
Columns:

| Column                                                                                                                           | Meaning                                                                  |
| -------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| `accession`                                                                                                                      | SRA run                                                                  |
| `score`                                                                                                                          | k-mer coverage after FP correction (Logan's `kmer_coverage`)             |
| `ani`                                                                                                                            | `score ^ (1/31)`, Logan's `ANI_estimation`                               |
| `fp_correction`                                                                                                                  | The per-run correction subtracted from kmindex's ratio (empty when none) |
| `shard`                                                                                                                          | The index shard the hit came from                                        |
| `organism`, `assay_type`, `platform`, `instrument`, `library_layout`, `release_date`, `country`, `bioproject`, `study`, `mbases` | SRA run metadata                                                         |
| `latitude`, `longitude`                                                                                                          | Where the BioSample recorded them                                        |

The raw kmindex ratio is `score + fp_correction`, to four decimal places.
Hits whose ratio fell under the threshold after correction are not included.
We don't compute p-values or e-values: on Logan's own data they are
effectively zero for every hit.

Merged results are kept for two hours. Reading `/results` after that works,
but it merges the job all over again, which can take minutes for a search
across every index. So page through what you need, and take the export,
within that window.

**Download exports promptly.** They are kept for about a day at most, and
sooner when disk is tight. After that `/export` merges the job again, which
for a search across every index can take minutes of `202`s.

#### What the search was

The parquet export carries the search's query and parameters in its footer
key-value metadata, so the columns don't change. Read it with
`pyarrow.parquet.read_schema(path).metadata` or DuckDB's
`parquet_kv_metadata(path)`:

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
| `logan.search_date`      | When the search ran, ISO 8601 UTC                        |

A value we couldn't read is left out rather than written empty. An export
written before the footer existed has none until the job is merged again.

The query alone is always there, export or not:

```sh
curl -H "X-API-Key: $KEY" -o query.fasta "$BASE/jobs/$JOB_ID/query.fasta"
```

It's the FASTA exactly as it went to Galaxy -- a sequence sent without a
header gets `>brc_unnamed_query` -- named `logan-<job_id>-query.fasta`. It
returns `404` if the job, or the query dataset in Galaxy, is gone.

## Errors

| Code      | Meaning                                                                              |
| --------- | ------------------------------------------------------------------------------------ |
| 202       | Not ready yet; retry after `Retry-After` seconds                                     |
| 400 / 422 | The request or job id is malformed, or the job failed (`/results`, `/export`)        |
| 401       | Missing or wrong API key                                                             |
| 404       | No such job, no export for it right now, no hits to export, or no query in Galaxy    |
| 409       | `Idempotency-Key` conflict, or (`/export`) a search too large to ever have an export |
| 410       | The API has passed its sunset date                                                   |
| 429       | Over a rate limit                                                                    |
| 502       | Galaxy failed underneath us; retry later                                             |
| 503       | Submissions paused, Galaxy unavailable, or the Idempotency-Key could not be recorded |

## Operating it (BRC side)

Configure it with these backend env vars:

| Variable                             | Default | Notes                                                                                                       |
| ------------------------------------ | ------- | ----------------------------------------------------------------------------------------------------------- |
| `PARTNER_API_ENABLED`                | `false` | Mounts the routes at all                                                                                    |
| `PARTNER_API_KEYS`                   | --      | `partner_id:key_id:sha256hex,...`; mint with `python -m scripts.generate_partner_key <partner_id> <key_id>` |
| `PARTNER_API_SUNSET`                 | --      | ISO date; required when enabled; 410 from then on                                                           |
| `PARTNER_SUBMIT_PAUSED`              | `false` | 503 on submit, everything else keeps answering                                                              |
| `PARTNER_SUBMIT_RATE_LIMIT_REQUESTS` | `60`    | Per partner per `SUBMIT_RATE_LIMIT_WINDOW`                                                                  |
| `PARTNER_RATE_LIMIT_REQUESTS`        | `300`   | Per partner per `RATE_LIMIT_WINDOW`                                                                         |

- **Galaxy.** Jobs run on the BRC service account, in a history called
  "BRC Logan Partner - <partner_id>".
- **Job ids.** A job id is 16 or 32 lowercase hex characters, depending on
  which Galaxy ran it. When the deployment has moved Galaxy servers, the
  16-character ids from before the move are still read from the old one
  (`GALAXY_LEGACY_API_URL`, see the backend README), so a partner can switch
  its base URL without losing jobs it already started.
- **Analytics.** Every submission, native or partner, lands in
  `kmindex_submissions` with `source` and `partner_id`.
- **Rotating a key.** Add the new entry alongside the old, hand over the new
  key, then remove the old entry.
- **Redis.** One all-index aggregate is about 4.5 MB. Every aggregate, native
  or partner, is cached for two hours (`KMINDEX_AGG_TTL`), so a partner at its
  full submit budget holds about 540 MB. Give Redis at least 1 GB of `maxmemory`
  before enabling this, or partner traffic will evict users' cached results
  and the rate-limit counters.
- **Idempotency and budgets live in the cache Redis.** Idempotency records
  and the partner rate-limit counters share the `allkeys-lru` Redis with the
  cached results, so they hold only while Redis isn't evicting. If Redis
  evicts an idempotency record, a retry can start a second search. If it
  evicts a counter, that window's budget resets. This is a deliberate
  tradeoff for a temporary API: Redis should never get full at the
  `maxmemory` above. Before enabling on a host, and while the API is live,
  check that `redis-cli INFO stats` shows `evicted_keys:0`. If evictions start,
  raise `maxmemory` or pause submits. Don't rely on these guarantees past
  that point.
