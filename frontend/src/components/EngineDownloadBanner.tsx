import { useEffect, useState } from "react";
import { AlertTriangle, Cpu, Loader2, X } from "lucide-react";
import {
  clearDownloadBanner,
  subscribeEngineDownloads,
  type EngineDownloadProgress,
} from "../engines/engineCache";
import { formatMegabytes } from "../engines/manifest";

export function EngineDownloadBanner() {
  const [downloads, setDownloads] = useState<EngineDownloadProgress[]>([]);

  useEffect(() => {
    return subscribeEngineDownloads((snapshot) => {
      setDownloads(
        snapshot.filter(
          (item) =>
            item.phase === "downloading" ||
            item.phase === "verifying" ||
            item.phase === "error",
        ),
      );
    });
  }, []);

  if (downloads.length === 0) return null;

  return (
    <div
      className="flex w-full flex-col gap-1.5"
      role="status"
      aria-live="polite"
      aria-label="Engine download status"
    >
      {downloads.map((item) => {
        const isError = item.phase === "error";
        return (
          <div
            key={item.tierId}
            className={`flex flex-col gap-1.5 rounded-xl border px-3 py-2 text-xs ${
              isError
                ? "border-rose-400 bg-rose-100 text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300"
                : "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/15 dark:text-sky-200"
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-1.5 font-semibold">
                {isError ? (
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                ) : (
                  <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" />
                )}
                <Cpu className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">
                  {isError
                    ? item.error ?? `Failed to download ${item.label}`
                    : item.phase === "verifying"
                      ? `Verifying ${item.label} SHA-256…`
                      : `Downloading ${item.label} (${item.fileName})`}
                </span>
              </div>
              <div className="flex shrink-0 items-center gap-2 tabular-nums">
                {!isError && (
                  <span>
                    {formatMegabytes(item.loadedBytes)} / {formatMegabytes(item.totalBytes)} (
                    {item.percent}%)
                  </span>
                )}
                {isError && (
                  <button
                    type="button"
                    onClick={() => clearDownloadBanner(item.tierId)}
                    className="inline-flex h-6 w-6 items-center justify-center rounded-md hover:bg-rose-200/70 dark:hover:bg-rose-500/25"
                    aria-label="Dismiss engine download error"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            </div>
            {!isError && (
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-sky-200 dark:bg-sky-950/70">
                <div
                  className="h-full rounded-full bg-blue-700 transition-all duration-150 dark:bg-sky-400"
                  style={{ width: `${Math.max(2, Math.min(100, item.percent))}%` }}
                />
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
