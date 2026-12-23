import { BookOpen, Undo2 } from "lucide-react";

interface Options {
  disabled: boolean;
  liveTakeBack: boolean;
  setLiveTakeBack: (enabled: boolean) => void;
  targetOpenings: boolean;
  setTargetOpenings: (enabled: boolean) => void;
}

export function MatchOptions({
  disabled, liveTakeBack, setLiveTakeBack, targetOpenings, setTargetOpenings,
}: Options) {
  return (
    <fieldset disabled={disabled} className="space-y-3 text-sm">
      <legend className="sr-only">Training options</legend>
      <label className="flex items-start gap-2">
        <input name="liveTakeBack" type="checkbox" className="mt-0.5 size-4 shrink-0 accent-action" checked={liveTakeBack}
          onChange={event => setLiveTakeBack(event.target.checked)} />
        <span>
          <span className="inline-flex items-center gap-1.5 font-semibold">
            <Undo2 className="h-4 w-4" /> Live Take-Back Coach
          </span>
          <span className="block text-xs leading-relaxed text-[var(--text-secondary)]">
            Pause after a drop of at least 10 points in win chance. Retry, see the best move or play on.
          </span>
        </span>
      </label>
      <label className="flex items-start gap-2">
        <input name="targetOpenings" type="checkbox" className="mt-0.5 size-4 shrink-0 accent-action" checked={targetOpenings}
          onChange={event => setTargetOpenings(event.target.checked)} />
        <span>
          <span className="inline-flex items-center gap-1.5 font-semibold">
            <BookOpen className="h-4 w-4" /> Target Weakest Openings
          </span>
          <span className="block text-xs leading-relaxed text-[var(--text-secondary)]">
            Practice difficult openings when a matching line is available in your history.
          </span>
        </span>
      </label>
    </fieldset>
  );
}
