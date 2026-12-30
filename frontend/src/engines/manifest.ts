// Strict runtime validator and TypeScript contract for R2-hosted engine manifest.json.

import { engineDownloadUrl } from "../config/engines.ts";

type EngineFamily = "stockfish";

export type StockfishTierId =
  | "stockfish-19-lite-single"
  | "stockfish-19-single"
  | "stockfish-19";

export type EngineTierId = StockfishTierId;

export type StockfishTierChoice = "lite" | "full";

export type EngineAssetRole =
  | "worker_js"
  | "wasm"
  | "license";

export interface EngineAssetEntry {
  role: EngineAssetRole;
  fileName: string;
  url: string;
  bytes: number;
  sha256: string;
  contentType: string;
}

export interface EngineTierEntry {
  id: EngineTierId;
  family: EngineFamily;
  label: string;
  version: string;
  license: string;
  licenseUrl: string;
  sourceUrl: string;
  requiresCrossOriginIsolation: boolean;
  desktopOnlyWarning: boolean;
  warningMessage?: string;
  totalBytes: number;
  assets: EngineAssetEntry[];
}

export interface EngineManifest {
  schemaVersion: 1;
  manifestVersion: string;
  generatedAt: string;
  baseUrl: string;
  licensesUrl?: string;
  stockfish: Record<StockfishTierId, EngineTierEntry>;
}

const REQUIRED_STOCKFISH_TIERS: readonly StockfishTierId[] = [
  "stockfish-19-lite-single",
  "stockfish-19-single",
  "stockfish-19",
];

const VALID_ROLES = new Set<string>([
  "worker_js",
  "wasm",
  "license",
]);

const SHA256_HEX_RE = /^[a-f0-9]{64}$/;
const SAFE_VERSION_RE = /^[A-Za-z0-9._-]+$/;
const HEAVY_BYTES_THRESHOLD = 25 * 1024 * 1024;

export class ManifestValidationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ManifestValidationError";
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function assertNonEmptyString(value: unknown, fieldPath: string): string {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new ManifestValidationError(`Manifest field '${fieldPath}' must be a non-empty string.`);
  }
  return value.trim();
}

function assertSafeUrl(value: unknown, fieldPath: string): string {
  const raw = assertNonEmptyString(value, fieldPath);
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new ManifestValidationError(`Manifest field '${fieldPath}' is not a valid URL.`);
  }
  const isLocalHttp =
    parsed.protocol === "http:" &&
    (parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1");
  if (parsed.protocol !== "https:" && !isLocalHttp) {
    throw new ManifestValidationError(
      `Manifest field '${fieldPath}' must use https:// (or localhost/127.0.0.1 for local testing).`,
    );
  }
  return raw;
}

function assertPositiveInt(value: unknown, fieldPath: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value <= 0) {
    throw new ManifestValidationError(
      `Manifest field '${fieldPath}' must be a positive integer byte count.`,
    );
  }
  return value;
}

function parseAsset(raw: unknown, fieldPath: string): EngineAssetEntry {
  if (!isRecord(raw)) {
    throw new ManifestValidationError(`Manifest field '${fieldPath}' must be an object.`);
  }
  const role = assertNonEmptyString(raw.role, `${fieldPath}.role`);
  if (!VALID_ROLES.has(role)) {
    throw new ManifestValidationError(`Unsupported asset role '${role}' at '${fieldPath}.role'.`);
  }
  const fileName = assertNonEmptyString(raw.fileName, `${fieldPath}.fileName`);
  if (fileName.includes("..") || fileName.includes("/") || fileName.includes("\\")) {
    throw new ManifestValidationError(
      `Asset fileName '${fileName}' at '${fieldPath}.fileName' must be a single basename.`,
    );
  }
  const sha256 = assertNonEmptyString(raw.sha256, `${fieldPath}.sha256`).toLowerCase();
  if (!SHA256_HEX_RE.test(sha256)) {
    throw new ManifestValidationError(
      `Asset SHA-256 at '${fieldPath}.sha256' must be 64 lowercase hexadecimal characters.`,
    );
  }
  return {
    role: role as EngineAssetRole,
    fileName,
    url: assertSafeUrl(raw.url, `${fieldPath}.url`),
    bytes: assertPositiveInt(raw.bytes, `${fieldPath}.bytes`),
    sha256,
    contentType: assertNonEmptyString(raw.contentType, `${fieldPath}.contentType`),
  };
}

function parseTierEntry(
  raw: unknown,
  expectedId: EngineTierId,
  expectedFamily: EngineFamily,
  fieldPath: string,
): EngineTierEntry {
  if (!isRecord(raw)) {
    throw new ManifestValidationError(`Manifest tier '${fieldPath}' must be an object.`);
  }
  const id = assertNonEmptyString(raw.id, `${fieldPath}.id`);
  if (id !== expectedId) {
    throw new ManifestValidationError(
      `Manifest tier id mismatch at '${fieldPath}.id': expected '${expectedId}', got '${id}'.`,
    );
  }
  const family = assertNonEmptyString(raw.family, `${fieldPath}.family`);
  if (family !== expectedFamily) {
    throw new ManifestValidationError(
      `Manifest tier family mismatch at '${fieldPath}.family': expected '${expectedFamily}', got '${family}'.`,
    );
  }
  if (!Array.isArray(raw.assets) || raw.assets.length === 0) {
    throw new ManifestValidationError(`Manifest tier '${fieldPath}.assets' must be a non-empty array.`);
  }
  const assets = raw.assets.map((item, idx) => parseAsset(item, `${fieldPath}.assets[${idx}]`));
  const computedTotal = assets.reduce((sum, item) => sum + item.bytes, 0);
  const declaredTotal = assertPositiveInt(raw.totalBytes, `${fieldPath}.totalBytes`);
  if (declaredTotal !== computedTotal) {
    throw new ManifestValidationError(
      `Manifest tier '${fieldPath}.totalBytes' (${declaredTotal}) does not match asset sum (${computedTotal}).`,
    );
  }

  return {
    id: expectedId,
    family: expectedFamily,
    label: assertNonEmptyString(raw.label, `${fieldPath}.label`),
    version: assertNonEmptyString(raw.version, `${fieldPath}.version`),
    license: assertNonEmptyString(raw.license, `${fieldPath}.license`),
    licenseUrl: assertSafeUrl(raw.licenseUrl, `${fieldPath}.licenseUrl`),
    sourceUrl: assertSafeUrl(raw.sourceUrl, `${fieldPath}.sourceUrl`),
    requiresCrossOriginIsolation: raw.requiresCrossOriginIsolation === true,
    desktopOnlyWarning: raw.desktopOnlyWarning === true,
    warningMessage:
      typeof raw.warningMessage === "string" && raw.warningMessage.trim().length > 0
        ? raw.warningMessage.trim()
        : undefined,
    totalBytes: computedTotal,
    assets,
  };
}

/**
 * Parse and strictly validate an engine manifest JSON payload fetched from R2.
 */
export function parseEngineManifest(raw: unknown): EngineManifest {
  if (!isRecord(raw)) {
    throw new ManifestValidationError("Engine manifest must be a JSON object.");
  }
  if (raw.schemaVersion !== 1) {
    throw new ManifestValidationError(
      `Unsupported engine manifest schemaVersion: ${String(raw.schemaVersion)}. Expected 1.`,
    );
  }
  const manifestVersion = assertNonEmptyString(raw.manifestVersion, "manifestVersion");
  if (!SAFE_VERSION_RE.test(manifestVersion)) {
    throw new ManifestValidationError(
      `Invalid manifestVersion '${manifestVersion}'. Use only letters, digits, '.', '_', or '-'.`,
    );
  }

  if (!isRecord(raw.stockfish)) {
    throw new ManifestValidationError("Manifest field 'stockfish' must be an object.");
  }
  const stockfish = {} as Record<StockfishTierId, EngineTierEntry>;
  for (const tierId of REQUIRED_STOCKFISH_TIERS) {
    stockfish[tierId] = parseTierEntry(raw.stockfish[tierId], tierId, "stockfish", `stockfish.${tierId}`);
  }

  return {
    schemaVersion: 1,
    manifestVersion,
    generatedAt: assertNonEmptyString(raw.generatedAt, "generatedAt"),
    baseUrl: assertSafeUrl(raw.baseUrl, "baseUrl"),
    licensesUrl:
      raw.licensesUrl !== undefined && raw.licensesUrl !== null
        ? assertSafeUrl(raw.licensesUrl, "licensesUrl")
        : undefined,
    stockfish,
  };
}

export async function fetchEngineManifest(
  manifestUrl: string,
  options?: { fetchImpl?: typeof fetch; signal?: AbortSignal },
): Promise<EngineManifest> {
  const fetchFn = options?.fetchImpl ?? fetch;
  const response = await fetchFn(engineDownloadUrl(manifestUrl), {
    mode: "cors",
    credentials: "omit",
    cache: "no-cache",
    signal: options?.signal,
  });
  if (!response.ok) {
    throw new Error(
      `Failed to load engine manifest (${response.status} ${response.statusText}).`,
    );
  }
  const raw = (await response.json()) as unknown;
  return parseEngineManifest(raw);
}

export function resolveStockfishTierId(
  choice: StockfishTierChoice,
  crossOriginIsolated: boolean,
): StockfishTierId {
  if (choice === "lite") {
    return "stockfish-19-lite-single";
  }
  return crossOriginIsolated ? "stockfish-19" : "stockfish-19-single";
}

export function listManifestTiers(manifest: EngineManifest): EngineTierEntry[] {
  return REQUIRED_STOCKFISH_TIERS.map((tierId) => manifest.stockfish[tierId]);
}

export function getEngineTierEntry(
  manifest: EngineManifest,
  tierId: EngineTierId,
): EngineTierEntry {
  return manifest.stockfish[tierId];
}

export function isHeavyEngineTier(tier: Pick<EngineTierEntry, "totalBytes">): boolean {
  return tier.totalBytes > HEAVY_BYTES_THRESHOLD;
}

export function formatMegabytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0.0 MB";
  return `${(bytes / (1024 * 1024)).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`;
}
