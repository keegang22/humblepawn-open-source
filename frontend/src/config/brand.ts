// Centralized brand, navigation, and legal/provider links for HumblePawn.

export const APP_NAME = "HumblePawn";
export const SITE_URL = "https://www.humblepawn.org";
export const HOME_TITLE = `${APP_NAME} – AI Chess Coach & Stockfish Game Analysis`;
export const HOME_HEADING = `${APP_NAME} AI Chess Coach`;
export const HOME_DESCRIPTION = "Analyze a Chess.com or Lichess game, or paste a PGN. Find turning points with Stockfish and explore why a better move works with optional AI coaching.";
export const GUIDE_PATH = "/ai-chess-coach/";
export const PGN_PATH = "/stockfish-pgn-analysis/";
export const PUZZLES_PATH = "/personalized-chess-puzzles/";
export const ANALYSIS_NAV_LABEL = "Analysis";
export const ANALYZE_ACTION_LABEL = "Analyze";
export const PUZZLES_NAV_LABEL = "Puzzles";
export const PLAY_AI_NAV_LABEL = "Play AI";
export const STATS_NAV_LABEL = "Stats";

// Owner contact, support, and repository URLs.
export const CONTACT_EMAIL = "keegan22@keemail.me";
export const SUPPORT_URL = "https://ko-fi.com/ransom22";
export const SOURCE_CODE_URL = "https://github.com/keegang22/humblepawn-open-source";

/** Gemini API terms bar apps that people under 18 are likely to use. */
export const MINIMUM_AGE = 18;

export const NON_AFFILIATION_NOTICE =
  "HumblePawn is an independent project and is not affiliated with, endorsed by, or sponsored by Chess.com, Lichess, OpenAI, or Google.";

export const PROVIDER_LINKS = {
  geminiKeys: "https://aistudio.google.com/api-keys",
  geminiSpend: "https://aistudio.google.com/spend",
  geminiBilling: "https://aistudio.google.com/billing",
  openaiKeys: "https://platform.openai.com/api-keys",
  openaiLimits: "https://platform.openai.com/settings/organization/limits",
  openaiBilling: "https://platform.openai.com/settings/organization/billing/overview",
} as const;
