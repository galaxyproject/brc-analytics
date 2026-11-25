import {
  createViewState,
  JBrowseLinearGenomeView,
} from "@jbrowse/react-linear-genome-view2";
import { type JSX, useState } from "react";
import { type Props } from "./types";
import { buildJBrowseConfig } from "./utils";

type ViewState = ReturnType<typeof createViewState>;

/**
 * JBrowse 2's linear genome view, showing the tracks in each producer's
 * latest bundle. With its config builder, the one place the site touches
 * JBrowse's API.
 * @param props - Component props.
 * @param props.assets - The assembly's published bundles.
 * @returns The genome view, or nothing when there's no track to show.
 */
export const JBrowseView = ({ assets }: Props): JSX.Element => {
  // Built once: a remount with a new key rebuilds it for new bundles. In a
  // state initializer so StrictMode's double effects don't add tracks twice.
  const [viewState] = useState(() => {
    const config = buildJBrowseConfig(assets);
    if (!config) return undefined;
    const state = createViewState({
      assembly: config.assembly,
      tracks: config.tracks,
    });
    for (const { trackId } of config.tracks)
      state.session.view.showTrack(trackId);
    void openFirstSequence(state, config.assembly.name);
    return state;
  });
  if (!viewState) return <></>;
  return <JBrowseLinearGenomeView viewState={viewState} />;
};

/**
 * Show the assembly's first sequence in full, as the view's own "Open" button
 * would, rather than leaving the reader at JBrowse's location form: the site
 * doesn't know a sequence's name until JBrowse has read the 2bit.
 * @param state - The view state.
 * @param assemblyName - The assembly's name.
 */
async function openFirstSequence(
  state: ViewState,
  assemblyName: string
): Promise<void> {
  try {
    const assembly =
      await state.session.assemblyManager.waitForAssembly(assemblyName);
    const first = assembly?.regions?.[0];
    if (first)
      await state.session.view.navToLocString(first.refName, assemblyName);
  } catch (error) {
    console.warn(`Couldn't open ${assemblyName} in the genome browser`, error);
  }
}
