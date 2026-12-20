import { useEffect, useState } from "react";
import { Copy, ExternalLink, Heart, Info, X } from "lucide-react";
import { SUPPORT_CONTENT } from "../config/supportContent";

interface SupportModalProps {
  open: boolean;
  onClose: () => void;
  onCopiedEmail: () => void;
}

export function SupportModal({
  open,
  onClose,
  onCopiedEmail,
}: SupportModalProps) {
  const [copyFailed, setCopyFailed] = useState(false);
  const [serverTooltipOpen, setServerTooltipOpen] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const handleCopyEmail = async () => {
    try {
      await navigator.clipboard.writeText(SUPPORT_CONTENT.contactEmail);
      setCopyFailed(false);
      onCopiedEmail();
    } catch {
      setCopyFailed(true);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="support-modal-title"
      onClick={onClose}
    >
      <div
        className="max-h-[92dvh] w-full max-w-lg overflow-y-auto rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-panel)] p-6 text-slate-900 shadow-2xl dark:text-slate-100"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-[var(--border-subtle)] pb-3.5">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-pink-700 text-white">
              <Heart className="h-4 w-4" />
            </div>
            <h2
              id="support-modal-title"
              className="text-lg font-semibold tracking-tight"
            >
              {SUPPORT_CONTENT.title}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md text-slate-600 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
            aria-label="Close support modal"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 space-y-5 text-sm leading-relaxed text-slate-700 dark:text-slate-300">
          {copyFailed && (
            <p role="alert" className="text-xs text-rose-900 dark:text-rose-300">
              Clipboard access failed. Select the address to copy it or{" "}
              <a className="underline" href={`mailto:${SUPPORT_CONTENT.contactEmail}`}>open your email app</a>.
            </p>
          )}
          {/* Intro + click-to-copy email */}
          <p>
            {SUPPORT_CONTENT.introPrefix}{" "}
            <button
              type="button"
              onClick={() => void handleCopyEmail()}
              className="inline-flex items-center gap-1 rounded bg-sky-100 px-1.5 py-0.5 font-mono text-xs font-semibold text-sky-900 underline transition hover:bg-sky-200 dark:bg-sky-500/20 dark:text-sky-300 dark:hover:bg-sky-500/30"
              title="Click to copy email address"
            >
              {SUPPORT_CONTENT.contactEmail}
              <Copy className="h-3 w-3" />
            </button>
            .
          </p>

          {/* Primary Ko-fi Support CTA */}
          <div className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-4">
            <a
              href={SUPPORT_CONTENT.supportUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex w-full items-center justify-center gap-2 whitespace-nowrap rounded-lg bg-pink-700 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-pink-800 focus-visible:ring-2 focus-visible:ring-sky-700 dark:focus-visible:ring-sky-400"
            >
              <Heart className="h-4 w-4" />
              {SUPPORT_CONTENT.supportButtonLabel}
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
            <p className="text-center text-[11px] text-slate-600 dark:text-slate-400">
              {SUPPORT_CONTENT.taxDisclaimer}
            </p>
          </div>

          {/* Future Plans */}
          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-400">
              {SUPPORT_CONTENT.futurePlansHeading}
            </h3>
            <ul className="mt-2 space-y-2 text-xs">
              {SUPPORT_CONTENT.futurePlans.map((plan) => (
                <li key={plan.id} className="flex items-start gap-2">
                  <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-pink-600 dark:bg-pink-400" />
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium text-slate-900 dark:text-slate-100">
                      {plan.title}
                    </span>

                    {plan.tooltip && (
                      <div
                        className="relative inline-flex"
                        onMouseEnter={() => setServerTooltipOpen(true)}
                        onMouseLeave={() => setServerTooltipOpen(false)}
                      >
                        <button
                          type="button"
                          onClick={() => setServerTooltipOpen((v) => !v)}
                          onFocus={() => setServerTooltipOpen(true)}
                          onBlur={() => setServerTooltipOpen(false)}
                          className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-slate-400 bg-[var(--bg-elevated)] text-slate-700 hover:bg-[var(--bg-hover)] dark:border-slate-600 dark:text-slate-300"
                          aria-label="Details about Better servers"
                          aria-expanded={serverTooltipOpen}
                        >
                          <Info className="h-3.5 w-3.5" />
                        </button>
                        {serverTooltipOpen && (
                          <div
                            role="tooltip"
                            className="absolute left-0 top-full z-50 mt-1.5 w-72 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-panel)] p-3 text-[11px] leading-relaxed text-slate-800 shadow-2xl dark:text-slate-200"
                          >
                            {plan.tooltip}
                          </div>
                        )}
                      </div>
                    )}

                    {plan.hasCopyEmail && (
                      <button
                        type="button"
                        onClick={() => void handleCopyEmail()}
                        className="inline-flex items-center gap-1 rounded bg-sky-100 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-sky-900 underline hover:bg-sky-200 dark:bg-sky-500/20 dark:text-sky-300 dark:hover:bg-sky-500/30"
                      >
                        {SUPPORT_CONTENT.contactEmail}
                        <Copy className="h-2.5 w-2.5" />
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </div>

          {/* What is HumblePawn? */}
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-400">
              {SUPPORT_CONTENT.aboutHeading}
            </h3>
            <p className="mt-1.5 text-xs leading-relaxed text-slate-700 dark:text-slate-300">
              {SUPPORT_CONTENT.aboutBody}
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
