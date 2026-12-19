import { type ReactNode } from "react";

/**
 * A gene to search for instead of a pasted sequence. The backend looks its DNA
 * up, so there is none to show or edit, and the limit on a pasted sequence
 * doesn't apply.
 */
export interface LoganSearchGene {
  // The indexes the form starts with.
  indexes: string[];
  // What the list of recent searches calls it.
  name: string;
  // Shown where the sequence would be pasted.
  summary: ReactNode;
  uid: string;
}

/**
 * Where the Logan search links to on the site that mounts it. Shared code
 * can't name one site's routes, so the page passes them in.
 */
export interface LoganSearchRoutes {
  // Builds the link that hands a finished search to the site's assistant.
  // Without it the "Ask the assistant" button isn't rendered.
  assistantHref?: (jobId: string) => string;
  // The path the search is mounted at; past searches reopen at `${searchPath}?job=`.
  searchPath: string;
}
