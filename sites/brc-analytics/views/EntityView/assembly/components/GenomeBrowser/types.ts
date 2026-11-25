export interface Props {
  accession: string;
}

/**
 * A published file the genome browser can't show, offered as a download.
 */
export interface Download {
  filename: string;
  producer: string;
  publishedAt: string;
  url: string;
}
