import { ChevronFirst, ChevronLast, ChevronLeft, ChevronRight } from "lucide-react";

interface Props {
  ply: number;
  maxPly: number;
  onSelectPly: (ply: number) => void;
  disabled?: boolean;
  shortcuts?: boolean;
}

export function MoveNavigation({ ply, maxPly, onSelectPly, disabled, shortcuts }: Props) {
  const buttons = [
    { label: "First move", shortcut: "Home", target: 0, Icon: ChevronFirst },
    { label: "Previous move", shortcut: "Left Arrow", target: ply - 1, Icon: ChevronLeft },
    { label: "Next move", shortcut: "Right Arrow", target: ply + 1, Icon: ChevronRight },
    { label: "Last move", shortcut: "End", target: maxPly, Icon: ChevronLast },
  ];
  return (
    <div role="group" aria-label="Move navigation" className="flex items-center gap-1">
      {buttons.map(({ label, shortcut, target, Icon }) => (
        <button
          key={label}
          type="button"
          onClick={() => onSelectPly(target)}
          disabled={disabled || target === ply || target < 0 || target > maxPly}
          className="inline-flex h-8 w-8 items-center justify-center rounded-md bg-[var(--bg-elevated)] text-slate-700 transition hover:bg-[var(--bg-hover)] hover:text-slate-900 disabled:opacity-40 dark:text-slate-200 dark:hover:text-slate-100"
          title={shortcuts ? `${label} (${shortcut})` : label}
          aria-label={label}
        >
          <Icon className="h-4 w-4" />
        </button>
      ))}
    </div>
  );
}
