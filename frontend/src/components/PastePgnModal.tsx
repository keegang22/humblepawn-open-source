/** Modal for loading pasted PGNs into an ephemeral analysis session (is_ephemeral = true, excluded from library/stats/puzzles). */
import { useEffect, useState } from "react";
import { ClipboardPaste, Loader2, Play, ShieldAlert, X } from "lucide-react";
import { ANALYZE_ACTION_LABEL } from "../config/brand";
import type { Side } from "../types/api";

interface PastePgnModalProps {
  open: boolean;
  isAnalyzing: boolean;
  onClose: () => void;
  onSubmitPgn: (
    pgn: string,
    userColor: Side | null,
    analyzeNow: boolean,
  ) => Promise<void>;
}

export function PastePgnModal({
  open,
  isAnalyzing,
  onClose,
  onSubmitPgn,
}: PastePgnModalProps) {
  const [pgnText, setPgnText] = useState("");
  const [pgnColor, setPgnColor] = useState<"auto" | Side>("auto");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const handleSubmit = async (analyzeNow: boolean) => {
    const trimmed = pgnText.trim();
    if (!trimmed) return;
    setError(null);
    setSubmitting(true);
    try {
      await onSubmitPgn(
        trimmed,
        pgnColor === "auto" ? null : pgnColor,
        analyzeNow,
      );
      setPgnText("");
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load PGN.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="paste-pgn-modal-title"
      onClick={onClose}
    >
      <div
        className="w-full max-w-lg rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-panel)] p-5 text-slate-900 shadow-2xl dark:text-slate-100"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div className="flex items-center gap-2">
            <ClipboardPaste className="h-4 w-4 text-sky-700 dark:text-sky-400" />
            <h2
              id="paste-pgn-modal-title"
              className="text-base font-semibold"
            >
              Paste a PGN
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md text-slate-600 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
            aria-label="Close Paste PGN modal"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-3 space-y-3.5">
          <div className="flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-[11px] text-amber-900 dark:border-amber-500/35 dark:bg-amber-500/15 dark:text-amber-300">
            <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>
              Pasted PGNs run in an <strong>ephemeral session</strong>{" "}
              (<code className="font-mono">is_ephemeral = true</code>) — they
              analyze immediately in memory and are never saved to permanent
              history, Stats, or Puzzles.
            </span>
          </div>

          <div>
            <label
              htmlFor="modal-pgn-textarea"
              className="mb-1.5 block text-xs font-medium text-slate-700 dark:text-slate-300"
            >
              PGN Text
            </label>
            <textarea
              id="modal-pgn-textarea"
              value={pgnText}
              onChange={(e) => setPgnText(e.target.value)}
              rows={9}
              placeholder={`[Event "Live Chess"]\n[White "Player1"]\n[Black "Player2"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 ...`}
              className="w-full resize-y rounded-lg border border-slate-500 bg-[var(--bg-elevated)] p-2.5 font-mono text-[11px] leading-relaxed text-slate-900 placeholder:text-slate-500 focus-visible:ring-2 focus-visible:ring-sky-700 dark:text-slate-100 dark:placeholder:text-slate-400 dark:focus-visible:ring-sky-400"
            />
          </div>

          <div>
            <span className="mb-1.5 block text-xs font-medium text-slate-700 dark:text-slate-300">
              Your Color
            </span>
            <div className="grid grid-cols-3 gap-1.5">
              {(
                [
                  { value: "white", label: "White" },
                  { value: "black", label: "Black" },
                  { value: "auto", label: "Auto" },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => setPgnColor(opt.value)}
                  className={`rounded-lg border px-2 py-1.5 text-xs font-semibold transition ${
                    pgnColor === opt.value
                      ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                      : "border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-slate-700 hover:bg-[var(--bg-hover)] dark:text-slate-300"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {error && (
            <div className="rounded-lg border border-rose-400 bg-rose-100 px-3 py-2 text-xs text-rose-900 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300">
              {error}
            </div>
          )}

          <div className="flex flex-col gap-2 pt-1 sm:flex-row">
            <button
              type="button"
              disabled={submitting || isAnalyzing || !pgnText.trim()}
              onClick={() => void handleSubmit(true)}
              className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-blue-700 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-blue-800 disabled:opacity-50 dark:bg-blue-600 dark:hover:bg-blue-500"
            >
              {submitting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5" />
              )}
              Load &amp; {ANALYZE_ACTION_LABEL}
            </button>
            <button
              type="button"
              disabled={submitting || !pgnText.trim()}
              onClick={() => void handleSubmit(false)}
              className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2 text-xs font-medium text-slate-700 transition hover:bg-[var(--bg-hover)] disabled:opacity-50 dark:text-slate-200"
            >
              Load Only (No {ANALYZE_ACTION_LABEL})
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
