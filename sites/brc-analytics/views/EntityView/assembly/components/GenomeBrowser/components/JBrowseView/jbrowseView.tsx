import {
  createViewState,
  JBrowseLinearGenomeView,
} from "@jbrowse/react-linear-genome-view2";
import { type JSX, useState } from "react";
import { type Props } from "./types";
import { openFirstSequence } from "./utils";

/**
 * JBrowse 2's linear genome view, showing the tracks in each producer's
 * latest bundle. With its config builder, the one place the site touches
 * JBrowse's API.
 * @param props - Component props.
 * @param props.config - The assembly and the tracks to show over it.
 * @returns The genome view.
 */
export const JBrowseView = ({ config }: Props): JSX.Element => {
  // Built once: a remount with a new key rebuilds it for new tracks. In a
  // state initializer so StrictMode's double effects don't add tracks twice.
  const [viewState] = useState(() => {
    const state = createViewState({
      assembly: config.assembly,
      tracks: config.tracks,
    });
    const shownIds =
      config.defaultTrackIds ?? config.tracks.map(({ trackId }) => trackId);
    for (const trackId of shownIds) state.session.view.showTrack(trackId);
    void openFirstSequence(state, config.assembly.name);
    return state;
  });
  return <JBrowseLinearGenomeView viewState={viewState} />;
};
