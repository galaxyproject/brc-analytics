/**
 * A published file offered as a download, at its stable resolver URL.
 */
export interface Download {
  filename: string;
  producer: string;
  publishedAt: string;
  url: string;
}
