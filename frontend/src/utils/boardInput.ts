import { Chess, type Square as Key } from "chess.js";

export interface DrawShape {
  orig: Key;
  dest: Key;
  brush: "green" | "blue" | "red" | "yellow";
}

export type Promotion = "q" | "r" | "b" | "n";
export type SubmitMove = (from: Key, to: Key, promotion?: Promotion) => void;

export function requiresPromotion(fen: string, from: Key, to: Key) {
  return (to[1] === "8" || to[1] === "1") && new Chess(fen).get(from)?.type === "p";
}

/** Accept SAN and complete coordinate moves. Never guess an omitted promotion. */
export function parseBoardInput(fen: string, text: string) {
  const game = new Chess(fen);
  const notation = text.trim();
  const coords = /^([a-h][1-8])([a-h][1-8])([qrbn])?$/i.exec(notation);
  const move = coords
    ? game.move({ from: coords[1].toLowerCase(), to: coords[2].toLowerCase(), promotion: coords[3]?.toLowerCase() })
    : game.move(notation, { strict: true });
  return { from: move.from as Key, to: move.to as Key, promotion: move.promotion as Promotion | undefined };
}
