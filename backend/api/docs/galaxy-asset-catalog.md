# Galaxy asset catalog

How files that Galaxy workflows make for an assembly -- alignments, coverage tracks, stats -- get listed on brc-analytics.org and served to viewers and downloads.

## Why

We want Galaxy to be the engine that generates the data the site shows. A curated set of workflows runs as a BRC service account and produces files per assembly; eventually a user can ask for "X for genome Y", which queues a run, and the result shows up on that assembly's page.

Galaxy already stores those outputs, keeps them, serves them with range requests, and records how each one was made. So the bytes stay in Galaxy. What the site adds is a catalog over them: which runs we stand behind, for which assembly, under which stable names, with sizes and checksums to hold Galaxy to. It is a veneer over Galaxy-managed data, not a second data store, and the backend never downloads or proxies the files.

The gene snapshot ([release design](../../../catalog/docs/gene-catalog/gene-snapshot-release-design.md)) solves a different problem. It is one DuckDB file per release, built on a developer's machine, put in an S3 store that guarantees it is never overwritten, and named by a pin in the repo that the servers download at startup. That fits one file the API itself reads. Per-assembly assets are many files across many assemblies and producers, made by Galaxy rather than a build step, and read by browsers rather than the API. A pin per file would not scale, and the site needs to list what exists for an assembly. So assets get a catalog of manifests instead.

The catalog borrows the release model for now: manifests live in the repo and are released with the code, so a new bundle goes through a pull request and dev before production, and rollback brings its manifests with it. That is fine for a handful of curated bundles. When runs come from user requests, the same records move to a runtime catalog (Postgres) that doesn't need a redeploy.

## How to add organisms, genes, workflows, and data

BRC Analytics has two catalogs that work together: the **entity catalog** (`catalog/`, static JSON built from NCBI + curated YAML) describes _what exists_ (organisms, assemblies, user-launchable workflows), and the **Galaxy asset catalog** (`backend/api/app/data/assets/`) describes _what Galaxy has computed for them_ (tracks, alignments, lifted annotations, gene selection reports).

| What you want to add                                                | Where it lives                                                                    | How to add it                                                                                                                                                                                              | Surfaces automatically?                                                                                                                                                                                                                       |
| ------------------------------------------------------------------- | --------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Organism or genome assembly**                                     | `catalog/source/organisms.yml`, `catalog/source/assemblies.yml`                   | Edit source YAML, then run `npm run build-brc-from-ncbi && npm run build-brc-db` (see `catalog/README.md`).                                                                                                | Yes -- appears on Organisms/Assemblies pages and becomes eligible for asset publishing immediately (FASTA + GTF resolved from UCSC GenArk).                                                                                                   |
| **User-launchable Galaxy workflow**                                 | `catalog/source/workflows.yml`, `catalog/source/workflow_categories.yml`          | Add the IWC/Galaxy workflow entry, then run `npm run build-brc-db`.                                                                                                                                        | Yes -- appears in "Select a Workflow" on organism and assembly pages.                                                                                                                                                                         |
| **Searchable genes (gene catalog)**                                 | DuckDB gene snapshot (`catalog/docs/gene-catalog/`)                               | Built via `catalog_build.genes.build_gene_snapshot` and pinned per release.                                                                                                                                | Yes -- enables gene search and `/data/genes/detail?uid=...`.                                                                                                                                                                                  |
| **New precomputed asset workflow (a producer)**                     | `backend/api/app/data/assets/workflows/<id>.gxwf.yml` and `producers/<id>-v1.yml` | Pin the `gxformat2` workflow, declare `scope` (`assembly` or `gene`), `inputs`, `outputs`, and optional `property_extractor` + `properties` (see recipe below).                                            | API, resolver URLs, RO-Crates, and scalar `properties` are automatic; standard track formats (`bigwig`, `gff_tabix.gz`, `paf`) appear in `GenomeBrowser`/`Synteny` automatically; custom JSON reports (like HyphAeon) add a viewer component. |
| **Data for an existing producer (another assembly, pair, or gene)** | `backend/api/app/data/assets/bundles/<ACC>/`                                      | **No code changes.** Add items to a batch YAML under `app/data/assets/batches/` in a PR; CI (see below) runs `publish_assets.py batch` with the publishing account and opens a PR with the manifest JSONs. | Yes -- picked up on next deploy by the API, viewers, and downloads.                                                                                                                                                                           |

### Who runs rebuilds and publishes?

Nobody should share a Galaxy service-account API key across personal machines:

- **Entity catalog (`organisms`, `assemblies`, `workflows`):** Needs no secrets. Anyone can edit `catalog/source/*.yml` and run `npm run build-brc-from-ncbi && npm run build-brc-db` locally in a PR, and `.github/workflows/update-catalog.yml` already runs `build-brc-from-ncbi` on a weekly schedule / `workflow_dispatch` and opens a PR automatically.
- **Galaxy asset publishing (`bundles/<ACC>/*.json`):** Published outputs must live in one BRC publishing account on `usegalaxy.org` (pinned to `corral4` so datasets aren't age-purged or tied to an individual's personal quota/history). The intended team flow is CI-triggered with **zero shared keys**:
  1. A contributor opens a PR adding items to a batch YAML under `app/data/assets/batches/` (or adding a new producer). CI validates the batch with `publish_assets.py batch --dry-run` using no secrets.
  2. Once merged (or triggered via `workflow_dispatch` by a maintainer), a GitHub Actions workflow (`publish-assets.yml`, holding `BRC_ASSET_GALAXY_API_KEY` as a repo/environment secret) runs `publish_assets.py batch --outputs-object-store corral4 --intermediate-object-store corral4-scratch`, verifies with `check --deep`, and opens a PR with the new manifests.
  - **Current status:** `publish-assets.yml` is not added yet (pending the dedicated `usegalaxy.org` publishing account and `corral4` setup in "Before this runs on a real server" below), so today `publish_assets.py` is run manually by an operator or against a local/test Galaxy with `--bundles-dir`.
  - **Later (user requests):** Once the runtime catalog moves to Postgres, signed-in users submit ad-hoc runs under their own Galaxy/Keycloak token (or approved runs go through the backend worker), replacing manual CLI/batch publishes.

### Adding a new asset producer (step by step)

1. **Pin the workflow:** Place a self-contained `gxformat2` file at `backend/api/app/data/assets/workflows/<id>.gxwf.yml` with exact `tool_id` and `tool_version` on every step.
2. **Register the producer:** Add `backend/api/app/data/assets/producers/<id>-v1.yml`:
   - Set `scope: assembly` (default, omit for assembly/pairwise producers) or `scope: gene` (for single-gene producers like `hyphaeon-selection`).
   - Declare `inputs`: use `source: assembly_fasta`, `source: compared_assembly_fasta`, or `source: compared_gene_model_gtf` for catalog-bound inputs Galaxy fetches automatically, or `source: operator` (default) for files/URLs passed via `--input`.
   - Declare `outputs` with fixed `role`, `filename`, `datatype`, and optional `index`.
   - Optionally declare `property_extractor` + `properties` to compute scalar summary metrics (`integer`, `number`, `string`, `boolean`, `string_list`) stamped onto both the bundle manifest and the Workflow Run RO-Crate as Schema.org `PropertyValue` nodes.
3. **Add a property extractor (optional):** If the producer declares `properties`, add a deterministic function in `backend/api/app/services/asset_properties.py` and register it in `EXTRACTORS`.
4. **Test & run:** `pytest backend/api/tests/test_asset_registry.py` validates the YAML, workflow labels, and extractor roles without talking to Galaxy. Then run `scripts/publish_assets.py run` or `batch` (below) to publish bundles.

### Adding data for another assembly, pair, or gene (no code changes)

```bash
# Single assembly (genome fetched automatically from UCSC GenArk):
uv run python -m scripts.publish_assets run --producer read-coverage --version 1 \
  --assembly GCF_009858895.2 --input reads=reads.fastqsanger

# Pairwise comparison (both genomes + donor GTF fetched automatically):
uv run python -m scripts.publish_assets run --producer annotation-liftover --version 1 \
  --assembly GCA_900093555.2 --compare-to GCF_000002415.2

# Single gene (keyed by deterministic gene_uid matching the gene snapshot):
uv run python -m scripts.publish_assets run --producer hyphaeon-selection --version 1 \
  --assembly GCA_900093555.2 --gene PVP01_0104700 \
  --input codon_alignment=PVP01_0104700.codon.fa
```

For multiple assemblies, pairs, or genes at once, list them in a YAML batch file (`assembly`, optional `compare_to` or `gene`, and any operator `inputs`) and run `scripts/publish_assets.py batch <batch.yml>`.

### What about multi-species clade workflows?

Today's subjects cover one assembly, a pair (`compared_to`), or one gene (`gene`). Adding multi-species clade pipelines next (such as Rico's `multiz-tba` / `multiz-roast` workflows) extends `Subject` with an assembly-set subject and adds a collection input binding -- the producer YAML, publishing checks, RO-Crate provenance, and batch flow stay the same.

## Terms

- **Producer:** one version of a pinned Galaxy workflow, with the inputs it takes and the outputs it publishes, each under a fixed role and filename.
- **Bundle:** one run of a producer for one assembly (or, for a producer that compares two, for one assembly compared with another): every file it publishes, plus the run's Workflow Run RO-Crate. A bundle is published all at once or not at all.
- **Manifest:** the JSON record of one bundle, written by the publisher.
- **Recipe hash:** the sha256 identifying a producer version run on particular inputs. It is part of the bundle id.
- **Run hash:** the sha256 identifying the Galaxy invocation a bundle came from. It is part of the bundle id too, so no two publications ever share an id.
- **Resolver:** the API routes that redirect stable file URLs to the files' Galaxy URLs.

Code: models in `app/models/assets.py`; the registry in `app/services/asset_registry.py` and the bundles dir's layout and manifest I/O in `asset_store.py`; the catalog in `asset_catalog.py`, the publisher in `asset_publisher.py` with its Galaxy client in `asset_galaxy.py`, batches in `asset_batch.py` and the check in `asset_check.py` beside it; routes in `app/api/v1/assets.py`; the CLI in `scripts/publish_assets.py`. Data is under `app/data/assets/`.

## Producers and the registry

Each producer version is a YAML file in `app/data/assets/producers/`, named `<id>-v<version>.yml`:

```yaml
id: read-coverage
version: 1
title: Read alignments and coverage
workflow:
  file: workflows/read-coverage.gxwf.yml # relative to app/data/assets/
inputs:
  - label: genome
    datatype: fasta
    source: assembly_fasta # the bundle's assembly's genome; see below
  - label: reads
    datatype: fastqsanger
outputs:
  - label: alignments
    role: alignments
    filename: alignments.bam
    datatype: bam
    index:
      metadata_file: bam_index
      filename: alignments.bam.bai
  - label: coverage
    role: coverage
    filename: coverage.bw
    datatype: bigwig
  - label: mapping_stats
    role: mapping-stats
    filename: mapping-stats.tsv
    datatype: tabular
```

The workflow is a gxformat2 file in the repo, with tool ids and versions pinned. Loading the registry checks that the file is there and declares every input and output label the producer names. Subworkflow steps are fine: Galaxy runs each as an invocation of its own, and the publisher follows the steps' `subworkflow_invocation_id`s to wait on their jobs too. Inputs and outputs are matched by workflow label, never by step position. An index comes from one of the output dataset's metadata files (a BAM's `bam_index`), so it needs no step of its own.

An input is given by whoever runs the producer unless it says where it comes from. `source: assembly_fasta` binds it to the bundle's own assembly: the publisher doesn't take it as an argument but has Galaxy fetch the assembly's genome from the URL the site already uses for a workflow's `ASSEMBLY_FASTA_URL` (`assembly_fasta_url` in `app/services/catalog_data.py`, UCSC's GenArk hub `.fa.gz`). Such an input's datatype must be `fasta`: the hub serves gzip, and the publisher has Galaxy unpack it on upload, since the tools take plain FASTA and Galaxy's implicit conversion would run a job the workflow doesn't pin. Without the binding the accession is only a label, and a mistyped one would put a bundle made from one genome on another assembly's page.

A producer can compare the assembly with another one. An input with `source: compared_assembly_fasta` is the compared assembly's genome, fetched the same way from the same function's URL for that accession, and is `fasta` for the same reason. Such a producer's bundles name both assemblies (`subject.compared_to`, below), and `run` and `publish` take the other one as `--compare-to`. The bundle belongs to its assembly, which is the side the producer treats as the reference, so A compared with B and B compared with A are different bundles.

Bump `version`, as a new file, whenever the workflow, its tools or its parameters change. The version is what stands for all of those in the recipe hash, so a change without a bump would publish different outputs under the same identity.

In Galaxy, the publisher finds the producer's workflow by the tag `brc-asset-<id>-v<version>-<hash>`, where the hash is the first 12 hex digits of the sha256 of the workflow file's bytes, and imports the file with that tag if no workflow carries it. So a file edited without a version bump gets a fresh import rather than reusing the old one. The file is read once for both the tag and the import, so an edit made mid-lookup can't land under the old tag. Only workflows the publishing account owns count: the lookup asks Galaxy to leave out workflows shared with or published to the account and checks each one's owner, and an invocation of another account's workflow is refused at publish, since anyone can tag a workflow and share it. A tagged workflow that has been edited in Galaxy (it has more than the one version it was imported as) isn't reused either, and an invocation of one is refused at publish. Nothing compares a tagged workflow's steps with the file beyond that: the tag, the single version and being owned by the publishing account are what pin it. Tool versions are Galaxy's to check: `run` invokes with `require_exact_tool_versions` (Galaxy's API default, stated so it can't change under us), and Galaxy then refuses to start the invocation unless every version the workflow pins is installed, the tools of its subworkflows included. The publisher doesn't compare the jobs' tools with the file afterwards. An invocation started some other way as the publishing account, from the UI or another client without that flag, could run another installed version of a step's tool and isn't re-checked at publish; that's accepted, since only the publishing account can start one.

## Bundles and manifests

A manifest lives at `app/data/assets/bundles/<accession>/<bundle_id>.json`. Nobody edits one by hand. The fields:

- `schema_version` (1), `bundle_id`, `published_at`.
- `producer`: `id` and `version`.
- `subject`: the `assembly` accession, plus optionally either `compared_to` (for a producer that compares two assemblies) or `gene` (`locus_tag` and deterministic `gene_uid`, for a `scope: gene` producer). Unset fields are omitted rather than written as `null`, so `schema_version` stays 1. A manifest's `compared_to` or `gene` must match its producer's scope, and a subject can't carry both.
- `recipe`: per input label, the dataset's `sha256`, `size` and `source`, and the `recipe_hash`. The source is the URI Galaxy fetched the input from (its `sources[].source_uri`), or for an uploaded file, the dataset's name, which `run` sets to the file's name: never a local path. A URI with a user name, password, query or fragment is refused: at `run` for one given as an `--input`, before anything is sent to Galaxy, and at `publish` for any input. A signed URL carries its credential in the query, and the run's RO-Crate, which is published with the bundle, records the URI Galaxy fetched in full, so leaving the query out of the manifest alone wouldn't keep it private. An input behind a `?download=1`-style URL needs a URL without the query, or a local copy given as a file. The source isn't part of the recipe hash, so the same bytes from another place are the same recipe; for an assembly's genome the URL check under Publishing is what ties the input to its accession.
- `galaxy`: the `base_url`, and the `invocation_id`, `history_id` and `workflow_id` (the invocation's workflow version) of the run.
- `files`: per output, its `role`, `filename`, `datatype`, `dataset_id`, `url` (Galaxy's anonymous display URL), `size` and `sha256`, and an optional `index` with its own `filename`, `url`, `size` and `sha256`.
- `ro_crate`: the run's RO-Crate, in the same shape as a file, kept in the run's history as a public dataset.

The bundle id is `<producer>-v<version>-<accession>-<first 12 hex digits of the recipe hash>-<first 8 hex digits of the run hash>`, for example `read-coverage-v1-GCF_009858895.2-7de8c9abc64d-b70aae62`. The recipe hash is the sha256 of the canonical JSON of the producer id and version and each input's sha256 and size. The run hash is the sha256 of the canonical JSON of the manifest's Galaxy `base_url` and `invocation_id`. Bundle ids are persisted and cited, so those canonical forms never change. Loading a manifest recomputes all of them and refuses one that doesn't match, and checks it against its producer: the same inputs, for each output the same role, filename, datatype and index, and each genome input recorded as fetched from the URL its accession (`assembly` or `compared_to`) names. The compared assembly isn't in the bundle id: the compared genome's digest is in the recipe hash, so two comparisons already get different ids, and that last check stops a manifest edited to name another `compared_to` from loading. A comparison's manifest lives under its `assembly`'s directory only. That check compares against `assembly_fasta_url` as it is when the manifest is loaded, so the URL's form is frozen along with the hashes' canonical forms: a manifest whose genome was fetched from a URL the function no longer returns is logged and skipped, and its bundle disappears from the catalog.

A bundle is immutable once released. Its id names its inputs and the run that made them, its files are Galaxy datasets, which Galaxy doesn't rewrite once finished, and its manifest records each file's size and sha256. A bundle id is never reused: the publisher refuses to publish a run whose manifest already exists, `--force` or not, and writes each manifest so that it can't land on top of another (it writes a temporary file and hard-links it into place, which fails if the name is taken, so of two publishers racing on one run, the second fails rather than replacing the first). That matters because the site and RO-Crates cite bundle-id URLs.

Running the same producer version on the same inputs again is refused as already published, whichever Galaxy or invocation the existing bundle came from. `--force` publishes the new run anyway, as a new bundle beside the old one, which it then supersedes as the newest. Publishes of one recipe take turns, `--force` or not: each holds a lock file, `.<producer>-v<version>-<recipe hash>.lock` in the assembly's bundles dir, from its recipe check until its manifest is written or it fails, and a second publish of that recipe meanwhile is refused (exit status 1) rather than passing the same check. A lock is never broken automatically, since a publish can hold one for hours; one older than a day is reported as most likely left by a publisher that died, to be removed by hand once nothing is publishing that recipe. A producer version re-run on other inputs (a newer read set, say) is likewise a new bundle beside the old one, no `--force` needed.

## Publishing

`scripts/publish_assets.py` runs a producer and publishes the result. From `backend/api`, with `GALAXY_URL` (Galaxy's base URL, without `/api`; not the backend's `GALAXY_API_URL`) and `GALAXY_API_KEY` set to the publishing account's. `GALAXY_URL` can't carry a `user:password@`: it would end up in every file URL in the manifest, and would let the anonymous checks authenticate. Manifest URLs are refused with one too, and the anonymous client won't follow a redirect to one.

The publisher talks to Galaxy through a small client of its own (`asset_galaxy.py`) rather than the backend's Galaxy service, which the Logan search uses, or bioblend underneath it: the CLI is synchronous where that service is async and tied to the backend's settings and cache, the key travels only in a header so it never reaches a URL, log line or error message, the anonymous checks need a client that shares nothing with the keyed one and can bound a ranged read, and the tests drive all of it through an httpx `MockTransport` with no Galaxy running.

```bash
uv run python -m scripts.publish_assets run --producer read-coverage --version 1 \
  --assembly GCF_009858895.2 --input reads=sars2_reads.fastqsanger
uv run python -m scripts.publish_assets publish --producer read-coverage --version 1 \
  --assembly GCF_009858895.2 --invocation <invocation id>
```

Both commands refuse an accession that isn't in the BRC assembly catalog, read the way the backend reads it from `CATALOG_PATH`, or from the repo's `catalog/output/` when that isn't set. For a producer that compares two assemblies, both take `--compare-to ACC` as well: it's required for such a producer and refused for any other, it can't be the `--assembly`, and it must be in the BRC catalog too. All of that is checked before anything is asked of Galaxy.

`run` creates a history named for the run, uploads each input it is given (a local file or a URL Galaxy fetches) with its declared datatype, no sniffing and no unpacking, and the assembly-bound ones from their URL, unpacked, then gets Galaxy's sha256 of each, and works out the recipe hash. If that recipe is already published it stops there, before invoking anything, unless `--force`. Otherwise it invokes the workflow, by input label, passing `--intermediate-object-store` and `--outputs-object-store` through as Galaxy's `preferred_intermediate_object_store_id` and `preferred_outputs_object_store_id`, then publishes as below. `publish` does the same for an invocation that already ran.

Publishing checks, in order:

1. **Every job is ok.** Galaxy reports an invocation `completed` even when one of its jobs errored, so the publisher waits for the invocation, and the invocation of each of its subworkflow steps, to be scheduled and every job to finish, then fails, naming the jobs, unless every job and every output dataset is ok. A paused job counts as failed: it is waiting on one that failed and will never run.
2. **It's the producer's workflow.** An invocation of a workflow without the tag for this producer version and workflow file, or of a tagged workflow edited in Galaxy since it was imported, is refused.
3. **The recipe.** The invocation must have been given exactly the producer's inputs: an extra input (an optional one the producer doesn't declare), any input parameter, or any tool parameter set at invocation time (Galaxy keeps those on the invocation's saved request, not on the invocation) is refused, since each could change the outputs without changing the recipe. An input bound to the assembly, or to the compared assembly, must have been fetched from exactly the URL its accession names: Galaxy records that as the dataset's `sources[].source_uri`, so an uploaded genome, one fetched for another accession, or the two genomes swapped, is refused. `run` refuses an `--input` for such a label outright, and fetches it from that URL, unpacked. The bundle id is computed from the inputs' hashes and the invocation. A manifest for this run stops the publish (exit status 3), always; one for the same recipe from another run stops it unless `--force`.
4. **The outputs.** Every declared output label is present, ok, of the declared datatype, and has its index metadata file.
5. **Checksums.** A file's sha256 comes from Galaxy's dataset hash API, which the publisher asks Galaxy to compute if it hasn't. Galaxy keeps no hash of metadata files, so an index is downloaded with the publishing account's key and hashed.
6. **The RO-Crate.** The invocation is exported as a Workflow Run RO-Crate (`prepare_store_download` with `rocrate.zip`), metadata only: with the files included it repeats every dataset's bytes, inputs and intermediates too (54 MB for a 23 MB BAM run), and each published file already has its own URL and checksum in the manifest. Before it's uploaded, the publisher strips each job record in its `jobs_attrs.txt` of `command_line`, `tool_stdout`, `tool_stderr`, `job_stdout`, `job_stderr`, `job_messages` (which quote the streams), `traceback`, `object_store_id` and `object_store_id_overrides`. The crate carried command lines and job output, which Galaxy doesn't show its own users (by default only admins see a job's command line and traceback), and it's published for anyone to read. Parameters (`params`, `tool_state`) stay, even where one names a server path. Galaxy's import reads each stripped key with `.get`, so the crate still imports. Galaxy also appends a job's stdout and stderr to its outputs' `info`, so each dataset record's `info` in `datasets_attrs.txt` and `datasets_attrs.txt.provenance` is blanked to an empty string; it's kept as a key because the import reads it unconditionally. With `include_files` false the dataset records carry no `file_name` or `extra_files_path`, and nothing else in the export carries server paths, command lines or job output. The rewrite keeps every zip entry in order with its compression, rewrites only those three files, and refuses the publish if the export isn't a zip that opens or one of them isn't a JSON list of objects. The stripped crate is uploaded back into the run's history, in the object store the run's outputs were sent to (the invocation's `preferred_outputs_object_store_id`, if it had one), and Galaxy's hash of it must match the stripped bytes.
7. **Public, as anyone sees it.** Only now, with every check that doesn't need public access passed and the manifest built and checked against its producer, is anything made public. Each output and the crate get `remove_restrictions`. A history's default permissions don't reliably reach workflow outputs (outputs inherit their inputs' restrictions; that's from reading Galaxy's source, not tested), so each dataset is opened explicitly. Then, with a client that carries no key or cookie, each file and index must answer HEAD with 200 and Content-Length equal to its size, and a `Range: bytes=0-0` GET with 206 and `Content-Range: bytes 0-0/<size>`. That GET is streamed: its body is read only on a 206, and then only a few raw bytes of it (nothing is decompressed), so a server that ignores the range can't make the publisher download the file. Each read of that body is cut short at the probe's overall deadline, so a server that sends a byte and then stalls can't hold it past that.

Only then is the manifest written, atomically and never over another. A failure at any step writes nothing. A failure in steps 1 to 6 leaves every dataset as it was; a failure of the anonymous probes in step 7 leaves the datasets public, since they were opened just before. The publisher doesn't try to restore their permissions: on the servers it targets new datasets are public by default (Galaxy's own default), so a failed publish rarely exposes anything that wasn't already public. Once the cause is fixed, `publish` on the same invocation runs every step again. Then commit the manifest in a pull request.

Both commands write to `app/data/assets/bundles/` unless `--bundles-dir` names another directory. The already-published check looks in the same directory.

### Batches

The first bundles will be curated: we pick producer and assembly sets worth having and run them ourselves. `run` does one subject at a time, so `batch` runs a list of them, can be run again after a failure without redoing what finished, and says what happened to each.

A batch file names one producer version and its items. Each item is an `assembly`, a `compare_to` for a producer that compares two, and any `inputs` the operator gives, by label, as for `run`'s `--input` (a relative path is taken from the batch file's directory). An example is `app/data/assets/batches/example-genome-alignment.yml`:

```yaml
producer: genome-alignment
version: 1
items:
  - assembly: GCA_900093555.2 # PvP01
    compare_to: GCF_000002415.2 # Sal-I
  - assembly: GCA_900093555.2
    compare_to: GCA_914969965.1 # PvW1
```

```bash
uv run python -m scripts.publish_assets batch batch.yml --bundles-dir /tmp/brc-bundles \
  [--rerun] [--dry-run] [--summary summary.json]
```

Every item is checked first, with the same function `run` uses: the producer must be registered, the accessions in the BRC catalog, `compare_to` given exactly when the producer compares, no input given for a label bound to an assembly, every other input given and either a file or a recordable URL. Two items with the same subject are refused too. Any bad item refuses the whole file, listing every problem, before Galaxy is asked anything.

An item is skipped when its subject (`assembly`, and `compare_to`) already has a bundle from this producer version in the bundles dir, whatever inputs that bundle came from. Checking the full recipe instead would mean uploading every item's inputs to Galaxy to hash them, which is the work a re-run after a failure is meant to avoid, so a fully published batch run again makes no request to Galaxy at all. The cost is that, for a producer with operator inputs like `read-coverage`, a batch can't hold two read sets for one assembly, and a new read set for an assembly that already has a bundle needs `--rerun` or a `run`. A manifest named for the producer version and assembly that doesn't load fails its item rather than guessing whether it's the same subject. `--rerun` runs every item anyway, with `--force`, so each publishes a new bundle beside any old one.

The rest go through the same `run` and `publish` as the commands of those names, on one Galaxy client and one thread. The producer's workflow is found or imported once before any item starts, so a workflow Galaxy can't take fails every item before any inputs are uploaded. Then every item's inputs are uploaded and its workflow invoked, so Galaxy runs the invocations side by side, and only then is each waited on and published in turn. Items have different subjects, so different recipes, and never contend for a recipe lock. One item's failure, expected or not, at either step, never stops another. An item whose recipe turns out to be published already (by another batch since the plan was made, say) is reported as skipped once its inputs are hashed, before anything is invoked; one published while its own run ran is skipped at publish, with its invocation id kept.

The batch's own log lines name the item they're about, and the publisher's lines for an item follow its. At the end, one line per item says whether it was published (with its bundle id), skipped (with the existing bundle's id) or failed (with the error, and the invocation id if the workflow was invoked, to finish it with `publish --invocation` once the cause is fixed), then a count. `--summary` writes the same as JSON, `--dry-run` included. The exit status is 1 if any item failed. A batch interrupted with Ctrl-C stops there and still reports: an item not yet published has failed as `interrupted`, with its invocation id if Galaxy had answered its invoke, so it can be finished the same way rather than run again (one interrupted while its invoke was in flight may have been invoked anyway; its id is in the `Invoked ... as invocation ...` log line if that was printed). Once it has reported, an interrupted batch still ends as interrupted rather than exiting 1, so a shell loop over batch files stops there too. `--dry-run` reads the batch file and the bundles dir and prints what would run and what would be skipped, without Galaxy. Galaxy's settings are only needed when something runs.

A real batch against the local Galaxy, three _P. vivax_ comparisons with one already in the bundles dir and a stale recipe lock planted for another:

```
item 1  GCA_900093555.2 vs GCF_000002415.2  skipped: already published as genome-alignment-v1-GCA_900093555.2-df573e0ac21c-5bd5133f
item 2  GCF_000002415.2 vs GCA_914969965.1  published: genome-alignment-v1-GCF_000002415.2-7d72cfceda31-6f677b6c
item 3  GCA_900093555.2 vs GCA_914969965.1  failed: .../.genome-alignment-v1-a9be7809....lock was taken 48 hours ago, so the publish that took it most likely died; if no publish of this recipe is running, remove it and try again (invocation 0c5ffef6d88a1e97; once fixed, finish it with publish --invocation 0c5ffef6d88a1e97)
3 items: 1 published, 1 skipped, 1 failed
```

With the lock removed and item 3 finished by `publish --invocation 0c5ffef6d88a1e97`, the same batch again reported all three skipped and made no request to Galaxy.

## Serving

The API reads every manifest at startup. A manifest that fails to load (invalid JSON, not UTF-8, or failing any check) is logged and skipped, and a producer file that fails leaves the catalog empty rather than stopping startup, so one bad file can't take the API down; `test_shipped_manifests_are_all_valid` loads the shipped ones strictly, so CI catches it first. Routes are under `/api/v1/assets`:

- `GET /assemblies/{accession}`: the assembly's bundles, by producer, each with its latest bundle id and all its bundles, latest first. A producer that compares assemblies has one entry per comparison, and a comparison is listed under both its accessions. Each entry carries `assembly` and `compared_to` (null for a producer that compares nothing), the subject of every bundle in it, and `side`, which of the two the requested accession is (`assembly` or `compared_to`). Latest is always within one entry, so two comparisons are never mixed. Gene-scoped bundles are intentionally excluded here so assemblies with thousands of genes stay compact.
- `GET /genes/{gene_uid}`: the gene-scoped bundles published about one gene (canonical lowercase hyphenated UUIDv5), by producer, with their own `/files/genes/{gene_uid}/{producer}/v{version}/{filename}` and `/files/genes/{gene_uid}/{producer}/latest/{filename}` resolver routes.
- `GET /bundles/{bundle_id}`: one manifest.
- `GET` and `HEAD` on the resolver forms below.

For gene-scoped reports that browsers need without Galaxy CORS (such as `hyphaeon-selection`), the gene API (`/api/v1/genes/{gene_uid}/selection` and manifest-only `/api/v1/genes/assemblies/{accession}/selection`) reads the small JSON report on the server, checks its recorded size and sha256, and serves it from a bounded LRU cache.

Latest means the highest producer version, then the newest `published_at`. Each file in a response carries both `url`, the direct Galaxy URL, and `stable_url`, the bundle-id resolver path relative to the host. Anything malformed or not published is a 404, never a 422 echoing the input back.

The resolver answers 302 to the file's, index's or RO-Crate's Galaxy URL, by filename, cached for as long as each form can't change:

| Form                                                  | Resolves to                         | Cache-Control           |
| ----------------------------------------------------- | ----------------------------------- | ----------------------- |
| `/files/bundles/{bundle_id}/{filename}`               | that bundle                         | `public, max-age=86400` |
| `/files/{accession}/{producer}/v{version}/{filename}` | that version's newest bundle        | `public, max-age=3600`  |
| `/files/{accession}/{producer}/latest/{filename}`     | the highest version's newest bundle | `public, max-age=300`   |

A producer that compares assemblies has its own version and latest forms, `/files/{accession}/{producer}/vs/{other}/v{version}/{filename}` and `/files/{accession}/{producer}/vs/{other}/latest/{filename}`, cached the same way. `accession` is the bundles' `assembly` and `other` their `compared_to`, so each comparison, in each direction, has its own; from the compared side's page, swap them, or cite the bundle id. Such a producer's bundles have no plain version or latest form, and an ordinary producer has no `vs` form: each answers 404.

The bundle-id form is the one the site and RO-Crates cite. Its content never changes, but its redirect is cached for a day rather than marked immutable, because where the files are served from may change (copying hot files off Galaxy, say) and a year-long cached redirect would keep pointing at the old place. Nothing moves files today: doing it would mean a deliberate rewrite of the file URLs in released manifests, the one exception to never editing them, and the bundle id would survive it, since it covers neither file URLs nor the files' checksums. A day is still long enough that a viewer's range reads go straight to Galaxy after the first redirect. The `v<N>` form isn't immutable, because a re-run on other inputs makes a newer bundle of the same version. HEAD is there because UCSC and other clients probe with it first; UCSC through the resolver hasn't been tried yet.

**The resolver must be on the site's own host.** In the browser test (igv.js 3.8.8 in Chromium against a local Galaxy), tracks addressed through the resolver on the page's own origin loaded, and the same tracks through a resolver on another origin failed with `status: 0`. A redirect from one cross-origin URL to another makes the browser send `Origin: null` on the second request, and Galaxy allows no CORS for `Origin: null`. That's inferred from the failure and Galaxy's origin check; the request headers weren't captured. The resolver is mounted under the site's own `/api/`, behind the same nginx as the frontend, so production is the working case. Don't link viewers to the resolver on another host.

Viewers can also skip the resolver and use `url` and `index.url` directly; the API returns them beside `stable_url` for that. Either way Galaxy needs to allow cross-origin reads (below). The browser test used `allowed_origin_hostnames`, which doesn't send `Access-Control-Expose-Headers`, so `Content-Range` wasn't readable cross-origin. That didn't stop igv.js: it read a 23 MB BAM through its index and rendered coverage. galaxyproject/galaxy#25165 exposes it, which JBrowse needs.

The browser caches the bundle-id redirect too. Over the whole test session the backend logged a single request for `alignments.bam`; every later range read went straight to Galaxy. So the resolver isn't a per-chunk hop for the bundle-id form. The `v<N>` and `latest` forms redirect again once their cache expires.

## Checking

```bash
uv run python -m scripts.publish_assets check [--deep] [--bundle ID] [--bundles-dir DIR]
```

Without a key, as anyone would, it checks every file, index and RO-Crate in every manifest: an anonymous HEAD must answer 200 with Content-Length equal to the recorded size. `--deep` also downloads each one and compares its sha256. Each manifest is also loaded and checked against the producer registry, as the API does at startup. It prints one line per problem and a summary, and exits 1 if there are any. A file made private, purged or changed shows up here before a viewer hits it. Nothing runs it on a schedule yet.

## Running it locally

The pilot producer, `read-coverage` v1, maps reads to the assembly's genome with minimap2, then makes a bigWig coverage track (deepTools bamCoverage) and per-contig mapping stats (samtools idxstats). The pilot runs it on SARS-CoV-2 (`GCF_009858895.2`, one 29,903 bp sequence), which is in the BRC catalog, small, and on the UCSC hub; it runs against a local Galaxy in about half a minute. It needs:

- A local Galaxy with the three tools at the versions the workflow pins: minimap2 2.31+galaxy1, deeptools_bam_coverage 3.5.4+galaxy0 and samtools_idxstats 2.0.8. (bamCoverage 4.0.0+galaxy1 fails in Docker on macOS: it writes a temp file under the host's temp directory inside the container.)
- To load tracks in a browser, a Galaxy with galaxyproject/galaxy#25165, or `allowed_origin_hostnames: localhost` in `galaxy.yml` on one without it.
- Reads: the pilot used 2,000 simulated 100 bp single-end reads as fastqsanger, drawn (seeded, with up to three substitutions each, either strand) from the hub's FASTA, uppercased since the hub soft-masks it. They aren't in the repo. The genome isn't an input: Galaxy fetches it from the hub.
- Internet access from Galaxy, to fetch the genome.

From `backend/api`, with a key for your local Galaxy:

```bash
export GALAXY_URL=http://localhost:8080 GALAXY_API_KEY=<your local key>
uv run python -m scripts.publish_assets run --producer read-coverage --version 1 \
  --assembly GCF_009858895.2 --bundles-dir /tmp/brc-bundles \
  --input reads=sars2_reads.fastqsanger
uv run python -m scripts.publish_assets check --bundles-dir /tmp/brc-bundles --deep
```

Use `--bundles-dir`: a local bundle's URLs point at localhost, so it doesn't belong in the shipped `app/data/assets/bundles/`, which the API serves on every deployment. No setting points the API at another directory; to serve local bundles, override the dependency, as the browser test did:

```python
app.dependency_overrides[get_asset_catalog] = lambda: AssetCatalog.load(
    Path("/tmp/brc-bundles"), strict=True
)
```

The second producer, `genome-alignment` v1, compares two assemblies. It aligns the compared assembly's genome (the workflow's `query` input, `source: compared_assembly_fasta`) to the assembly's own (`target`, `source: assembly_fasta`) with minimap2 2.31+galaxy1's `asm5` assembly-to-assembly preset, and publishes the PAF as role `alignment`, `alignment.paf`, Galaxy datatype `paf`. PAF is what JBrowse's synteny views read (its `PAFAdapter`), which can't read the bigChain files UCSC hubs carry. It needs only the minimap2 tool and internet access, and nothing but the two accessions:

```bash
uv run python -m scripts.publish_assets run --producer genome-alignment --version 1 \
  --assembly GCA_900093555.2 --compare-to GCF_000002415.2 --bundles-dir /tmp/brc-bundles
```

That's _P. vivax_ PvP01 against Sal-I: genomes of 30 and 28 MB, about 45 seconds against a local Galaxy, and a 501 KB PAF. Sal-I is `GCF_000002415.2` here, not the GCA accession: UCSC has no GCA hub for it, and the BRC catalog lists it by the GCF one.

The pilot run's manifest, and the PvP01 against Sal-I genome alignment's, are kept as test fixtures in `tests/data/assets/bundles/`. The catalog and check tests read them, and their URLs only resolve against the local Galaxy that made them. The publisher's tests run against a fake Galaxy and need neither.

## Before this runs on a real server

The code is done through the pilot; the Galaxy side isn't set up yet. On usegalaxy.org (try test.galaxyproject.org first):

- **CORS.** usegalaxy.org sends no CORS headers for any origin today, so no in-browser viewer can read from it. galaxyproject/galaxy#25165 (for 26.2) allows any origin to read public dataset bytes and indexes, without credentials, on the `display` and `metadata_file` routes, and exposes `Content-Range`. That's the route rather than `allowed_origin_hostnames`, whose middleware would refuse other sites' preflights on the landing endpoints. usegalaxy.org also serves those bytes through nginx's X-Accel-Redirect, which drops the CORS headers, so the playbook's internal location has to add them back.
- **A publishing account.** Separate from Logan's brc-bot, so asset runs and Logan searches don't share a quota, with unlimited quota (an admin quota on that user).
- **Object stores.** Outputs on `corral4`, which nothing age-purges; intermediates on `corral4-scratch`, which purges datasets older than 30 days, via `--outputs-object-store` and `--intermediate-object-store`. The local Galaxy has one object store, so these haven't been tried. The cleanup facts come from a local checkout of the usegalaxy.org playbook and should be confirmed against the deployed one.
- **The RO-Crate's known gaps.** It has no entry for the `.bai`; its FormalParameter names are dataset names rather than output labels; and its File entries carry no sha256. The manifest covers all three for now, but a crate meant to stand on its own needs them fixed in Galaxy's export. The publisher also strips job command lines, output streams, tracebacks and object store ids from it, and blanks the job output in datasets' `info` (see Publishing); a public export from Galaxy would ideally leave those out itself.
- **Tools.** Each producer's tools at the pinned versions on that Galaxy.

## Open questions

- Which workflows go first, for which assemblies, with which outputs (formats, sizes, indexes), and who uses them. This blocks the first real bundle.
- Whether producers run on usegalaxy.org or another instance.
- Recipe identity. Today it is the producer version plus input digests. Parameters and reference versions only count through a version bump, and for nondeterministic (LLM-based) producers a request's identity and its output's aren't the same thing.
- Withdrawing a published bundle, and what `latest` means then. Superseding one is a `--force` publish beside it, but nothing marks the old one withdrawn.
- Adopting runs that already exist rather than re-running them, and whether their provenance comes along.
- When to move from manifests in the repo to a runtime catalog: when user requests arrive, or when bundles outgrow a pull request each.
