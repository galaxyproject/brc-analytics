// The index is built for gene-sized queries, not whole genomes. Keep in step
// with the backend's MAX_QUERY_BASES.
export const MAX_QUERY_BASES = 5000;

// The URL parameters that name a search already sent, so that a reload or a
// shared link goes back to it.
export const SENT_SEARCH_PARAMS = {
  HOLD: "hold",
  JOB: "job",
  REQUEST: "request",
} as const;
