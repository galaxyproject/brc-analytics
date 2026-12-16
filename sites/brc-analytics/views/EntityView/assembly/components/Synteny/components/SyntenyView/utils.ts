import {
  buildAssembly,
  uri,
} from "@brc/views/EntityView/assembly/components/jbrowse/utils";
import {
  type Comparison,
  type SequencePair,
} from "@brc/views/EntityView/assembly/components/Synteny/types";
import { assemblyShortName } from "@brc/views/EntityView/assembly/components/Synteny/utils";
import {
  type JBrowseSyntenyConfig,
  type JBrowseSyntenyTrack,
  type LinearSyntenyInit,
  type SyntenyApp,
  type SyntenySession,
} from "./types";

/**
 * The JBrowse app config for one comparison: both assemblies over their UCSC
 * GenArk references, the comparison's PAF as a synteny track, and a session
 * that opens on a whole-genome dotplot with this page's assembly on its x
 * axis, whichever side of the comparison it is.
 * @param comparison - The comparison.
 * @param pafLocation - Where JBrowse reads the PAF, if not its Galaxy URL.
 * @returns The config.
 */
export function buildSyntenyConfig(
  comparison: Comparison,
  pafLocation = comparison.paf.url
): JBrowseSyntenyConfig {
  const { other, self } = comparison;
  const track = buildSyntenyTrack(comparison, pafLocation);
  return {
    // Short names: JBrowse puts them in tight headers, beside the location
    // boxes and the session name.
    assemblies: [self, other].map(({ accession, name }) =>
      buildAssembly(accession, name)
    ),
    defaultSession: {
      name: `${assemblyShortName(self)} vs ${assemblyShortName(other)}`,
      useWorkspaces: false,
      views: [
        {
          init: {
            tracks: [track.trackId],
            views: [
              { assembly: self.accession },
              { assembly: other.accession },
            ],
          },
          type: "DotplotView",
        },
      ],
    },
    tracks: [track],
  };
}

/**
 * What a linear synteny view of one sequence pair shows: this page's
 * assembly on top, the other under it, and the comparison's synteny track
 * between them. Each row has its assembly's reference sequence, which reads
 * as bases once zoomed in; a row with no track at all shows JBrowse's "No
 * tracks active" placeholder, which its init has no option to hide.
 * @param comparison - The comparison.
 * @param pair - The sequences to show.
 * @returns The view's init.
 */
export function buildLinearSyntenyInit(
  comparison: Comparison,
  pair: SequencePair
): LinearSyntenyInit {
  const { other, self } = comparison;
  return {
    tracks: [[comparison.bundle.bundle_id]],
    views: [
      { accession: self.accession, loc: pair.self },
      { accession: other.accession, loc: pair.other },
    ].map(({ accession, loc }) => ({
      assembly: accession,
      loc,
      tracks: [buildAssembly(accession).sequence.trackId],
    })),
  };
}

/**
 * Load the linear synteny view's type into a newly built app. JBrowse loads
 * view types lazily and won't add a view whose type hasn't loaded, so this
 * lets showPair add the view at once: a pair chosen while it was still
 * loading would otherwise open a second one.
 * @param app - The app, as built.
 * @returns The same app, once the type has loaded.
 */
export async function loadLinearSyntenyView<T extends SyntenyApp>(
  app: T
): Promise<T> {
  await app.pluginManager.preloadSessionTypes({
    views: [{ type: "LinearSyntenyView" }],
  });
  return app;
}

/**
 * Show a sequence pair in the session's linear synteny view, under the
 * dotplot. An open view's rows move to the new pair, which leaves the view's
 * tracks and the dotplot as the reader left them. A view still opening is
 * given the new pair to open instead, and a session without one, because
 * the pair has only just arrived or the reader closed it, gets a new one.
 * @param session - The JBrowse app's session.
 * @param init - The pair's view init.
 */
export function showPair(
  session: SyntenySession,
  init: LinearSyntenyInit
): void {
  const view = session.views.find(({ type }) => type === "LinearSyntenyView");
  if (!view) {
    session.addView("LinearSyntenyView", { init });
    return;
  }
  const rows = view.views ?? [];
  if (view.init || rows.length !== init.views.length) {
    view.setInit?.(init);
    return;
  }
  init.views.forEach(({ assembly, loc }, index) => {
    rows[index].navToLocString(loc, assembly).catch((error: unknown) => {
      console.warn(`Couldn't show ${loc} in the synteny view`, error);
    });
  });
}

/**
 * The comparison's PAF as a synteny track, read from its direct Galaxy URL
 * unless the page already holds a copy. The producer aligns the compared
 * assembly (the PAF's query) to the bundle's assembly (its target),
 * whichever page shows it.
 * @param comparison - The comparison.
 * @param pafLocation - Where JBrowse reads the PAF, if not its Galaxy URL.
 * @returns The track.
 */
export function buildSyntenyTrack(
  comparison: Comparison,
  pafLocation = comparison.paf.url
): JBrowseSyntenyTrack {
  const { bundle, other, paf, self, side } = comparison;
  const [target, query] =
    side === "assembly"
      ? [self.accession, other.accession]
      : [other.accession, self.accession];
  return {
    adapter: {
      pafLocation: uri(pafLocation),
      queryAssembly: query,
      targetAssembly: target,
      type: "PAFAdapter",
    },
    assemblyNames: [query, target],
    name: `${paf.role} (${bundle.producer.id})`,
    trackId: bundle.bundle_id,
    type: "SyntenyTrack",
  };
}
