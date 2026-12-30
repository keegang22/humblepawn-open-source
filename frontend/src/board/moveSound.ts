/** Move sounds synthesized with Web Audio. No audio files are shipped or copied. */

export type MoveSound = "move" | "capture" | "check";

function placement(fen: string): string {
  return fen.split(" ")[0].split("/")
    .map((rank) => rank.replace(/\d/g, (empty) => ".".repeat(Number(empty)))).join("");
}

/**
 * The sound for going from one position to the next, or null when nothing should play.
 * One move or one take-back changes at most four squares (castling). Anything larger is a jump
 * to another part of a game or another game, which stays silent.
 */
export function soundFor(before: string, after: string, inCheck: boolean): MoveSound | null {
  const from = placement(before);
  const to = placement(after);
  let changed = 0;
  for (let i = 0; i < 64; i++) if (from[i] !== to[i]) changed++;
  if (changed < 2 || changed > 4) return null;
  if (inCheck) return "check";
  const pieces = (board: string) => board.replaceAll(".", "").length;
  return pieces(to) < pieces(from) ? "capture" : "move";
}

const TONES: Record<MoveSound, { from: number; to: number; seconds: number; gain: number }[]> = {
  move: [{ from: 420, to: 180, seconds: 0.07, gain: 0.16 }],
  capture: [{ from: 300, to: 90, seconds: 0.11, gain: 0.24 }],
  check: [
    { from: 660, to: 640, seconds: 0.08, gain: 0.14 },
    { from: 880, to: 860, seconds: 0.1, gain: 0.14 },
  ],
};

let context: AudioContext | null = null;

export function playMoveSound(sound: MoveSound): void {
  if (typeof AudioContext === "undefined") return;
  context ??= new AudioContext();
  // Browsers keep audio suspended until the player has interacted with the page.
  if (context.state === "suspended") void context.resume().catch(() => undefined);
  if (context.state === "closed") return;
  let start = context.currentTime;
  for (const tone of TONES[sound]) {
    const oscillator = context.createOscillator();
    const volume = context.createGain();
    oscillator.type = "triangle";
    oscillator.frequency.setValueAtTime(tone.from, start);
    oscillator.frequency.exponentialRampToValueAtTime(tone.to, start + tone.seconds);
    volume.gain.setValueAtTime(tone.gain, start);
    volume.gain.exponentialRampToValueAtTime(0.001, start + tone.seconds);
    oscillator.connect(volume).connect(context.destination);
    oscillator.start(start);
    oscillator.stop(start + tone.seconds);
    start += tone.seconds;
  }
}
