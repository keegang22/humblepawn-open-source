import {
  APP_NAME,
  CONTACT_EMAIL,
  NON_AFFILIATION_NOTICE,
  PROVIDER_LINKS,
  SOURCE_CODE_URL,
} from "./brand";
import { ENGINE_CDN_BASE_URL } from "./engines";

export interface StorageInventoryRow {
  storage: string;
  keyName: string;
  purpose: string;
  retention: string;
}

interface LicenseLink {
  label: string;
  url: string;
}

export interface LicenseEntry {
  component: string;
  license: string;
  notes: string;
  copyright?: string;
  url?: string;
  links?: LicenseLink[];
}

export const STORAGE_INVENTORY: StorageInventoryRow[] = [
  {
    storage: "HTTP Cookie (Strictly Necessary)",
    keyName: "chess4_session",
    purpose:
      "HttpOnly, SameSite=Lax opaque session cookie that keeps your signed-in account authenticated across reloads.",
    retention: "Persists up to 30 days or until you click Log Out or delete your account.",
  },
  {
    storage: "Browser sessionStorage",
    keyName: "chess4_byok_wallet_v1",
    purpose:
      "Stores your guest Google Gemini API / OpenAI API key, active provider/model choice, optional budget cap, and session spend counter.",
    retention: "Cleared automatically when you close the browser tab, log out, or click Clear.",
  },
  {
    storage: "Browser sessionStorage",
    keyName: "chess4_cloud_pkce_state",
    purpose:
      "Temporarily stores the OAuth PKCE verifier, selected provider, client ID, redirect URI, and one-time state while you connect your own Google Drive or Dropbox account.",
    retention: "Removed after a successful OAuth callback or when the browser tab session ends.",
  },
  {
    storage: "Browser localStorage",
    keyName: "chess4_theme",
    purpose:
      "Stores your chosen Dark or Light UI theme preference. Never written until you explicitly click Save Settings.",
    retention: "Persists until cleared in browser settings.",
  },
  {
    storage: "Browser localStorage",
    keyName: "humblepawn_engine_prefs_v1",
    purpose:
      "Stores only your selected Stockfish/Maia-3 engine tier and large-download opt-in choice. Contains zero personal or tracking identifiers.",
    retention: "Persists until changed in Settings or cleared in browser settings.",
  },
  {
    storage: "Browser IndexedDB",
    keyName: "LocalChessCoachDB",
    purpose:
      "Stores browser-local chess games and analyses, coaching cache, Puzzles, statistics snapshots, backup metadata, and user-configured Dropbox/Google Drive OAuth tokens and client IDs. OAuth tokens are stored in this browser only; HumblePawn's server does not receive them.",
    retention:
      "Persists in this browser until you remove the relevant local data or clear HumblePawn site data. Disconnecting a cloud provider removes its stored access token and expiry from this browser.",
  },
  {
    storage: "Browser IndexedDB",
    keyName: "chess4-history",
    purpose:
      "Stores snapshots of signed-in chess history and imported backup copies on this device. The app also creates a local history snapshot before account deletion.",
    retention:
      "Persists until HumblePawn site data is cleared in this browser; server account deletion does not erase this local archive.",
  },
  {
    storage: "Browser Cache API",
    keyName: "humblepawn-engines-v*",
    purpose:
      "Stores optional SHA-256-verified chess engine binaries (Stockfish 19, Maia-3, and ONNX Runtime Web) fetched from the CDN so they run locally with zero personal or tracking identifiers.",
    retention:
      "Persists until a new manifest version removes old archives or you click Settings → Clear Cache.",
  },
  {
    storage: "HTTP Cookie (Guest Scope)",
    keyName: "chess4_guest",
    purpose:
      "HttpOnly, SameSite=Lax random browser identifier used to keep guest-saved data isolated from other visitors. The server stores only a hash of this identifier.",
    retention:
      "A browser-session cookie; cleared when a guest logs out. Guest-scoped records are deleted from the active database during guest logout and may remain recoverable in Neon's 6-hour history window.",
  },
  {
    storage: "Service Database (Deployment Configured)",
    keyName:
      "users, sessions, recovery_codes, user_api_keys, games, game_analysis, critical_moments, drill_queue, user_settings, api_spend_log, longitudinal_consent, longitudinal_opportunities, longitudinal_exercises, longitudinal_reviews, consumed_grants, longitudinal_schema",
    purpose:
      "Stores signed-in account profiles (Argon2 password hashes), MultiFernet-encrypted BYOK keys (signed-in accounts only), imported games (excluding ephemeral pasted PGNs), Stockfish evaluations, coaching cards, Puzzles queue, linked usernames, token spend logs, and strictly opt-in longitudinal pattern tracking records for signed-in accounts (excluding demo/seed and pasted PGNs).",
    retention:
      "Stored in HumblePawn's Neon-hosted PostgreSQL service while the account is active; guest API keys are NEVER written here. You can revoke consent or erase longitudinal records anytime from Settings → Account & Security. Account deletion removes linked records (including longitudinal records) from the active database. Neon currently provides a 6-hour point-in-time history window; no scheduled snapshots are configured. Provider operational logs may remain under each provider's log-retention settings, which have not been verified.",
  },
  {
    storage: "Server In-Memory Session",
    keyName: "ephemeral_games",
    purpose:
      "Temporarily holds games submitted via Paste a PGN (is_ephemeral = true) so you can analyze them immediately without polluting history, Stats, or Puzzles.",
    retention: "Discarded on server restart or account deletion; never written to SQLite.",
  },
];

export const PRIVACY_POLICY_CONTENT = {
  title: "Privacy Policy",
  lastUpdated: "December 28, 2026",
  summary: `${APP_NAME}'s app code does not include advertising or analytics trackers. It uses browser storage for guest keys, preferences, local game data, user-requested engine caching and optional cloud-backup credentials, plus cookies for guest data isolation and signed-in sessions. This policy describes those uses; consent rules for cookies and similar storage depend on applicable law and the specific technology.`,
  sections: [
    {
      heading: "1. Bring Your Own Key (BYOK) Handling",
      body: `In Guest mode, API keys entered into the ${APP_NAME} Wallet are held in tab-scoped sessionStorage and sent to the HumblePawn service over HTTPS with coaching requests; they are not persisted to the account database. In Signed-In mode, keys you save are encrypted at rest with server-side MultiFernet authenticated encryption (AES-128-CBC + HMAC-SHA256), decrypted only in memory, and never returned in API responses or written to server logs. When you request AI coaching, the selected provider (Google Gemini or OpenAI) receives the chess-position analysis data and prompt context needed for that request, including relevant moves and evaluations and any question or chat context you supplied. The selected provider also receives the API key used to authenticate the request. Provider processing and retention are governed by that provider's terms and privacy policy.`,
    },
    {
      heading: "2. Account Data & Deletion",
      body: "Creating an account requires only a username and password. Depending on how you use the service, HumblePawn processes your username and password hash, optional avatar, chess games and player names, analysis and coaching results, settings, API usage and cost records, and—only if you explicitly opt in—longitudinal pattern-tracking records derived from your own moves in saved games (excluding demo/seed and pasted PGNs). Passwords are hashed using Argon2. You may update your profile, rotate your password, pause or erase longitudinal tracking, export your chess history, or delete your account and its linked games, encrypted keys, settings, longitudinal records, and Puzzles from Settings → Account & Security. Deletion removes linked records from the active database. Neon currently provides a 6-hour point-in-time history window, and no scheduled snapshots are configured; records deleted from the active database may remain recoverable through that history for up to 6 hours. Provider operational logs may remain under each provider's log-retention settings, which HumblePawn has not verified. Account deletion does not erase copies in browser storage, downloaded backup files, or Google Drive/Dropbox backups; remove those separately from the relevant browser or cloud account. Where GDPR applies, account and user-requested feature processing is used to provide the service contract; optional longitudinal tracking relies on your explicit opt-in consent (withdrawable anytime); service security and abuse prevention rely on legitimate interests. The registration checkbox records acceptance of the Terms and acknowledgment of this notice; it is not blanket consent for optional processing.",
    },
    {
      heading: "3. Hosting, CDN & Local Chess Engines",
      body: "HumblePawn uses Render to host its application service in Virginia, United States, and Neon to host its PostgreSQL database in AWS US East 1 (Northern Virginia). The Neon project is on its Free plan with a 6-hour point-in-time history window and no scheduled snapshots. Cloudflare provides DNS, network proxy/CDN, and engine asset delivery; the humblepawn.org zone is on Cloudflare's Free plan. Requests to these services can expose connection and operational metadata such as IP address, requested URL, timestamps, and security or error information; account, game, and analysis records are stored in the Neon database used by the deployment. Provider log-retention settings have not been verified. Providers may process data in the United States and other countries under their service terms and applicable data-transfer terms. Stockfish 19 and Maia run locally without sending board positions to paid cloud chess engine APIs. Optional chess engine files are fetched from assets.humblepawn.org with mode: 'cors' and credentials: 'omit', which excludes browser credentials and HumblePawn authentication cookies, although Cloudflare still receives standard delivery metadata. Engine files are cached locally in your browser and can be deleted via Settings → Clear Cache. If you choose to connect Google Drive or Dropbox, HumblePawn sends your selected backup data to that provider for storage; backups may be plain JSON or encrypted with a passphrase you choose. OAuth credentials remain in your browser and are sent directly to the selected provider. Their processing and retention are governed by their terms. When you refresh or import games from Chess.com or Lichess, and automatically when you are signed in with a linked account, public games for that username are fetched. HumblePawn's server fetches Chess.com games. Your browser downloads Lichess games directly from lichess.org, so Lichess receives your IP address, the username and standard browser request metadata, handled under its own privacy policy. HumblePawn sends no cookies or account credentials with that request, and your browser then sends the downloaded games to HumblePawn to save.",
    },
    {
      heading: "4. Ephemeral Paste PGN Policy",
      body: "Games submitted through Paste a PGN are marked is_ephemeral = true, analyzed in memory, and never saved to your permanent game history, Stats, or Puzzles.",
    },
    {
      heading: "5. Privacy Requests & Rights",
      body: `Email ${CONTACT_EMAIL} to request access to, correction of, or deletion of your personal data, or to appeal a denied request. Where applicable law provides them, you may also request a copy or portability of your data, request restriction of or object to processing, and withdraw consent where processing relies on consent. You may complain to your data protection supervisory authority. We will verify requests reasonably and respond within applicable legal deadlines.`,
    },
    {
      heading: "6. Controller & Contact",
      body: `Data controller: Keegan Jeffrey Graham, sole proprietor, Oklahoma, United States. Email ${CONTACT_EMAIL} for privacy questions or requests.`,
    },
  ],
};

export const TERMS_OF_SERVICE_CONTENT = {
  title: "Terms of Service",
  lastUpdated: "December 20, 2026",
  sections: [
    {
      heading: "1. Eligibility & Age Requirement",
      body: `You must be at least 13 years old to use ${APP_NAME}. The service is temporarily unavailable to people located in the European Union or European Economic Area. Do not register for or access the service while located in the EU/EEA.`,
    },
    {
      heading: "2. Fair Play & Anti-Cheating Rule",
      body: `${APP_NAME} is strictly an educational post-game study and training tool. You agree NEVER to use ${APP_NAME}, Stockfish 19, Maia, or AI coaching explanations during live or ongoing rated/tournament games on Chess.com, Lichess, or any over-the-board or online competition.`,
    },
    {
      heading: "3. BYOK Billing Responsibility",
      body: `${APP_NAME} does not provide ChatGPT or Gemini subscriptions and cannot inspect your external Google AI Studio or OpenAI account balances. You are solely responsible for all API charges incurred on your own API keys. We strongly recommend setting hard spend limits and disabling auto-reload at Google AI Studio (${PROVIDER_LINKS.geminiSpend}) and OpenAI Organization Limits (${PROVIDER_LINKS.openaiLimits}).`,
    },
    {
      heading: "4. Voluntary Support Tips",
      body: "Any financial support sent via Ko-fi is a voluntary, non-refundable tip to help cover project costs and is not a tax-deductible charitable donation.",
    },
    {
      heading: "5. AS-IS Disclaimer & Non-Affiliation",
      body: `${APP_NAME} is provided "AS IS" without warranty of any kind. AI-generated coaching text is verified deterministically against board legality, but strategic judgments are advisory only. ${NON_AFFILIATION_NOTICE}`,
    },
  ],
};

export const LICENSES_CONTENT = {
  title: "Open-Source Licenses & Attribution",
  sourceCodeUrl: SOURCE_CODE_URL,
  // Hosted engine attribution notice shipped beside manifest.json on the engine CDN.
  engineNoticesUrl: `${ENGINE_CDN_BASE_URL}/engines/THIRD_PARTY_LICENSES.md`,
  intro: `${APP_NAME} is built on open-source chess engines, neural models, and libraries. Browser-cached engine components execute inside separate Web Workers over arm's-length postMessage interfaces (UCI text commands for Stockfish; structured position/Elo messages for Maia-3). Technical attribution notices below are provided for transparency and open-source compliance (not legal advice).`,
  coreAttribution: [
    {
      component: "Stockfish 19 & nmrugg/stockfish.js (v19.0.2)",
      license: "GPL-3.0",
      copyright:
        "Copyright (C) the Stockfish developers (see AUTHORS); stockfish.js Copyright (C) Nathan Rugg and contributors.",
      notes:
        "Deterministic chess engine and WebAssembly builds (v19.0.2). Executed in an isolated Blob Web Worker via UCI postMessage strings. SHA-256 digests are recorded in manifest.json at upload time.",
      url: "https://github.com/nmrugg/stockfish.js",
      links: [
        { label: "stockfish.js (v19.0.2)", url: "https://github.com/nmrugg/stockfish.js/tree/v19.0.2" },
        { label: "official-stockfish/Stockfish", url: "https://github.com/official-stockfish/Stockfish" },
        { label: "GPL-3.0 Text", url: "https://www.gnu.org/licenses/gpl-3.0.html" },
      ],
    },
    {
      component: "Maia-3 (CSSLab/maia3 v0.1.0 & UofTCSSLab/Maia3-*)",
      license: "AGPL-3.0 (code)",
      copyright:
        "Copyright (C) University of Toronto Computational Social Science Lab (CSSLab) and Maia-3 contributors.",
      notes:
        "The browser worker and conversion scripts are available through the source link. Checkpoint terms are governed by their publishers.",
      url: "https://github.com/CSSLab/maia3",
      links: [
        { label: "CSSLab/maia3", url: "https://github.com/CSSLab/maia3" },
        { label: "HF Maia3-5M", url: "https://huggingface.co/UofTCSSLab/Maia3-5M" },
        { label: "HF Maia3-23M", url: "https://huggingface.co/UofTCSSLab/Maia3-23M" },
        { label: "HF Maia3-79M", url: "https://huggingface.co/UofTCSSLab/Maia3-79M" },
        { label: "AGPL-3.0 Text", url: "https://www.gnu.org/licenses/agpl-3.0.html" },
      ],
    },
    {
      component: "ONNX Runtime Web (microsoft/onnxruntime v1.31.1)",
      license: "MIT",
      copyright: "Copyright (c) Microsoft Corporation.",
      notes:
        "Browser WebGPU/WebAssembly inference runtime loaded lazily inside the Maia-3 Web Worker. Binary hashes are populated in manifest.json at upload time.",
      url: "https://github.com/microsoft/onnxruntime",
      links: [
        { label: "microsoft/onnxruntime", url: "https://github.com/microsoft/onnxruntime" },
        { label: "MIT License", url: "https://github.com/microsoft/onnxruntime/blob/main/LICENSE" },
      ],
    },
    {
      component: "python-chess",
      license: "GPL-3.0-or-later",
      notes: "Move generation, PGN parsing, SAN verification, and UCI integration.",
      url: "https://python-chess.readthedocs.io/",
    },
    {
      component: "chess.js",
      license: "BSD-2-Clause",
      notes: "Client-side move legality and FEN validation.",
      url: "https://github.com/jhlywa/chess.js",
    },
    {
      component: "lichess-org/chess-openings",
      license: "CC0-1.0",
      notes: "ECO opening classification dataset.",
      url: "https://github.com/lichess-org/chess-openings",
    },
  ] satisfies LicenseEntry[],
  dependencyManifest: [
    { component: "React & React DOM", license: "MIT", notes: "Frontend UI runtime" },
    { component: "Tailwind CSS 4.3.5", license: "MIT", notes: "Browser styles. Copyright (c) Tailwind Labs, Inc." },
    { component: "Vite", license: "MIT", notes: "Build tooling" },
    { component: "lucide-react", license: "ISC", notes: "UI iconography" },
    { component: "FastAPI & Starlette", license: "MIT / BSD-3-Clause", notes: "Backend REST & SSE server" },
    { component: "Pydantic", license: "MIT", notes: "Schema validation" },
    { component: "httpx", license: "BSD-3-Clause", notes: "HTTP client for Chess.com & Lichess APIs" },
    { component: "google-genai & openai", license: "Apache-2.0", notes: "Official Gemini and OpenAI API SDKs" },
    { component: "tiktoken", license: "MIT", notes: "Local OpenAI token counter" },
    { component: "cryptography", license: "Apache-2.0 / BSD-3-Clause", notes: "MultiFernet authenticated encryption primitives" },
    { component: "pwdlib & argon2-cffi", license: "MIT", notes: "Argon2 password hashing" },
    { component: "PyJWT", license: "MIT", notes: "Token utilities" },
  ] satisfies LicenseEntry[],
};
