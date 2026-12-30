import { ModalFrame } from "./ModalFrame";
import { ExternalLink, FileText, Scale, Shield, X } from "lucide-react";
import {
  LICENSES_CONTENT,
  PRIVACY_POLICY_CONTENT,
  STORAGE_INVENTORY,
  TERMS_OF_SERVICE_CONTENT,
} from "../config/legalContent";

export type LegalModalTab = "privacy" | "terms" | "licenses";

interface LegalModalProps {
  open: boolean;
  activeTab: LegalModalTab;
  onSelectTab: (tab: LegalModalTab) => void;
  onClose: () => void;
}

export function LegalModal({
  open,
  activeTab,
  onSelectTab,
  onClose,
}: LegalModalProps) {
  if (!open) return null;

  return (
    <ModalFrame titleId="legal-modal-title" onClose={onClose} data-legal-dialog className="max-w-2xl open:flex open:flex-col">
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-line px-4 py-3 sm:px-5">
        <h2 id="legal-modal-title" className="text-base font-semibold">
          {activeTab === "privacy"
            ? PRIVACY_POLICY_CONTENT.title
            : activeTab === "terms"
              ? TERMS_OF_SERVICE_CONTENT.title
              : LICENSES_CONTENT.title}
        </h2>
        <button
          type="button"
          onClick={onClose}
          className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-slate-600 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
          aria-label="Close legal modal"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Tabs */}
      <div role="group" aria-label="Legal sections" className="grid shrink-0 grid-cols-3 gap-1 border-b border-line bg-elevated px-2 py-2 text-xs sm:flex sm:px-5">
        {(
          [
            { id: "privacy", label: "Privacy Policy", Icon: Shield },
            { id: "terms", label: "Terms of Service", Icon: FileText },
            { id: "licenses", label: "Licenses", Icon: Scale },
          ] as const
        ).map(({ id, label, Icon }) => {
          const active = activeTab === id;
          return (
            <button
              key={id}
              type="button"
              aria-pressed={active}
              onClick={() => onSelectTab(id)}
              className={`inline-flex min-h-10 items-center justify-center gap-1 rounded-lg border px-1.5 py-1.5 sm:gap-1.5 sm:px-3 font-semibold transition ${
                active
                  ? "border-sky-400 bg-sky-100 text-sky-900 dark:border-sky-500/40 dark:bg-sky-500/20 dark:text-sky-300"
                  : "border-transparent text-slate-600 hover:bg-[var(--bg-hover)] hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
              }`}
            >
              <Icon className="hidden h-3.5 w-3.5 shrink-0 sm:block" />
              {label}
            </button>
          );
        })}
      </div>

      <div className="min-h-0 space-y-4 overflow-y-auto overscroll-contain p-4 sm:p-5 text-xs leading-relaxed text-slate-700 dark:text-slate-300">
        {activeTab === "privacy" && (
          <>
            <div className="text-[11px] text-slate-600 dark:text-slate-400">
              Last updated: {PRIVACY_POLICY_CONTENT.lastUpdated}
            </div>
            <p className="rounded-lg border border-emerald-400 bg-emerald-50 p-3 font-medium text-emerald-950 dark:border-emerald-500/35 dark:bg-emerald-500/15 dark:text-emerald-200">
              {PRIVACY_POLICY_CONTENT.summary}
            </p>

            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-900 dark:text-slate-100">
                Browser &amp; Local Storage Inventory
              </h3>
              <div className="overflow-x-auto rounded-lg border border-[var(--border-subtle)]">
                <table className="w-full border-collapse text-left text-[11px]">
                  <thead className="bg-[var(--bg-elevated)] text-slate-900 dark:text-slate-100">
                    <tr>
                      <th className="border-b border-[var(--border-subtle)] px-2.5 py-2 font-semibold">
                        Location
                      </th>
                      <th className="border-b border-[var(--border-subtle)] px-2.5 py-2 font-semibold">
                        Key / Table
                      </th>
                      <th className="border-b border-[var(--border-subtle)] px-2.5 py-2 font-semibold">
                        Purpose
                      </th>
                      <th className="border-b border-[var(--border-subtle)] px-2.5 py-2 font-semibold">
                        Retention
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {STORAGE_INVENTORY.map((row) => (
                      <tr
                        key={row.keyName}
                        className="border-b border-[var(--border-subtle)] last:border-b-0"
                      >
                        <td className="px-2.5 py-2 font-medium text-slate-900 dark:text-slate-100">
                          {row.storage}
                        </td>
                        <td className="px-2.5 py-2 font-mono text-[10px]">
                          {row.keyName}
                        </td>
                        <td className="px-2.5 py-2">{row.purpose}</td>
                        <td className="px-2.5 py-2">{row.retention}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            {PRIVACY_POLICY_CONTENT.sections.map((sec) => (
              <section key={sec.heading} className="space-y-1">
                <h3 className="font-semibold text-slate-900 dark:text-slate-100">
                  {sec.heading}
                </h3>
                <p>{sec.body}</p>
              </section>
            ))}
          </>
        )}

        {activeTab === "terms" && (
          <>
            <div className="text-[11px] text-slate-600 dark:text-slate-400">
              Last updated: {TERMS_OF_SERVICE_CONTENT.lastUpdated}
            </div>
            {TERMS_OF_SERVICE_CONTENT.sections.map((sec) => (
              <section key={sec.heading} className="space-y-1">
                <h3 className="font-semibold text-slate-900 dark:text-slate-100">
                  {sec.heading}
                </h3>
                <p className="break-words">{sec.body}</p>
              </section>
            ))}
          </>
        )}

        {activeTab === "licenses" && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
              <p className="max-w-md">{LICENSES_CONTENT.intro}{" "}
                <a className="underline" href="/THIRD-PARTY-NOTICES.md" target="_blank" rel="noopener noreferrer">Third-party notices</a>{" · "}
                <a className="underline" href="/NOTICES.md">Dependency notices</a>{" · "}
                <a className="underline" href="/TAILWINDCSS-LICENSE.txt">Tailwind CSS license</a>{" · "}
                <a
                  className="underline"
                  href={LICENSES_CONTENT.engineNoticesUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Full engine attribution notice
                </a>
              </p>
              <a
                href={LICENSES_CONTENT.sourceCodeUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 rounded-md bg-blue-700 px-3 py-1.5 font-semibold text-white hover:bg-blue-800 dark:bg-blue-600 dark:hover:bg-blue-500"
              >
                Component source
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-900 dark:text-slate-100">
                Core Chess Engines, Models &amp; Assets
              </h3>
              <div className="space-y-2">
                {LICENSES_CONTENT.coreAttribution.map((item) => (
                  <div
                    key={item.component}
                    className="space-y-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3 py-2.5"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="font-semibold text-slate-900 dark:text-slate-100">
                          {item.component}
                        </div>
                        {item.copyright && (
                          <div className="mt-0.5 text-[11px] font-medium text-slate-700 dark:text-slate-300">
                            {item.copyright}
                          </div>
                        )}
                        <div className="mt-0.5 text-[11px] text-slate-600 dark:text-slate-400">
                          {item.notes}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-2">
                        <span className="rounded bg-sky-100 px-2 py-0.5 font-mono text-[10px] font-semibold text-sky-900 dark:bg-sky-500/20 dark:text-sky-300">
                          {item.license}
                        </span>
                        {item.url && !item.links && (
                          <a
                            href={item.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="text-sky-800 underline hover:text-sky-950 dark:text-sky-400"
                            aria-label={`${item.component} link`}
                          >
                            <ExternalLink className="h-3.5 w-3.5" />
                          </a>
                        )}
                      </div>
                    </div>
                    {item.links && item.links.length > 0 && (
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-0.5">
                        {item.links.map((link) => (
                          <a
                            key={link.url}
                            href={link.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-[11px] font-medium text-sky-800 underline hover:text-sky-950 dark:text-sky-400 dark:hover:text-sky-300"
                          >
                            {link.label}
                            <ExternalLink className="h-3 w-3" />
                          </a>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-900 dark:text-slate-100">
                Third-Party Dependency Manifest
              </h3>
              <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                {LICENSES_CONTENT.dependencyManifest.map((dep) => (
                  <div
                    key={dep.component}
                    className="flex items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] px-2.5 py-1.5"
                  >
                    <span className="truncate font-medium text-slate-900 dark:text-slate-100">
                      {dep.component}
                    </span>
                    <span className="shrink-0 font-mono text-[10px] text-slate-600 dark:text-slate-400">
                      {dep.license}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </>
        )}
      </div>
    </ModalFrame>
  );
}
