"""Independent replay of the registry-backed differences used in published contrasts.

Works on plain coordinates read from a fresh board, and shares no code with the detector
in `tactics`. A fact passes only when its exact squares follow from the rules, and a
contrast passes only when the other move creates no such difference anywhere.
"""

from __future__ import annotations

from collections.abc import Iterator

import chess

from chess_coach.contracts.communication import EvidenceFact

Square = tuple[int, int]
Pieces = dict[Square, tuple[str, bool]]
_WORTH = {"P": 1, "N": 3, "B": 3, "R": 5, "Q": 9, "K": 100}
_STRAIGHT = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIAGONAL = ((1, 1), (1, -1), (-1, 1), (-1, -1))
_LINES = {"R": _STRAIGHT, "B": _DIAGONAL, "Q": _STRAIGHT + _DIAGONAL}
_JUMPS = {
    "N": ((1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)),
    "K": _STRAIGHT + _DIAGONAL,
}
CONCEPT_OF = {
    name: name for name in (
        "promotion_threat", "skewer", "discovered_attack", "passed_pawn", "castling_rights", "doubled_pawns",
        "isolated_pawn", "bishop_pair", "rook_behind_passed_pawn", "king_opposition", "piece_development",
    )
} | {"allows_double_attack": "double_attack"}


def _read(board: chess.Board) -> Pieces:
    return {(sq % 8, sq // 8): (piece.symbol().upper(), piece.color) for sq, piece in board.piece_map().items()}


def _name(square: Square) -> str:
    return "abcdefgh"[square[0]] + str(square[1] + 1)


def _square(index: int) -> Square:
    return index % 8, index // 8


def _walk(pieces: Pieces, start: Square, step: Square) -> Iterator[Square]:
    """Squares along a line up to and including the first occupied one."""
    file, rank = start[0] + step[0], start[1] + step[1]
    while 0 <= file < 8 and 0 <= rank < 8:
        yield file, rank
        if (file, rank) in pieces:
            return
        file, rank = file + step[0], rank + step[1]


def _hits(pieces: Pieces, start: Square) -> set[Square]:
    kind, side = pieces[start]
    if kind in _LINES:
        return {square for step in _LINES[kind] for square in _walk(pieces, start, step)}
    steps = ((-1, 1 if side else -1), (1, 1 if side else -1)) if kind == "P" else _JUMPS[kind]
    return {(start[0] + x, start[1] + y) for x, y in steps if 0 <= start[0] + x < 8 and 0 <= start[1] + y < 8}


def _worthwhile(pieces: Pieces, actor: Square, target: Square) -> bool:
    kind, owner = pieces[target]
    if _WORTH[kind] > _WORTH[pieces[actor][0]]:
        return True
    return not any(target in _hits(pieces, square) for square, (_, side) in pieces.items() if side == owner)


def _fork_lines(after: chess.Board) -> set[tuple[str, ...]]:
    lines = set()
    if after.is_game_over():
        return lines
    for reply in list(after.legal_moves):
        if reply.promotion is not None:
            continue
        child = after.copy(stack=False)
        child.push(reply)
        if any(answer.to_square == reply.to_square for answer in child.legal_moves):
            continue
        pieces, actor = _read(child), _square(reply.to_square)
        targets = [t for t in _hits(pieces, actor)
                   if t in pieces and pieces[t][1] == child.turn and _worthwhile(pieces, actor, t)]
        if len(targets) > 1:
            targets.sort(key=lambda t: (-_WORTH[pieces[t][0]], t[1], t[0]))
            lines.add((_name(_square(reply.from_square)), _name(actor), *map(_name, targets)))
    return lines


def _skewer_lines(pieces: Pieces, side: bool) -> set[tuple[str, ...]]:
    lines = set()
    for actor, (kind, owner) in pieces.items():
        for step in _LINES.get(kind, ()) if owner == side else ():
            front = list(_walk(pieces, actor, step))[-1:]
            if not front or front[0] not in pieces:
                continue
            rear = list(_walk(pieces, front[0], step))[-1:]
            if not rear or rear[0] not in pieces:
                continue
            first, second = pieces[front[0]], pieces[rear[0]]
            if (first[1] != side and second[1] != side and first[0] in "RQK"
                    and _WORTH[second[0]] <= _WORTH[first[0]]
                    and _worthwhile(pieces, actor, front[0])
                    # The rear piece loses any protection the front piece gave it.
                    and _worthwhile({sq: p for sq, p in pieces.items() if sq != front[0]}, actor, rear[0])):
                lines.add((_name(actor), _name(front[0]), _name(rear[0])))
    return lines


def _pawns(pieces: Pieces, side: bool) -> set[Square]:
    return {square for square, piece in pieces.items() if piece == ("P", side)}


def _passers(pieces: Pieces, side: bool) -> set[Square]:
    forward = 1 if side else -1
    return {pawn for pawn in _pawns(pieces, side) if not any(
        abs(enemy[0] - pawn[0]) < 2 and (enemy[1] - pawn[1]) * forward > 0 for enemy in _pawns(pieces, not side))}


def _loners(pieces: Pieces, side: bool) -> set[Square]:
    pawns = _pawns(pieces, side)
    return {pawn for pawn in pawns if not any(abs(other[0] - pawn[0]) == 1 for other in pawns)}


def _sole_bishop_pair(pieces: Pieces, side: bool) -> bool:
    shades = {color: {(f + r) % 2 for (f, r), piece in pieces.items() if piece == ("B", color)}
              for color in (side, not side)}
    return len(shades[side]) == 2 and len(shades[not side]) < 2


def _supporting_rooks(pieces: Pieces, side: bool) -> set[tuple[Square, Square]]:
    return {(rook, pawn) for rook, piece in pieces.items() if piece == ("R", side)
            for color in (True, False) for pawn in _passers(pieces, color)
            if rook[0] == pawn[0] and (pawn[1] - rook[1]) * (1 if color else -1) > 0}


def replayed_differences(root: chess.Board, move: chess.Move, name: str) -> set[tuple[str, ...]]:
    """Square witnesses for one kind of difference, computed from the rules alone."""
    side = root.turn
    child = root.copy(stack=False)
    child.push(move)
    before, after = _read(root), _read(child)
    origin, target = _square(move.from_square), _square(move.to_square)

    def moved(square: Square) -> Square:
        return target if square == origin else square

    if name == "promotion_threat":
        return {(_name(target),)} if move.promotion is not None else set()
    if name == "allows_double_attack":
        return _fork_lines(child)
    if name == "skewer":
        return _skewer_lines(after, side) - _skewer_lines(before, side)
    if name == "discovered_attack":
        lines = set()
        for slider, piece in before.items():
            if slider == origin or piece[1] != side or after.get(slider) != piece:
                continue
            for step in _LINES.get(piece[0], ()):
                if origin not in _walk(before, slider, step):
                    continue
                end = list(_walk(after, slider, step))[-1]
                beyond = abs(end[0] - slider[0]) + abs(end[1] - slider[1]) > (
                    abs(origin[0] - slider[0]) + abs(origin[1] - slider[1]))
                if (beyond and end in after and after[end][1] != side and after[end][0] != "P"
                        and _worthwhile(after, slider, end)):
                    lines.add((_name(slider), _name(end)))
        return lines
    if name in ("passed_pawn", "isolated_pawn"):
        find = _passers if name == "passed_pawn" else _loners
        kept = find(before, side) | {moved(pawn) for pawn in find(before, side)}
        return {(_name(pawn),) for pawn in find(after, side) - kept}
    if name == "castling_rights":
        if root.is_castling(move):
            return set()
        home = 0 if side else 7
        lost = set(chess.SquareSet(root.castling_rights)) - set(chess.SquareSet(child.castling_rights))
        king = next(square for square, piece in before.items() if piece == ("K", side))
        return {(_name(king), _name(_square(rook))) for rook in lost if _square(rook)[1] == home}
    if name == "doubled_pawns":
        if before[origin][0] != "P" or move.promotion is not None or origin[0] == target[0]:
            return set()
        partners = sorted((p for p in _pawns(after, side) if p[0] == target[0] and p != target), key=lambda p: p[1])
        return {tuple(_name(p) for p in (target, *partners))} if partners else set()
    if name == "bishop_pair":
        if not _sole_bishop_pair(after, side) or _sole_bishop_pair(before, side):
            return set()
        return {tuple(_name(sq) for sq in sorted((s for s, piece in after.items() if piece == ("B", side)),
                                                 key=lambda s: (s[1], s[0])))}
    if name == "rook_behind_passed_pawn":
        kept = {(moved(rook), moved(pawn)) for rook, pawn in _supporting_rooks(before, side)}
        return {(_name(rook), _name(pawn)) for rook, pawn in _supporting_rooks(after, side) - kept}
    if name == "king_opposition":
        if any(kind not in "KP" for kind, _ in after.values()):
            return set()
        ours, theirs = (next(sq for sq, piece in after.items() if piece == ("K", color)) for color in (side, not side))
        gap = sorted((abs(ours[0] - theirs[0]), abs(ours[1] - theirs[1])))
        middle = ((ours[0] + theirs[0]) // 2, (ours[1] + theirs[1]) // 2)
        return {(_name(ours), _name(theirs))} if gap == [0, 2] and middle not in after else set()
    if name == "piece_development":
        home = 0 if side else 7
        starts = {"N": (1, 6), "B": (2, 5)}.get(before[origin][0], ())
        return {(_name(target),)} if origin[1] == home and origin[0] in starts and target[1] != home else set()
    return set()


def verify_concept_fact(root: chess.Board, move: chess.Move, fact: EvidenceFact) -> bool:
    """The fact names one exact witness on the board this move reaches, with the right pieces."""
    if fact.predicate not in CONCEPT_OF or tuple(fact.squares) not in replayed_differences(root, move, fact.predicate):
        return False
    board, shown = root.copy(stack=False), tuple(fact.squares)
    if fact.predicate != "castling_rights":
        board.push(move)
    if fact.predicate == "allows_double_attack":
        board.push(chess.Move(chess.parse_square(shown[0]), chess.parse_square(shown[1])))
        shown = shown[1:]
    pieces = _read(board)
    return tuple(fact.pieces) == tuple(pieces[_square(chess.parse_square(name))][0] for name in shown)


def verify_concept_contrast(root: chess.Board, first: chess.Move, second: chess.Move, fact: EvidenceFact) -> bool:
    return verify_concept_fact(root, first, fact) and not replayed_differences(root, second, fact.predicate)
