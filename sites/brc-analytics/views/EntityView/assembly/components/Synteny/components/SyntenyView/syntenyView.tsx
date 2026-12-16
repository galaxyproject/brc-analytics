import { type SequencePair } from "@brc/views/EntityView/assembly/components/Synteny/types";
import {
  createViewStateAsync,
  JBrowseApp,
  useCreateViewState,
} from "@jbrowse/react-app2";
import { type JSX, useEffect, useRef } from "react";
import { ViewerBox } from "./syntenyView.styles";
import { type Props, type SyntenySession } from "./types";
import {
  buildLinearSyntenyInit,
  buildSyntenyConfig,
  loadLinearSyntenyView,
  showPair,
} from "./utils";

/**
 * JBrowse 2 showing one comparison of two assemblies in one app: a
 * whole-genome dotplot and, once there's a sequence pair, a linear synteny
 * view of it underneath. With its config builder, the one place the site
 * touches JBrowse's app API.
 * @param props - Component props.
 * @param props.comparison - The comparison.
 * @param props.pafLocation - Where JBrowse reads the PAF.
 * @param props.pair - The sequence pair for the linear synteny view, if any.
 * @returns The JBrowse app, or an empty box while it's built.
 */
export const SyntenyView = ({
  comparison,
  pafLocation,
  pair,
}: Props): JSX.Element => {
  // Built once, and asynchronously: JBrowse loads the dotplot's and the
  // linear synteny view's types lazily, and both are loaded before the app
  // shows. A new comparison remounts this with a new key, so the config is
  // built only then.
  const viewState = useCreateViewState(() =>
    createViewStateAsync({
      config: buildSyntenyConfig(comparison, pafLocation),
    }).then(loadLinearSyntenyView)
  );
  // The pair last shown, so StrictMode's second effect doesn't set the same
  // pair again while JBrowse is still opening it.
  const shown = useRef<SequencePair>(undefined);
  useEffect(() => {
    if (!viewState || !pair || pair === shown.current) return;
    shown.current = pair;
    // JBrowse's session type is derived from its state tree; this is the
    // slice of it that showPair uses.
    const session = viewState.session as unknown as SyntenySession;
    showPair(session, buildLinearSyntenyInit(comparison, pair));
  }, [comparison, pair, viewState]);
  return (
    <ViewerBox>{viewState && <JBrowseApp viewState={viewState} />}</ViewerBox>
  );
};
