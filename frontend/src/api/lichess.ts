/** Reads public Lichess games over the visitor's own connection. Lichess throttles the shared address of our server. */
import type { ImportCounts, LichessRow, RemoteGamePreview } from "../types/api";

const BATCH = 50;
const RATE_LIMIT_MS = 60_000;
const RETRY_MS = [2_000, 5_000, 10_000];

export interface LichessImportOptions {
  signal: AbortSignal;
  /** Saves one batch on our server. */
  save: (rows: LichessRow[]) => Promise<ImportCounts>;
  onCounts: (counts: ImportCounts) => void;
  onStatus: (message: string) => void;
  fetcher?: typeof fetch;
  wait?: (ms: number, signal: AbortSignal) => Promise<void>;
}

function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const stop = () => { clearTimeout(timer); reject(signal.reason); };
    const timer = setTimeout(() => { signal.removeEventListener("abort", stop); resolve(); }, ms);
    if (signal.aborted) stop();
    else signal.addEventListener("abort", stop, { once: true });
  });
}

async function* lines(body: ReadableStream<Uint8Array>) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      const parts = buffer.split("\n");
      buffer = done ? "" : parts.pop() ?? "";
      for (const part of parts) if (part.trim()) yield part;
      if (done) return;
    }
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}

/** Client errors other than a rate limit will not succeed on a retry. */
function permanent(problem: unknown) {
  const status = (problem as { status?: unknown } | null)?.status;
  return typeof status === "number" && status >= 400 && status < 500 && status !== 429;
}

/** Opens one export stream, newest game first. */
async function openExport(username: string, params: Record<string, string>, signal?: AbortSignal,
  fetcher: typeof fetch = fetch.bind(globalThis)) {
  const query = new URLSearchParams({
    sort: "dateDesc", pgnInJson: "true", clocks: "true", evals: "true", opening: "true", ...params,
  });
  const response = await fetcher(
    `https://lichess.org/api/games/user/${encodeURIComponent(username)}?${query}`,
    { headers: { Accept: "application/x-ndjson" }, credentials: "omit", referrerPolicy: "origin", signal },
  );
  if (response.ok && response.body) return response.body;
  const message = response.status === 404 ? `Lichess account "${username}" was not found.`
    : response.status === 429 ? "Lichess is limiting requests (HTTP 429). Wait a minute and try again."
    : `Lichess returned HTTP ${response.status}.`;
  throw Object.assign(new Error(message), { status: response.status });
}

/** Reads the newest standard games once, without retrying. */
export async function fetchRecentLichessGames(username: string, max: number, signal?: AbortSignal,
  fetcher?: typeof fetch): Promise<LichessRow[]> {
  const rows: LichessRow[] = [];
  for await (const line of lines(await openExport(username, { max: String(max) }, signal, fetcher))) {
    const row = JSON.parse(line) as LichessRow;
    if (row.variant === "standard") rows.push(row);
  }
  return rows;
}

export function lichessPreview(row: LichessRow, username: string): RemoteGamePreview {
  const header = (name: string) => row.pgn.match(new RegExp(`^\\[${name} "(.*)"\\]`, "m"))?.[1] ?? "?";
  const [white, black, target] = [header("White"), header("Black"), username.trim().toLowerCase()];
  return {
    game_id: row.id, source: "lichess", pgn: row.pgn, white, black,
    user_color: white.toLowerCase() === target ? "white" : black.toLowerCase() === target ? "black" : null,
    result: header("Result"),
    time_control: row.clock ? `${row.clock.initial}+${row.clock.increment}` : null,
    opening_eco: row.opening?.eco ?? null, opening_name: row.opening?.name ?? null,
    total_plies: row.moves?.split(" ").filter(Boolean).length ?? 0,
    created_at: new Date(row.createdAt).toISOString(), lichess_row: row,
  };
}

export async function importLichessArchive(username: string, options: LichessImportOptions): Promise<ImportCounts> {
  const { signal, save, onCounts, onStatus, wait = pause } = options;
  const totals: ImportCounts = { imported: 0, skipped: 0, failed: 0 };
  const saved = new Set<string>();
  let until: number | null = null;
  let retries = 0;

  while (true) {
    let delay: number;
    try {
      onStatus(until === null ? "Connecting" : "Downloading games");
      // One request streams everything, because Lichess limits how many requests an address makes.
      const stream = await openExport(username, until === null ? {} : { until: String(until) }, signal, options.fetcher);
      onStatus("Downloading games");
      let batch: LichessRow[] = [];
      const flush = async () => {
        if (!batch.length) return;
        signal.throwIfAborted();
        const result = await save(batch);
        totals.imported += result.imported;
        totals.skipped += result.skipped;
        totals.failed += result.failed;
        for (const row of batch) saved.add(row.id);
        // Overlap the last millisecond. Saved IDs drop the repeats.
        until = batch[batch.length - 1].createdAt + 1;
        batch = [];
        retries = 0;
        onCounts({ ...totals });
      };
      for await (const line of lines(stream)) {
        const row = JSON.parse(line) as LichessRow;
        if (saved.has(row.id)) continue;
        batch.push(row);
        if (batch.length === BATCH) await flush();
      }
      await flush();
      onStatus("Import complete");
      return totals;
    } catch (problem) {
      if (signal.aborted || permanent(problem) || retries >= RETRY_MS.length) throw problem;
      const limited = (problem as { status?: number }).status === 429;
      delay = limited ? RATE_LIMIT_MS : RETRY_MS[retries];
      retries += 1;
    }
    onStatus(`Retrying in ${delay / 1000}s`);
    await wait(delay, signal);
  }
}
