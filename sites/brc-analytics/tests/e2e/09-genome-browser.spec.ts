import { type Page, type Route } from "@playwright/test";
import { ROUTES } from "@repo/shared/routes/constants";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { expect, test } from "./utils/fixtures";

const ACCESSION = "GCF_000002765.6";
const ASSEMBLY_URL = `${ROUTES.GENOMES}/GCF_000002765_6`;
const ASSETS_ROUTE = "**/api/v1/assets/assemblies/**";
const BUNDLE_ID = "read-coverage-v1-GCF_000002765.6-7de8c9abc64d-b70aae62";
const GALAXY = "http://galaxy.test";
const SEQUENCE = { length: 1000, name: "chr1" };
const STABLE = `/api/v1/assets/files/bundles/${BUNDLE_ID}`;

const PUBLISHED: AssemblyAssetsResponse = {
  accession: ACCESSION,
  assembly_names: {},
  producers: [
    {
      assembly: ACCESSION,
      bundles: [
        {
          bundle_id: BUNDLE_ID,
          files: [
            {
              datatype: "bam",
              filename: "alignments.bam",
              index: {
                filename: "alignments.bam.bai",
                stable_url: `${STABLE}/alignments.bam.bai`,
                url: `${GALAXY}/api/datasets/alignments/metadata_file`,
              },
              role: "alignments",
              size: 1,
              stable_url: `${STABLE}/alignments.bam`,
              url: `${GALAXY}/api/datasets/alignments/display`,
            },
            {
              datatype: "bigwig",
              filename: "coverage.bw",
              index: null,
              role: "coverage",
              size: 1,
              stable_url: `${STABLE}/coverage.bw`,
              url: `${GALAXY}/api/datasets/coverage/display`,
            },
            {
              datatype: "tabular",
              filename: "mapping-stats.tsv",
              index: null,
              role: "mapping-stats",
              size: 1,
              stable_url: `${STABLE}/mapping-stats.tsv`,
              url: `${GALAXY}/api/datasets/mapping-stats/display`,
            },
          ],
          producer: { id: "read-coverage", version: 1 },
          published_at: "2026-11-24T23:41:10Z",
          ro_crate: {
            datatype: "zip",
            filename: "ro-crate.zip",
            index: null,
            role: "ro-crate",
            size: 1,
            stable_url: `${STABLE}/ro-crate.zip`,
            url: `${GALAXY}/api/datasets/ro-crate/display`,
          },
          subject: { assembly: ACCESSION },
        },
      ],
      compared_to: null,
      latest: BUNDLE_ID,
      producer: "read-coverage",
      side: "assembly",
    },
  ],
};

/**
 * A 2bit file holding one sequence of repeated ACGT, with no N or masked
 * blocks.
 * @returns The file.
 */
function twoBit(): Buffer {
  const name = Buffer.from(SEQUENCE.name);
  const header = Buffer.alloc(16);
  header.writeUInt32LE(0x1a412743, 0);
  header.writeUInt32LE(1, 8);
  const index = Buffer.alloc(1 + name.length + 4);
  index.writeUInt8(name.length, 0);
  name.copy(index, 1);
  index.writeUInt32LE(header.length + index.length, 1 + name.length);
  const record = Buffer.alloc(16);
  record.writeUInt32LE(SEQUENCE.length, 0);
  // T, C, A and G are 0 to 3, two bits a base: ACGT packs to 0b10011100.
  const dna = Buffer.alloc(SEQUENCE.length / 4, 0b10011100);
  return Buffer.concat([header, index, record, dna]);
}

/**
 * Answers a request for a file as a server that honours byte ranges would,
 * since JBrowse reads the 2bit by range.
 * @param route - The request's route.
 * @param body - The whole file.
 * @returns Nothing, once the request is answered.
 */
async function fulfillRange(route: Route, body: Buffer): Promise<void> {
  const cors = { "Access-Control-Allow-Origin": "*" };
  const range = /bytes=(\d+)-(\d*)/.exec(
    route.request().headers()["range"] ?? ""
  );
  if (!range) return route.fulfill({ body, headers: cors });
  const start = Number(range[1]);
  const end = Math.min(
    range[2] ? Number(range[2]) : body.length - 1,
    body.length - 1
  );
  return route.fulfill({
    body: body.subarray(start, end + 1),
    headers: {
      ...cors,
      "Access-Control-Expose-Headers": "Content-Range",
      "Content-Range": `bytes ${start}-${end}/${body.length}`,
    },
    status: 206,
  });
}

const TRACK_DB = `
track ncbiRefSeq
shortLabel RefSeq All
type bigGenePred
bigDataUrl bbi/GCF_000002765.6_GCA_000002765.ncbiRefSeq.bb

track gc5Base
shortLabel GC Percent
type bigWig 0 100
bigDataUrl bbi/GCF_000002765.6_GCA_000002765.gc5Base.bw
`;

/**
 * Stands in for the backend's asset catalog, UCSC's hub and Galaxy, none of
 * which this suite runs: the catalog publishes one bundle (or none), the hub
 * serves a one-sequence reference and trackDb.txt, and Galaxy has none of the
 * bundle's files.
 * @param page - The Playwright page.
 * @param assets - Response for the asset catalog API.
 * @returns Recorded track and 2bit request lists.
 */
async function mockServices(
  page: Page,
  assets: AssemblyAssetsResponse = PUBLISHED
): Promise<{
  requestedTrackUrls: string[];
  twoBitRequests: number[];
}> {
  const requestedTrackUrls: string[] = [];
  const twoBitRequests: number[] = [];
  await page.route(ASSETS_ROUTE, (route) => route.fulfill({ json: assets }));
  await page.route("https://hgdownload.soe.ucsc.edu/**/*.2bit", (route) => {
    twoBitRequests.push(Date.now());
    return fulfillRange(route, twoBit());
  });
  await page.route(
    "https://hgdownload.soe.ucsc.edu/**/*.chromAlias.txt",
    (route) =>
      route.fulfill({
        body: `# ucsc\tgenbank\n${SEQUENCE.name}\tCM000001.1\n`,
        headers: { "Access-Control-Allow-Origin": "*" },
      })
  );
  await page.route("https://hgdownload.soe.ucsc.edu/**/trackDb.txt", (route) =>
    route.fulfill({
      body: TRACK_DB,
      headers: { "Access-Control-Allow-Origin": "*" },
    })
  );
  await page.route("https://hgdownload.soe.ucsc.edu/**/*.bb", (route) => {
    requestedTrackUrls.push(route.request().url());
    return route.fulfill({ status: 404 });
  });
  await page.route("https://hgdownload.soe.ucsc.edu/**/*.bw", (route) => {
    requestedTrackUrls.push(route.request().url());
    return route.fulfill({ status: 404 });
  });
  await page.route(`${GALAXY}/**`, (route) => route.fulfill({ status: 404 }));
  return { requestedTrackUrls, twoBitRequests };
}

test.describe("BRC Analytics - Genome browser", () => {
  test("an assembly page shows a published bundle's tracks and downloads alongside GenArk genes", async ({
    page,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));
    const { requestedTrackUrls } = await mockServices(page);
    const expectedRefSeqUrl =
      "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/765/GCF_000002765.6/bbi/GCF_000002765.6_GCA_000002765.ncbiRefSeq.bb";
    const refSeqRequest = page.waitForRequest(expectedRefSeqUrl);

    await page.goto(`${ASSEMBLY_URL}?demo=true`);

    await expect(
      page.getByRole("heading", { name: "Genome browser" })
    ).toBeVisible();
    // JBrowse accepted the config, read the reference, and opened its first
    // sequence with the published tracks plus the default GenArk gene track.
    await expect(page.getByText("alignments (read-coverage)")).toBeVisible();
    await expect(page.getByText("coverage (read-coverage)")).toBeVisible();
    await expect(page.getByText("NCBI RefSeq genes")).toBeVisible();
    await expect(page.getByText(SEQUENCE.name).first()).toBeVisible();
    await refSeqRequest;
    expect(requestedTrackUrls.some((url) => url.endsWith(".gc5Base.bw"))).toBe(
      false
    );
    await expect(
      page.getByRole("link", { name: "mapping-stats.tsv" })
    ).toHaveAttribute("href", new RegExp(`${STABLE}/mapping-stats.tsv$`));
    await expect(
      page.getByRole("link", { name: "ro-crate.zip" })
    ).toBeVisible();
    expect(pageErrors).toEqual([]);
  });

  test("a GenArk-only assembly stays collapsed until the user opens the browser", async ({
    page,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));
    const { requestedTrackUrls, twoBitRequests } = await mockServices(page, {
      accession: ACCESSION,
      assembly_names: {},
      producers: [],
    });

    await page.goto(`${ASSEMBLY_URL}?demo=true`);

    await expect(
      page.getByRole("heading", { name: "Genome browser" })
    ).toBeVisible();
    const openButton = page.getByRole("button", {
      name: "Open genome browser",
    });
    await expect(openButton).toBeVisible();
    await expect(
      page.getByText(
        "2 UCSC GenArk tracks available (NCBI RefSeq genes shown by default)."
      )
    ).toBeVisible();
    await expect(page.getByText(SEQUENCE.name)).toHaveCount(0);
    // JBrowse has not loaded the reference or any track file while collapsed.
    expect(twoBitRequests).toHaveLength(0);
    expect(requestedTrackUrls).toHaveLength(0);

    const expectedRefSeqUrl =
      "https://hgdownload.soe.ucsc.edu/hubs/GCF/000/002/765/GCF_000002765.6/bbi/GCF_000002765.6_GCA_000002765.ncbiRefSeq.bb";
    const refSeqRequest = page.waitForRequest(expectedRefSeqUrl);
    await openButton.click();
    await expect(
      page.getByText("NCBI RefSeq genes", { exact: true })
    ).toBeVisible();
    await expect(page.getByText(SEQUENCE.name).first()).toBeVisible();
    await refSeqRequest;
    expect(requestedTrackUrls.some((url) => url.endsWith(".gc5Base.bw"))).toBe(
      false
    );
    expect(pageErrors).toEqual([]);
  });

  test("an assembly page asks for no assets or GenArk tracks without the demo flag", async ({
    page,
  }) => {
    let requests = 0;
    await page.route(ASSETS_ROUTE, (route) => {
      requests += 1;
      return route.fulfill({ json: PUBLISHED });
    });
    await page.route(
      "https://hgdownload.soe.ucsc.edu/**/trackDb.txt",
      (route) => {
        requests += 1;
        return route.fulfill({ body: TRACK_DB });
      }
    );

    await page.goto(ASSEMBLY_URL);

    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(requests).toBe(0);
    await expect(
      page.getByRole("heading", { name: "Genome browser" })
    ).toHaveCount(0);
  });
});
