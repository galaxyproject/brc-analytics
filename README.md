# brc-analytics

## Setup

Using the Node.js version pinned in [`.nvmrc`](.nvmrc), run `npm install` in the root directory of the repository to install dependencies.

Python dependencies, for the catalog build and for the Python checks that the pre-commit hook runs, are managed with [uv](https://docs.astral.sh/uv/). [Install uv](https://docs.astral.sh/uv/getting-started/installation/), then run `uv sync` in the root directory to install them, along with Python 3.12 if it isn't already available. Do this before your first commit: the hook fails if uv is missing, and without a prior `uv sync` the first commit has to install the whole environment.

### Sites

The repository is an npm-workspaces monorepo hosting two standalone Next.js sites — **BRC Analytics** ([`sites/brc-analytics/`](sites/brc-analytics/README.md)) and **Genome Ark 2 (GA2)** ([`sites/ga2/`](sites/ga2/README.md)). Both build from their own `pages/` and import shared, site-agnostic code from the `@repo/shared` workspace package ([`packages/shared`](packages/shared)). Each site has its own `:brc` / `:ga2` scripts; the two commands in each pair are counterparts.

### Typechecking

The app is written with TypeScript and Next.js. Run `npm run typecheck` (`tsc --noEmit`) to type-check the whole workspace — both sites and the shared package. Next generates local-only route type definitions under each site's `.next` during a build; if an editor reports stale type errors from there, running that site's build (e.g. `npm run build-local:brc`) regenerates them.

## Using the development server

The app can be run for development using `npm run dev:brc` (BRC) or `npm run dev:ga2` (GA2), and accessed at `http://localhost:3000`.

Gene pages (`/data/genes`) are behind the `demo` feature flag: open any page with `?demo=true` once to turn it on in that browser. They read from the backend API at `http://localhost:8000`, which needs gene data; see [Gene data (local)](backend/api/README.md#gene-data-local).

## Building the app locally

Build with `npm run build-local:brc` (BRC) or `npm run build-local:ga2` (GA2), then serve the built app with `npm run start:brc` / `npm run start:ga2`, accessed at `http://localhost:3000`.

Run `npm run clean` to remove build artifacts (Next output, static exports, generated env/API/favicons, TS build info, Playwright results). It leaves `node_modules`, local `.env*.local` secrets, and fetched organism images untouched.

## Running the full stack with Docker

To run the complete application stack (frontend, backend API, and Redis):

```shell
./backend/docker-build.sh
```

This extracts the version from package.json, builds the Next.js frontend inside a container, and serves it via nginx at `http://localhost:8080`. The backend API is available at `/api/v1/`.

To stop the stack:

```shell
cd backend && docker compose down
```

Note: The backend uses `backend/api/.env.example` for default configuration. To customize settings, create `backend/api/.env` which will override the defaults. Settings that switch a feature on just by being present, like `DATABASE_URL` and `AI_API_KEY`, are commented out there and need to go in `backend/api/.env`.

# BRC Analytics Data Catalog

## Building the data source files

With the Python dependencies installed (see [Setup](#setup)), run the script:

```shell
npm run build-brc-from-ncbi
```

The npm scripts run Python through `uv run`, which keeps `.venv` in sync with `uv.lock` before each run.

## Building the catalog data

To build catalog data for use by the app, run the script:

```shell
npm run build-brc-db
```

## Adding new assemblies

The list of assemblies is defined in the YAML file `catalog/source/assemblies.yml`. Assemblies are labeled
with comments specifying the species name (as defined by NCBI), and sorted alphabetically by species.

To add a new assembly, add a new list item to the `assemblies` entry in the YAML, labeled and sorted as appropriate,
consisting of a dictionary with a single entry, `accession`, specifying the assembly's accession.

For instance, to add a new assembly for _Anopheles gambiae_ with the accession `XXX_000000000.0`, add this line below
the `# Anopheles gambiae` comment:

```yaml
- accession: XXX_000000000.0
```

### Updating workflows

Run

```shell
npm run iwc-manifest-to-workflows-yaml
npm run build-brc-db
```

to fetch a list of current workflows from https://iwc.galaxyproject.org/workflow_manifest.json.
Only workflows for currently enabled categories are fetched.
If necessary, update parameters that require a reference genome id, fasta or gtf file to include the variable slot,
containing one of `ASSEMBLY_ID`, `ASSEMBLY_FASTA_URL`, `GENE_MODEL_URL`, `SANGER_READ_RUN_SINGLE` or `SANGER_READ_RUN_PAIRED`.
These values will be substituted with assembly-specific values at runtime.

## Editing the LinkML schemas

If the LinkML schemas in `catalog/py_package/catalog_build/schema` are edited, the derived JSON schemas and TypeScript definitions should be
updated
by running `npm run gen-schema`.

## Overview of automated checks on catalog content

The `run-checks` GitHub workflow performs checks to ensure that the catalog data and schemas are well-formed; this is
done by:

- Linting the schemas via `linkml-lint`.
- Converting the schemas to Python, to catch any errors that occur.
- Validating the catalog source files against their corresponding schemas.

## Release Process

This repository uses [Release Drafter](https://github.com/release-drafter/release-drafter) to automatically generate release notes based on PR titles and semantic versioning.

### Overview

The release process involves three main components:

1. **Release Drafter**: Automatically creates/updates draft releases based on merged PRs
2. **Publish Release Workflow**: Publishes the draft, deploys to production, and bumps main to the next version
3. **Version Display**: Shows build info in the UI footer using environment variables set at build time

### Branch Strategy

- **`main`**: Development branch, always contains the next version (e.g., `0.20.0`)
- **`production`**: Stable release branch, contains the current release (e.g., `0.19.0`)

This allows you to identify which environment you're looking at via the API version endpoint.

### Release Steps

#### 1. Verify Draft Release

```bash
# Check current draft releases
gh release list

# View the draft release details
gh release view v<VERSION> --json body,name,tagName,targetCommitish
```

#### 2. Publish the Release

```bash
# Identify the draft release tag from the list above (e.g., v0.19.0)
gh release list | grep "Draft"

# Publish using the workflow
gh workflow run publish-release.yml -f release_id=v0.19.0
```

The workflow automatically:

1. Merges `main` → `production` (triggers production deployment)
2. Publishes the release tag
3. Creates a PR to bump `main` to the next minor version (e.g., `0.19.0` → `0.20.0`)

#### 3. Merge Version Bump PR

After the workflow completes, merge the auto-created PR to update `main` to the next development version.

#### 4. Verify

```bash
# Check versions on deployed environments
curl -s https://dev.brc-analytics.org/api/v1/version | jq -c '{version, environment}'  # Next version (main)
curl -s https://brc-analytics.org/api/v1/version | jq -c '{version, environment}'      # Released version (production)
```

## E2E Testing

This project uses Playwright for E2E testing to ensure reliability across different browsers and devices.

### Running Tests

To run the BRC Analytics FE E2E tests:

```
npm run test:e2e:brc
```

To run the GA2 smoke tests:

```
npm run test:e2e:ga2
```

To run BE E2E tests:

```
npm run test:e2e:api
```
