import { ROUTES } from "@brc/routes/constants";
import { InventoryIcon } from "@databiosphere/findable-ui/lib/components/common/CustomIcon/components/InventoryIcon/inventoryIcon";
import { SearchIcon } from "@databiosphere/findable-ui/lib/components/common/CustomIcon/components/SearchIcon/searchIcon";
import { ArticleIcon } from "@repo/shared/components/CustomIcon/components/ArticleIcon/articleIcon";
import { BookmarkStarIcon } from "@repo/shared/components/CustomIcon/components/BookmarkStarIcon/bookmarkStarIcon";
import { GalaxyIcon } from "@repo/shared/components/CustomIcon/components/GalaxyIcon/galaxyIcon";
import { LiveHelpIcon } from "@repo/shared/components/CustomIcon/components/LiveHelpIcon/liveHelpIcon";
import { RocketLaunchIcon } from "@repo/shared/components/CustomIcon/components/RocketLaunchIcon/rocketLaunchIcon";
import { SlidesIcon } from "@repo/shared/components/CustomIcon/components/SlidesIcon/slidesIcon";
import { SmartToyIcon } from "@repo/shared/components/CustomIcon/components/SmartToyIcon/smartToyIcon";
import { SparkleIcon } from "@repo/shared/components/CustomIcon/components/SparkleIcon/sparkleIcon";
import { YouTubeIcon } from "@repo/shared/components/CustomIcon/components/YouTubeIcon/youTubeIcon";
import type { LearnCard } from "./types";

export const CARDS: LearnCard[] = [
  {
    StartIcon: RocketLaunchIcon,
    href: "/learn/getting-started",
    secondaryText:
      "Set up your account and run your first genomic analysis with BRC Analytics.",
    title: "Getting Started",
  },
  {
    StartIcon: SmartToyIcon,
    href: "/learn/assistant",
    secondaryText:
      "Set up an analysis by chatting in plain language, then hand off to Galaxy to run it.",
    title: "About the Assistant",
  },
  {
    StartIcon: GalaxyIcon,
    href: "/learn/using-galaxy",
    secondaryText:
      "Learn about Galaxy, the open-source platform powering BRC Analytics computations.",
    title: "Using Galaxy",
  },
  {
    StartIcon: BookmarkStarIcon,
    href: "/learn/featured-analyses",
    secondaryText:
      "Explore real-world research examples demonstrating BRC Analytics workflows.",
    title: "Featured Analyses",
  },
  {
    StartIcon: ArticleIcon,
    href: "/learn/blog",
    secondaryText:
      "Follow ongoing work in progress: methods, datasets and results as they develop.",
    title: "Blog",
  },
  {
    StartIcon: SlidesIcon,
    href: "/learn/presentations",
    secondaryText:
      "Browse slide decks from webinars, symposia, and conference talks.",
    title: "Presentations",
  },
  {
    StartIcon: LiveHelpIcon,
    href: "/learn/faq",
    secondaryText:
      "Find answers to common questions about using BRC Analytics.",
    title: "FAQ",
  },
  {
    StartIcon: YouTubeIcon,
    href: "/learn/youtube-channels",
    secondaryText:
      "Watch video tutorials, walkthroughs, and presentations on BRC Analytics and Galaxy.",
    title: "YouTube Channels",
  },
  {
    StartIcon: SearchIcon,
    href: "/learn/sequence-search-workflows",
    isDemoGated: true,
    secondaryText:
      "Search SRA by genetic content using kmindex and LexicMap workflows.",
    title: "Sequence Search Workflows",
  },
  {
    StartIcon: SearchIcon,
    href: ROUTES.LOGAN_SEARCH_LEARN,
    isLoganSearchGated: true,
    secondaryText:
      "Find the SRA runs a DNA sequence occurs in, with Logan's assembled contigs: inputs, limits, scores and results.",
    title: "Logan Search",
  },
  {
    StartIcon: SmartToyIcon,
    href: "/learn/mcp",
    secondaryText:
      "Connect AI assistants like Claude to the BRC catalog and ENA search via the Model Context Protocol.",
    title: "MCP Server",
  },
  {
    StartIcon: SparkleIcon,
    href: "/learn/primaeon",
    secondaryText:
      "Run selection analysis in your browser with PrimAeon, and learn when to use HyphAeon, ChronAeon, or HyPhy.",
    title: "PrimAeon",
  },
  {
    StartIcon: InventoryIcon,
    href: ROUTES.ASSOCIATED_TOOLS_LEARN,
    secondaryText:
      "Sequence search, selection analysis, recombination scanning, transmission surveillance, dating and phylodynamics, and phylogenetic inference tools supported by BRC Analytics.",
    title: "Associated Tools",
  },
];
