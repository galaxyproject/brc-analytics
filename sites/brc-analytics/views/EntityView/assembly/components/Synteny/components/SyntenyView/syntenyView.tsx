import { createViewState, JBrowseApp } from "@jbrowse/react-app2";
import { type JSX, useMemo } from "react";
import { ViewerBox } from "./syntenyView.styles";
import { type Props } from "./types";
import { buildSyntenyConfig } from "./utils";

/**
 * JBrowse 2 showing one comparison of two assemblies: a whole-genome
 * dotplot, or a linear synteny view of one sequence pair. With its config
 * builder, the one place the site touches JBrowse's app API.
 * @param props - Component props.
 * @param props.comparison - The comparison.
 * @param props.pair - The sequence pair for a linear synteny view; without
 * one, a dotplot.
 * @returns The JBrowse view.
 */
export const SyntenyView = ({ comparison, pair }: Props): JSX.Element => {
  // A new comparison or pair gets a new session; JBrowse reads a session's
  // views from its init only once.
  const viewState = useMemo(
    () => createViewState({ config: buildSyntenyConfig(comparison, pair) }),
    [comparison, pair]
  );
  return (
    <ViewerBox>
      <JBrowseApp viewState={viewState} />
    </ViewerBox>
  );
};
