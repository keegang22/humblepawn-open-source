import { useEffect, useRef, useState } from "react";
import type { Square as Key } from "chess.js";
import { parseBoardInput, type SubmitMove } from "../utils/boardInput";

export function PromotionDialog({ from, to, cancel, submit }: {
  from: Key;
  to: Key;
  cancel: () => void;
  submit: SubmitMove;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const modal = dialog.current!;
    modal.showModal();
    return () => modal.close();
  }, []);

  return (
    <dialog ref={dialog} aria-label="Promote pawn" onCancel={cancel}
      className="m-auto rounded-xl border border-[var(--border-strong)] bg-[var(--bg-panel)] p-5 text-[var(--text-primary)] shadow-xl backdrop:bg-black/50">
      <h2 className="font-semibold">Promote the pawn on {to}</h2>
      <div className="my-4 grid grid-cols-2 gap-2">
        {([["q", "Queen"], ["r", "Rook"], ["b", "Bishop"], ["n", "Knight"]] as const).map(([piece, name]) => (
          <button type="button" key={piece} onClick={() => submit(from, to, piece)}
            className="min-h-11 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-6 font-semibold hover:bg-[var(--bg-hover)]">
            {name}
          </button>
        ))}
      </div>
      <button type="button" className="min-h-9 text-sm underline" onClick={cancel}>Cancel move</button>
    </dialog>
  );
}

export function MoveEntry({ fen, legalDests, submit }: {
  fen: string;
  legalDests: Map<Key, Key[]>;
  submit: SubmitMove;
}) {
  const [message, setMessage] = useState("");
  return (
    <form className="sr-only focus-within:not-sr-only focus-within:absolute focus-within:inset-x-1 focus-within:bottom-1 focus-within:z-30 focus-within:rounded-lg focus-within:border focus-within:border-[var(--border-strong)] focus-within:bg-[var(--bg-panel)] focus-within:p-3"
      onSubmit={event => {
        event.preventDefault();
        const input = event.currentTarget.elements.namedItem("chessMove") as HTMLInputElement;
        let move;
        try {
          move = parseBoardInput(fen, input.value);
        } catch {
          setMessage("Enter a legal move such as Nf3 or g1f3. Specify a piece for promotion.");
          return;
        }
        if (!legalDests.get(move.from)?.includes(move.to)) {
          setMessage("That move is unavailable in this position.");
          return;
        }
        setMessage("");
        input.value = "";
        submit(move.from, move.to, move.promotion);
      }}>
      <label className="text-xs font-semibold">Enter a move in SAN or UCI
        <input name="chessMove" autoComplete="off" maxLength={12} required
          onKeyDown={event => { if (event.key === "Escape") event.currentTarget.blur(); }}
          className="mt-1 block w-full rounded border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-2 py-1 text-sm" />
      </label>
      <span role="status" className="block text-xs">{message || "Press Enter to play or Escape to close."}</span>
    </form>
  );
}
