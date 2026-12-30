/** Right-side coach chat for a live match, with proactive "Speak to Me" comments and a token meter. */
import { useEffect, useRef, useState } from "react";
import { Loader2, MessageCircle, Send, X } from "lucide-react";
import { ApiError, fetchCoachChat, requestCoachComment, sendCoachChat } from "../api/client";
import { DEFAULT_TOKEN_CAP } from "../sparring/coachSettings";
import type { CoachChatMessage, CoachChatReply, CoachRegistryEntry, SavedMatch, UsageCostBreakdown } from "../types/api";
import { openWallet } from "../utils/walletEvents";

interface Props {
  match: SavedMatch;
  coach: CoachRegistryEntry;
  byokHeaders: Record<string, string>;
  connected: boolean;
  visible: boolean;
  paused: boolean;
  onSpendUsage: (usage?: UsageCostBreakdown | null) => void;
}

export function CoachChatDrawer({ match, coach, byokHeaders, connected, visible, paused, onSpendUsage }: Props) {
  const off = match.settings.zero_personality ?? false;
  const speak = match.settings.speak_to_me ?? false;
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<CoachChatMessage[]>([]);
  const [used, setUsed] = useState(0);
  const [cap, setCap] = useState(match.settings.token_cap ?? DEFAULT_TOKEN_CAP);
  const [unread, setUnread] = useState(0);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const asked = useRef("");
  const openRef = useRef(open);
  const list = useRef<HTMLDivElement | null>(null);
  const session = match.session_id;
  const plies = match.position.moves_uci.length;
  const ready = !off && connected;
  const headers = useRef(byokHeaders);

  useEffect(() => { headers.current = byokHeaders; }, [byokHeaders]);
  useEffect(() => { openRef.current = open; }, [open]);

  useEffect(() => {
    const controller = new AbortController();
    fetchCoachChat(session, controller.signal)
      .then(state => {
        setMessages(state.messages);
        setUsed(state.tokens_used_game);
        setCap(state.tokens_cap_game);
        setLoaded(true);
      })
      .catch((problem: unknown) => {
        if (!controller.signal.aborted) setError(problem instanceof Error ? problem.message : "Chat could not be loaded.");
      });
    return () => controller.abort();
  }, [session, match.settings.token_cap]);

  function receive(reply: CoachChatReply, said?: string) {
    onSpendUsage(reply.usage);
    setUsed(reply.tokens_used_game);
    setCap(reply.tokens_cap_game);
    if (reply.status === "no_trigger") return;
    setMessages(current => [
      ...current,
      ...(said ? [{ role: "player" as const, text: said, kind: "chat", ply: plies }] : []),
      { role: "coach" as const, text: reply.reply_text, kind: reply.ai_generated ? "chat" : "notice", ply: plies },
    ]);
    if (!openRef.current) setUnread(count => count + 1);
  }

  // One request per position. The server decides whether anything is worth saying.
  useEffect(() => {
    const key = `${session}:${plies}`;
    if (!loaded || !visible || paused || !ready || !speak || asked.current === key) return;
    asked.current = key;
    requestCoachComment(session, headers.current)
      .then(reply => receive(reply))
      .catch((problem: unknown) => {
        // A newer match or a rate limit is not something the player needs to act on.
        if (problem instanceof ApiError && (problem.status === 404 || problem.status === 429)) return;
        setError(problem instanceof Error ? problem.message : "The coach could not comment.");
      });
  // `receive` only reads the current ply, which is already a dependency.
  // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [session, plies, loaded, visible, paused, ready, speak]);

  useEffect(() => {
    if (open && list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [open, messages]);

  async function send() {
    const text = draft.trim();
    if (!text || busy || !ready) return;
    setBusy(true);
    setError(null);
    try {
      receive(await sendCoachChat(session, text, byokHeaders), text);
      setDraft("");
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "The message could not be sent.");
    } finally {
      setBusy(false);
    }
  }

  const count = (n: number) => n.toLocaleString("en-US");
  if (!open) {
    return (
      <button type="button" onClick={() => { setOpen(true); setUnread(0); }}
        aria-label={unread ? `Chat, ${unread} unread` : "Chat"}
        className="fixed bottom-16 right-4 z-30 inline-flex min-h-12 items-center gap-2 rounded-full bg-emerald-800 px-5 text-sm font-bold text-white shadow-xl dark:bg-emerald-400 dark:text-slate-950">
        <MessageCircle aria-hidden="true" className="h-5 w-5" /> Chat
        {unread > 0 && (
          <span className="min-w-5 rounded-full bg-rose-700 px-1.5 text-center text-xs text-white">{unread}</span>
        )}
      </button>
    );
  }

  return (
    <div role="dialog" aria-label={`Chat with ${coach.name}`}
      onKeyDown={event => { if (event.key === "Escape") setOpen(false); }}
      className="fixed inset-y-0 right-0 z-40 flex w-full max-w-sm flex-col border-l border-line-strong bg-surface text-ink shadow-2xl">
      <div className="flex items-center justify-between gap-2 border-b border-line p-3">
        <h2 className="flex items-center gap-2 font-semibold">
          <img src={coach.avatar_url} alt="" className="h-8 w-8 rounded-lg" />
          {coach.name}
          <span className="rounded border border-current px-1 text-[10px] font-bold">AI</span>
        </h2>
        <button type="button" aria-label="Close chat" onClick={() => setOpen(false)}
          className="inline-flex size-9 items-center justify-center rounded-lg border border-line-strong">
          <X aria-hidden="true" className="h-4 w-4" />
        </button>
      </div>
      <p className="border-b border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-200">
        AI-powered chess persona — responses are generated by AI and may contain mistakes
      </p>
      <p className="border-b border-line px-3 py-1.5 text-xs tabular-nums text-ink-secondary">
        {count(used)} / {count(cap)} tokens
      </p>
      <div ref={list} role="log" aria-live="polite" className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3 text-sm">
        {messages.length === 0 && <p className="text-ink-secondary">No messages yet.</p>}
        {messages.map((message, index) => (
          <p key={index} className={message.role === "player"
            ? "ml-8 rounded-xl bg-blue-700 px-3 py-2 text-white"
            : `mr-8 rounded-xl border border-line px-3 py-2 ${message.kind === "notice" ? "italic text-ink-secondary" : "bg-elevated"}`}>
            <span className="sr-only">{message.role === "player" ? "You: " : `${coach.name}: `}</span>
            {message.text}
          </p>
        ))}
      </div>
      {error && <p role="alert" className="px-3 pb-2 text-xs text-rose-900 dark:text-rose-300">{error}</p>}
      {off ? (
        <p className="border-t border-line p-3 text-sm">Playing without personality. No AI tokens are used.</p>
      ) : !connected ? (
        <div className="space-y-2 border-t border-line p-3 text-sm">
          <p>Connect a Gemini API or OpenAI API key to chat.</p>
          <button type="button" onClick={openWallet}
            className="min-h-9 rounded-lg bg-blue-700 px-3 text-xs font-semibold text-white">Open Wallet</button>
        </div>
      ) : (
        <form className="flex gap-2 border-t border-line p-3" onSubmit={event => { event.preventDefault(); void send(); }}>
          <label className="sr-only" htmlFor="coachMessage">Message {coach.name}</label>
          <input id="coachMessage" name="coachMessage" value={draft} maxLength={600} autoComplete="off" autoFocus
            onChange={event => setDraft(event.target.value)} placeholder={`Message ${coach.name}`}
            className="min-h-10 min-w-0 flex-1 rounded-lg border border-line-strong bg-surface px-3 text-sm" />
          <button type="submit" aria-label="Send" disabled={busy || !draft.trim() || used >= cap}
            className="inline-flex size-10 items-center justify-center rounded-lg bg-emerald-800 text-white disabled:opacity-50 dark:bg-emerald-400 dark:text-slate-950">
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
          </button>
        </form>
      )}
    </div>
  );
}
