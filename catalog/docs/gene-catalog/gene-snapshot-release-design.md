# Gene snapshot release: design

How a gene snapshot reaches the servers. The gene catalog contract (#1893, section 5, "Releasing and serving") says what every release guarantees; this document says how they are met. Built in #1925.

## Terms

- **Gene snapshot:** one DuckDB file holding the tables the gene API reads, written by `catalog_build.genes.build_gene_snapshot`. Identified by its build ID, which the file's `snapshot` table holds.
- **Gene data store:** the S3 bucket holding published snapshots under `snapshots/`. For now a temporary AWS bucket on the Clever Canary account, used only until the gene data store's bucket on Jetstream2 is available.
- **Snapshot pin:** `backend/api/app/data/genes/snapshot-pin.json`, the file in the repo naming the one snapshot a release serves.
- **Pinned mode:** how the servers run. The API downloads the pinned snapshot at startup and serves it.
- **Local mode:** how a developer's machine runs. The API serves a snapshot file named by `GENE_SNAPSHOT_PATH`.

## The snapshot pin

```json
{
  "build_id": "temp-2026-10-28T212348Z",
  "url": "https://<bucket>.s3.<region>.amazonaws.com/snapshots/temp-2026-10-28T212348Z.duckdb",
  "sha256": "<64 hex digits>",
  "size": 12345678,
  "schema_version": 1
}
```

The publish command writes it; nobody edits it by hand. It is inside the backend's Docker build context, so each image carries its own pin, and its git history is the record of which snapshot each release served.

## The assemblies in a snapshot

`catalog/source/gene-sources.yml` lists them: each one's accession, and the address of NCBI's GFF3. NCBI's GTF and coding DNA (`_cds_from_genomic.fna.gz`) must be beside it. `build_gene_snapshot` reads and checks each assembly, and writes them all to one file. It writes each assembly to a staging file as soon as it has read it, so it holds only one assembly's rows in memory, then copies every table into the snapshot in search order (search terms by term, other tables by gene UID). If one is rejected, the build stops, names it and writes nothing, so a rejected assembly can't drop out of the site unnoticed.

With `--downloads <folder>`, the build keeps NCBI's files in that folder, in a folder per assembly named as NCBI names it, and reuses them on the next build instead of downloading them again. A kept file isn't checked against NCBI again: if NCBI replaces a file under the same name, the folder holds the older one until the folder is emptied. A kept file's retrieval time in the snapshot is when it was downloaded.

To add an assembly that is in the catalog, add it to the list and commit that. Then build a snapshot, so that its `code_commit` names a commit with the new list, [publish](#publishing-a-snapshot) it, and commit the pin in the same pull request.

## Publishing a snapshot

From the repository root, with AWS credentials that can write to the bucket:

```bash
uv run python -m catalog_build.genes.publish_gene_snapshot \
  --snapshot genes.duckdb --bucket <bucket>
```

1. Reads the build ID and `schema_version` from the snapshot, and hashes the file.
2. Uploads it to `snapshots/<build_id>.duckdb` with `IfNoneMatch: *`, so a published snapshot is never replaced and a pin always names the file it was written for. S3 checks the upload against its SHA-256. If the key is already there, as when an earlier run uploaded the file but stopped before writing the pin, the run goes on to the next step, which refuses any file but this one.
3. Reads the object's size and checksum back from the store, and stops without a pin if they don't match the file.
4. Writes the pin.

Then commit the pin in a pull request.

## Releasing

A pin change is released like any code change: merging it to `main` releases it to dev, and the next production release carries it from dev. Code and snapshot always move as a pair, so production serves exactly what was tested together on dev. Rollback is redeploying an earlier release, which brings its pin with it; the data is never rolled back alone.

CI runs `test_the_committed_pin_is_one_this_release_reads` in the backend tests, which fails a pin whose `schema_version` the release's backend can't read or whose URL isn't under `snapshots/`. CI checks the pin, not the file it names: CI runs outside TACC, so it can't download the snapshot. The publish command takes the pin's values from the file, so they disagree only if the pin is edited by hand, and then dev refuses the snapshot at startup (below).

## Serving

The backend chooses its mode from one setting:

- **`GENE_SNAPSHOT_PATH` unset: pinned mode.** The servers run this way, as does the Docker stack in CI; the backend's unit tests use local mode. It is never set in `backend/api/.env.example`, which `docker-compose.yml` loads on the servers too; a test checks that.
- **`GENE_SNAPSHOT_PATH` set: local mode.** The API opens that file and checks only its `schema_version`. Never set it on a server.

`ENVIRONMENT` doesn't choose the mode: it defaults to `development` when unset, and the dev server's value is in the same group as a laptop's, so a misconfigured server would look local.

### Download (pinned mode)

At startup the app's lifespan starts a background thread, so the download never holds up a deploy. Until the snapshot is ready, gene requests return 503 and everything else is served.

1. Read the pin, and check its `schema_version` is the backend's.
2. If `<build_id>.duckdb` is already in the download directory (`GENE_SNAPSHOT_DIR`, `/data/genes` in the container) with the pinned size and SHA-256, as when the same container restarts, open it without downloading.
3. Check the directory has room for the pinned size. Open a partial file of this attempt's own there (`<build_id>.duckdb.<random>.partial`, so that if several uvicorn workers ever share one container's `/data/genes`, one can't rename another's half-written file into place; the Dockerfile runs one worker today), so a directory that can't be written to fails before any request, then stream the file into it from the pin's URL, hashing as it goes and stopping as soon as it exceeds the pinned size.
4. Check the size and SHA-256 match the pin, then rename the file into place.
5. Open it, and check its `snapshot` table has the pin's build ID and the backend's `schema_version`. The checksum proves the file is the one published; this proves the pin describes it.

`/data/genes` is created in the image and has no volume: each new container downloads its own release's snapshot, and the old file goes with the old container. A restarted container keeps its file, so it reuses it (step 2).

**Failures.** Network, HTTP, disk and permission failures are retried, after waiting 30 seconds, 1, 2 and 4 minutes: five attempts in all. Then the API gives up until it is restarted. A pin of another `schema_version`, and a file that isn't what the pin describes (wrong size, checksum, build ID or `schema_version`), aren't retried, since trying again can't change them. Either way the reason is logged, the partial file is deleted, and gene requests return 503. The API never falls back to another snapshot. Shutdown stops the download, including during a wait.

### Opening the snapshot

The snapshot is opened read-only, with DuckDB locked down so that a file from outside the app can't reach anything beyond itself:

- `enable_external_access = false`: no other files, no network, no `ATTACH` or `COPY`.
- Extension autoinstall and autoload off.
- `temp_directory` is an empty directory of the process's own. DuckDB lets a connection without external access use anything under its temp directory, so it is never the system's.
- `memory_limit = 1GB`.
- `lock_configuration = true`, so none of the above can be changed once open.

The service then checks the `schema_version` and runs each of its queries once, so a snapshot of another shape is refused at startup, not on every request.

### Health

`GET /api/v1/health` stays `"status": "healthy"` whatever the gene data's state, because Docker's healthcheck uses it and gene data failing must not take the API down. It adds:

```json
"genes": { "status": "loading" | "ready" | "unavailable", "source": "pinned" | "local", "build_id": "…" | null }
```

The endpoint is public, so it gives only this; the reasons are in the log. It is how to check a deploy without logging in to the server.

## Layout and size

The build checks every table's primary and foreign keys while it writes, in a staging file, then copies the tables, sorted, into the snapshot without keys (`PUBLISHED_SCHEMA` in `build_gene_snapshot.py`). Nothing writes to a snapshot once it is built, and the API proves it has the published file by its size and SHA-256, so the snapshot needs no keys. Their indexes would be most of its size: 3,228 MB with keys against 1,234 MB without, for 200 assemblies.

The API doesn't use them either. `EXPLAIN ANALYZE` on each of its 12 gene queries (a gene, its transcripts, coding sequences, protein pieces, coding DNA and aliases; the coverage counts; the snapshot row; and searches with and without a limit) showed one index in use, on the gene page's join to `assembly`, a table of one row per assembly. The tables are sorted by gene UID (search terms by term), so a lookup reads only the blocks whose range holds the gene. Plain `EXPLAIN` shows a sequential scan even where DuckDB then uses an index; only `EXPLAIN ANALYZE` shows the choice.

Measured on 2026-12-18 (the build's peak memory on 2026-12-19), on a laptop, for builds of 100 and 200 assemblies (today's 4, the rest spread by gene count across those the gene reader passes, and 5 viruses), and scaled by genes to the 14.7 million genes of the 2,183 assemblies the reader passes:

|                                               | 100 assemblies | 200 assemblies | All readable (scaled)                                |
| --------------------------------------------- | -------------- | -------------- | ---------------------------------------------------- |
| Genes                                         | 800,910        | 1,507,858      | ~14.7 million                                        |
| Snapshot, without keys                        | 681 MB         | 1,234 MB       | ~12 GB                                               |
| — coding DNA                                  | 311 MB         | 586 MB         | ~5.7 GB                                              |
| — search terms                                | 198 MB         | 333 MB         | ~3.3 GB                                              |
| Download at 100 MB/s                          | 7 s            | 12 s           | ~2 min (~4 min at 50 MB/s)                           |
| SHA-256 check                                 | 0.33 s         | 0.61 s         | ~6 s                                                 |
| Open, with the startup queries                | 0.04 s         | 0.03 s         | about the same                                       |
| Gene page lookup, median                      | 9 ms           | 10 ms          | about the same                                       |
| Gene search, median                           | 34 ms          | 63 ms          | grows with the snapshot (#2011)                      |
| Gene search, slowest ("hypothetical protein") | 0.5 s          | 0.9 s          | grows with the snapshot (#2011)                      |
| API's peak memory                             | 1.1 GB         | 1.9 GB         | not yet known                                        |
| Build time, files already downloaded          | about 5 min    | 10.6 min       | about 2 hours, if it grows with genes                |
| Build's peak memory                           | 3.6 GB         | 3.9 GB         | not yet known; ~11 GB if it grows as from 100 to 200 |

**What to ask the servers' owners for:** disk for two snapshots, since a new release's container downloads its snapshot while the old one may still hold its own (about 2.5 GB for 200 assemblies, about 25 GB for all readable ones), and memory for the API's peak above, which grows with the snapshot.

The build limits the memory DuckDB manages to 2 GB (`MEMORY_LIMIT`); the process uses more, for Python and for memory DuckDB doesn't count against the limit. Without the limit, DuckDB sorted each table in memory as it copied it into the snapshot, and the build's peak was 4.0 GB for 100 assemblies and 5.9 GB for 200. With it, DuckDB spills the sort to disk. About 1.6 GB of the peak is Python holding one assembly's rows: reading GCA_000469055.2, the largest in both builds with 133,973 genes, takes that much on its own. The peak still rose by 0.4 GB from 100 assemblies to 200, and we don't yet know why. An assembly whose rows don't fit in the limit stops the build with DuckDB's allocation error.

The machine that builds the snapshot needs disk for its output folder, which holds the staging file (with its keys), the snapshot being written and what DuckDB spills: that folder peaked at 3.0 GB for 100 assemblies and 7.2 GB for 200. With 1.6 GB of kept downloads for 200 assemblies, that's about 8.8 GB, and by the same scaling about 86 GB for all readable ones.

## The gene data store

The servers read `snapshots/` without credentials, so no key reaches the servers or the deploy playbook. The bucket is set up once, by hand, by whoever holds the account's credentials (no setup script in the repo):

- **Read:** a bucket policy allowing `s3:GetObject` on `snapshots/*` only from `aws:SourceIp` `129.114.0.0/16`, the TACC block the BRC servers are in (prod 129.114.102.29, dev 129.114.102.31).
- **No listing:** the policy grants no `s3:ListBucket`.
- **Write:** only the publishers' credentials.
- **Versioning on,** so a deleted snapshot can be restored by hand.
- **Never delete a published snapshot.** `IfNoneMatch` stops an overwrite but not a delete followed by a new upload under the same build ID, and every release pinning that ID, including rollback targets, would then fail its checksum and serve no gene data. To withdraw a snapshot, publish a new build and release a new pin.
- **Server access logging on.** Refused requests are logged with their source address, so the servers' real outbound address can be confirmed without logging in to them, and the allowlist narrowed to it.

The snapshots hold only public NCBI data; the allowlist keeps anonymous traffic, and the transfer cost it brings, off the bucket. Moving to the Jetstream2 bucket is a new pin pointing at the new URL, released like any other; the publish command's `snapshot_url` is the one AWS-specific part to change (its docstring says how).

| Bucket                      | Region      | Account                          | Access logs                                                     |
| --------------------------- | ----------- | -------------------------------- | --------------------------------------------------------------- |
| `cc-brc-gene-snapshots-dev` | `us-east-1` | Clever Canary dev (708377107803) | `cc-brc-gene-snapshots-dev-logs/gene-snapshots/`, kept 180 days |

All four S3 public-access blocks are on: S3 doesn't count a policy limited to an IP range as public. The bucket also denies requests not over TLS, encrypts with SSE-S3, and has ACLs off. Bucket names here have no dots, because the servers download from `https://<bucket>.s3.<region>.amazonaws.com/`, which S3's certificate covers only for names without them.

## Local development

The gene data store serves only the servers, so a developer builds a snapshot from NCBI's public files instead. From the repository root, with the catalog build's Python dependencies installed (see the [README](../../../README.md#setup)):

```bash
uv run python -m catalog_build.genes.build_gene_snapshot --out ~/genes.duckdb
```

Add `--downloads ~/ncbi-genes` to keep NCBI's files, so the next build doesn't download them again.

Then set `GENE_SNAPSHOT_PATH` to the file's absolute path in `backend/api/.env`, and run the API outside Docker (`uv run uvicorn app.main:create_app --factory`): `docker-compose.yml` doesn't mount the file into the container. The health check shows `"source": "local"`.

## Tests

The backend's tests read a small gene snapshot kept as text in `backend/api/tests/data/gene_snapshot/`: sixteen of 3D7's genes and SARS-CoV-2's ORF1ab, exported with DuckDB's `EXPORT DATABASE` and imported into a temporary file when the tests start. It is a copy of the build's output at one point in time, so a change to the snapshot's tables or columns needs it exported again (it still declares the keys that snapshots now leave out, which the API doesn't read); changing `SCHEMA_VERSION` without doing so fails the backend's tests, which is the reminder. To export it again, build a snapshot (see [Local development](#local-development)) and, from `backend/api`, run `uv run python scripts/export_test_gene_snapshot.py <file>`; the script lists the genes kept and what each is there to test. Gene search's tests also run against the whole of 3D7 when `GENE_SNAPSHOT_3D7_PATH` names a snapshot that has it. The build's own tests are in `catalog/py_package/tests/test_genes_build_gene_snapshot.py`.

## Not yet

- **Older-update check.** The contract's check that a pin never names a snapshot built from an older provenance database update than the one it replaces comes with the real build; the temporary snapshots have no update.
- **Jetstream2 bucket.** The AWS bucket above is a stand-in until the gene data store's bucket on Jetstream2 exists. Then: create it with the same access rules (Jetstream2's Ceph store supports bucket policies; check `aws:SourceIp`), give the publish command an `--endpoint-url` and a path-style URL in `snapshot_url`, publish, and release the new pin. The AWS buckets can be deleted once no release in use pins them.
