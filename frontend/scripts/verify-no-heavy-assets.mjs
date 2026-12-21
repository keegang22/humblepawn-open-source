import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const DEFAULT_MAX_ASSET_BYTES = 2_000_000;
export const FORBIDDEN_EXTENSIONS = [".wasm", ".onnx", ".nnue", ".map", ".py", ".pyc", ".ts", ".tsx", ".pem", ".key", ".sql", ".db", ".sqlite", ".sqlite3"];
const privateContent = /sourceMappingURL=data:|github\.com\/[^/\s]+\/chess-coach\b|-----BEGIN [A-Z ]*PRIVATE KEY-----|postgres(?:ql)?:\/\/[^/\s]+@|(?:gh[pousr]_|github_pat_|sk-proj-|sk_live_|npg_|AIza)[\w-]{20,}/i;

/**
 * Recursively scan a build output directory and fail if any file uses a forbidden
 * engine binary extension or exceeds the configured byte limit.
 */
export async function verifyNoHeavyAssets(
  distDir,
  { maxBytes = DEFAULT_MAX_ASSET_BYTES, forbiddenExtensions = FORBIDDEN_EXTENSIONS } = {},
) {
  const resolvedRoot = path.resolve(distDir);
  const violations = [];
  const normalizedExts = new Set(forbiddenExtensions.map((ext) => ext.toLowerCase()));
  let fileCount = 0;
  let largestFile = null;

  async function walk(currentDir) {
    const entries = await readdir(currentDir, { withFileTypes: true });
    for (const entry of entries) {
      const fullPath = path.join(currentDir, entry.name);
      if (entry.isSymbolicLink() || entry.name.startsWith(".") || /(?:backup|recovery)[-_ ]?codes?|\.(?:db|sqlite3?)-(?:wal|journal|shm)$/i.test(entry.name)) {
        violations.push({ type: "private_path", detail: "Hidden, linked or private file in build output." });
        continue;
      }
      if (entry.isDirectory()) {
        await walk(fullPath);
        continue;
      }
      if (!entry.isFile()) {
        continue;
      }
      fileCount += 1;
      const info = await stat(fullPath);
      const relPath = path.relative(resolvedRoot, fullPath).replace(/\\/g, "/");
      const ext = path.extname(entry.name).toLowerCase();
      if (info.size <= maxBytes && privateContent.test(await readFile(fullPath, "utf8"))) {
        violations.push({ type: "private_content", detail: "Possible credential, private repository link or inline source map in build output." });
      }

      if (!largestFile || info.size > largestFile.bytes) {
        largestFile = { path: relPath, bytes: info.size };
      }

      if (normalizedExts.has(ext)) {
        violations.push({
          type: "forbidden_extension",
          path: relPath,
          bytes: info.size,
          detail: `Forbidden file type '${ext}' found in dist (${relPath}).`,
        });
      }

      if (info.size > maxBytes) {
        violations.push({
          type: "oversized_file",
          path: relPath,
          bytes: info.size,
          detail: `Asset '${relPath}' is ${(info.size / 1_000_000).toFixed(2)} MB (${info.size} bytes), exceeding the ${(maxBytes / 1_000_000).toFixed(2)} MB Render limit.`,
        });
      }
    }
  }

  await walk(resolvedRoot);
  return {
    ok: violations.length === 0,
    distDir: resolvedRoot,
    fileCount,
    largestFile,
    violations,
  };
}

const isMainModule =
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));

if (isMainModule) {
  const scriptDir = path.dirname(fileURLToPath(import.meta.url));
  const targetDir = process.argv[2]
    ? path.resolve(process.argv[2])
    : path.resolve(scriptDir, "..", "dist");

  const result = await verifyNoHeavyAssets(targetDir);
  if (!result.ok) {
    console.error("[verify-no-heavy-assets] BUILD FAILED — heavy or forbidden assets detected:");
    for (const v of result.violations) {
      console.error(`  - ${v.detail}`);
    }
    process.exit(1);
  }

  const maxLabel = result.largestFile
    ? `${result.largestFile.path} (${(result.largestFile.bytes / 1_000).toFixed(1)} KB)`
    : "none";
  console.log(
    `[verify-no-heavy-assets] OK — scanned ${result.fileCount} files in ${result.distDir}; zero .wasm/.onnx/.nnue; largest: ${maxLabel}`,
  );
}
