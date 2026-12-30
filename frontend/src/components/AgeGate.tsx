import { useLayoutEffect, useState, type ReactNode } from "react";
import {
  APP_NAME, GUIDE_PATH, HOME_DESCRIPTION, HOME_HEADING, MINIMUM_AGE, NON_AFFILIATION_NOTICE, PGN_PATH, PUZZLES_PATH,
} from "../config/brand";
import { preference, savePreference } from "../workspace/preferences";
import { LegalModal, type LegalModalTab } from "./LegalModal";

const KEY = "age_confirmed";

/** Ask for the visitor's age before the app loads or sends any request. */
export function AgeGate({ children }: { children: ReactNode }) {
  const [confirmed, setConfirmed] = useState(() => Number(preference(KEY)) >= MINIMUM_AGE);
  const [declined, setDeclined] = useState(false);
  const [legalTab, setLegalTab] = useState<LegalModalTab | null>(null);

  useLayoutEffect(() => {
    if (!confirmed) document.documentElement.classList.toggle("dark", preference("theme") !== "light");
  }, [confirmed]);

  if (confirmed) return children;

  const legalLink = (tab: LegalModalTab, name: string) => (
    <button type="button" className="underline underline-offset-2" onClick={() => setLegalTab(tab)}>{name}</button>
  );
  return (
    <main className="mx-auto max-w-xl px-6 py-[8vh] text-ink">
      <h1 className="text-2xl font-bold">{HOME_HEADING}</h1>
      <p className="my-4">{HOME_DESCRIPTION}</p>
      <section aria-labelledby="age-question" className="my-6 rounded-xl border border-line-strong bg-surface p-5">
        <h2 id="age-question" className="text-lg font-semibold">Are you {MINIMUM_AGE} or older?</h2>
        {declined ? (
          <p role="status" className="mt-2">You must be {MINIMUM_AGE} or older to use {APP_NAME}.</p>
        ) : (
          <>
            <p className="mt-2 text-sm text-ink-secondary">
              {APP_NAME} is for adults only. Your answer is saved in this browser.
            </p>
            <div className="mt-4 flex flex-wrap gap-3">
              <button type="button" className="min-h-11 rounded-lg bg-blue-700 px-4 font-semibold text-white hover:bg-blue-800"
                onClick={() => {
                  savePreference(KEY, String(MINIMUM_AGE));
                  setConfirmed(true);
                }}>
                Yes, I’m {MINIMUM_AGE} or older
              </button>
              <button type="button" className="min-h-11 rounded-lg border border-line-strong px-4 font-semibold hover:bg-[var(--bg-hover)]"
                onClick={() => setDeclined(true)}>
                No
              </button>
            </div>
          </>
        )}
      </section>
      <a className="underline" href={GUIDE_PATH}>How to analyze your first game</a>
      <a className="mt-2 block underline" href={PGN_PATH}>Stockfish PGN analysis</a>
      <a className="mt-2 block underline" href={PUZZLES_PATH}>Chess puzzles from your games</a>
      <p className="mt-6 flex flex-wrap gap-4 text-sm">
        {legalLink("terms", "Terms of Service")}
        {legalLink("privacy", "Privacy Policy")}
      </p>
      <p className="mt-3 text-xs text-ink-secondary">{NON_AFFILIATION_NOTICE}</p>
      <LegalModal open={legalTab !== null} activeTab={legalTab ?? "terms"} onSelectTab={setLegalTab}
        onClose={() => setLegalTab(null)} />
    </main>
  );
}
