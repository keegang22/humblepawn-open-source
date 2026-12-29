"""Ranking-blind board witnesses shared by analysis and evaluation."""

import chess


def allows_mate_in_one(board: chess.Board) -> bool:
    if board.is_game_over():
        return False
    for move in list(board.legal_moves):
        board.push(move)
        is_mate = board.is_checkmate()
        board.pop()
        if is_mate:
            return True
    return False


def _absolute_pins_on(board: chess.Board, defender: chess.Color) -> set[tuple[str, str]]:
    king_sq = board.king(defender)
    if king_sq is None:
        return set()
    king_name = chess.square_name(king_sq)
    return {
        (chess.square_name(sq), king_name)
        for sq, piece in board.piece_map().items()
        if piece.color == defender and piece.piece_type != chess.KING and board.is_pinned(defender, sq)
    }


def _double_attack_witnesses(board: chess.Board, attacker: chess.Color) -> list[tuple[str, tuple[str, ...], str]]:
    defender = not attacker
    out: list[tuple[str, tuple[str, ...], str]] = []
    for sq in sorted(board.piece_map()):
        piece = board.piece_at(sq)
        if piece is None or piece.color != attacker:
            continue
        targets = tuple(
            sorted(
                chess.square_name(t)
                for t in board.attacks(sq)
                if board.color_at(t) == defender
                and (board.piece_type_at(t) != chess.PAWN or not board.is_attacked_by(defender, t))
            )
        )
        if len(targets) >= 2:
            out.append((chess.square_name(sq), targets, piece.symbol().upper()))
    return out


def detect_new_immediate_contrast(
    root: chess.Board, left: chess.Board, right: chess.Board
) -> tuple[str, tuple[str, ...], tuple[str, ...]] | None:
    """Detect the highest-priority independently verifiable immediate contrast newly created by A vs B."""
    if left.is_checkmate() and not right.is_checkmate():
        return ("mate_in_one_threat", (), ())
    if not left.is_game_over() and not allows_mate_in_one(left) and allows_mate_in_one(right):
        return ("prevents_mate_in_one", (), ())
    if left.is_check() and not right.is_check():
        return ("checking_move", (), ())
    mover = root.turn
    defender = not mover
    new_pins = sorted(_absolute_pins_on(left, defender) - _absolute_pins_on(root, defender) - _absolute_pins_on(right, defender))
    if new_pins:
        pinned_name, king_name = new_pins[0]
        pinned_piece = left.piece_at(chess.parse_square(pinned_name))
        pieces = (pinned_piece.symbol().upper(),) if pinned_piece is not None else ()
        return ("absolute_pin", (pinned_name, king_name), pieces)
    root_da = {(sq, sym): set(targets) for sq, targets, sym in _double_attack_witnesses(root, mover)}
    right_da = {(sq, sym): set(targets) for sq, targets, sym in _double_attack_witnesses(right, mover)}
    for actor_name, targets, sym in _double_attack_witnesses(left, mover):
        tset = set(targets)
        if not (tset <= root_da.get((actor_name, sym), set())) and not (tset <= right_da.get((actor_name, sym), set())):
            return ("double_attack", (actor_name, *targets), (sym,))
    return None


Witness = tuple[tuple[str, ...], tuple[str, ...]]
_VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}
# Ordered by how directly the difference bears on the next moves.
CONCEPT_CONTRASTS = (
    "promotion_threat", "allows_double_attack", "skewer", "discovered_attack", "passed_pawn", "castling_rights",
    "doubled_pawns", "isolated_pawn", "bishop_pair", "rook_behind_passed_pawn", "king_opposition",
    "piece_development",
)
# Differences that count against the move creating them. The rest count for it.
CONCEPT_COSTS = frozenset({"allows_double_attack", "castling_rights", "doubled_pawns", "isolated_pawn"})


def _names(squares) -> tuple[str, ...]:
    return tuple(chess.square_name(square) for square in squares)


def _symbols(board: chess.Board, squares) -> tuple[str, ...]:
    return tuple(board.piece_at(square).symbol().upper() for square in squares)


def _worth_attacking(board: chess.Board, actor: chess.Square, target: chess.Square) -> bool:
    """The king, a piece worth more than its attacker, or anything without a defender."""
    owner = board.color_at(target)
    return (_VALUES[board.piece_type_at(target)] > _VALUES[board.piece_type_at(actor)]
            or not board.is_attacked_by(owner, target))


def _fork_replies(after: chess.Board) -> list[Witness]:
    """Replies that attack two worthwhile targets with a piece that cannot be captured at once."""
    found = []
    if after.is_game_over():
        return found
    for reply in sorted(after.legal_moves, key=chess.Move.uci):
        if reply.promotion:
            continue
        after.push(reply)
        actor = reply.to_square
        targets = [t for t in after.attacks(actor)
                   if after.color_at(t) == after.turn and _worth_attacking(after, actor, t)]
        if len(targets) >= 2 and not any(move.to_square == actor for move in after.legal_moves):
            targets.sort(key=lambda t: (-_VALUES[after.piece_type_at(t)], t))
            weight = sum(_VALUES[after.piece_type_at(t)] for t in targets)
            found.append((-weight, reply.uci(), _names((reply.from_square, actor, *targets)),
                          _symbols(after, (actor, *targets))))
        after.pop()
    return [(squares, pieces) for _, _, squares, pieces in sorted(found)]


def _skewers(board: chess.Board, side: chess.Color) -> set[tuple[int, int, int]]:
    found = set()
    for kind in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        for actor in board.pieces(kind, side):
            for front in board.attacks(actor):
                if (board.color_at(front) != (not side)
                        or board.piece_type_at(front) not in (chess.ROOK, chess.QUEEN, chess.KING)
                        or not _worth_attacking(board, actor, front)):
                    continue
                beyond = board.occupied & chess.ray(actor, front) & ~chess.between(actor, front)
                rear = [sq for sq in chess.SquareSet(beyond) if chess.between(actor, sq) & chess.BB_SQUARES[front]]
                if not rear:
                    continue
                target = min(rear, key=lambda sq: chess.square_distance(front, sq))
                # The front piece has to move, so it cannot count as the rear piece's defender.
                cleared = board.copy(stack=False)
                cleared.remove_piece_at(front)
                if (board.color_at(target) != side
                        and _VALUES[board.piece_type_at(target)] <= _VALUES[board.piece_type_at(front)]
                        and _worth_attacking(cleared, actor, target)):
                    found.add((actor, front, target))
    return found


def _passed_pawns(board: chess.Board, side: chess.Color) -> set[int]:
    enemies = board.pieces(chess.PAWN, not side)
    return {
        pawn for pawn in board.pieces(chess.PAWN, side)
        if not any(abs(chess.square_file(pawn) - chess.square_file(enemy)) <= 1
                   and (chess.square_rank(enemy) > chess.square_rank(pawn)) == side
                   and chess.square_rank(enemy) != chess.square_rank(pawn) for enemy in enemies)
    }


def _isolated_pawns(board: chess.Board, side: chess.Color) -> set[int]:
    pawns = board.pieces(chess.PAWN, side)
    files = {chess.square_file(pawn) for pawn in pawns}
    return {pawn for pawn in pawns if not files & {chess.square_file(pawn) - 1, chess.square_file(pawn) + 1}}


def _has_exclusive_bishop_pair(board: chess.Board, side: chess.Color) -> bool:
    def pair(color):
        bishops = int(board.pieces(chess.BISHOP, color))
        return bool(bishops & chess.BB_LIGHT_SQUARES and bishops & chess.BB_DARK_SQUARES)
    return pair(side) and not pair(not side)


def _rooks_behind(board: chess.Board, side: chess.Color) -> set[tuple[int, int]]:
    return {
        (rook, pawn) for color in chess.COLORS for pawn in _passed_pawns(board, color)
        for rook in board.pieces(chess.ROOK, side)
        if chess.square_file(rook) == chess.square_file(pawn)
        and chess.square_rank(rook) != chess.square_rank(pawn)
        and (chess.square_rank(rook) < chess.square_rank(pawn)) == color
    }


def concept_witnesses(root: chess.Board, move: chess.Move) -> dict[str, list[Witness]]:
    """Every registry-backed change that one legal move creates, with the squares that show it."""
    side = root.turn
    after = root.copy(stack=False)
    after.push(move)
    found: dict[str, list[Witness]] = {name: [] for name in CONCEPT_CONTRASTS}

    def add(name, squares):
        found[name].append((_names(squares), _symbols(after, squares)))

    if move.promotion:
        add("promotion_threat", (move.to_square,))
    found["allows_double_attack"] = _fork_replies(after)
    for squares in sorted(_skewers(after, side) - _skewers(root, side)):
        add("skewer", squares)
    for slider in sorted(root.pieces(chess.BISHOP, side) | root.pieces(chess.ROOK, side)
                         | root.pieces(chess.QUEEN, side)):
        if slider == move.from_square or after.piece_at(slider) != root.piece_at(slider):
            continue
        for target in after.attacks(slider) - root.attacks(slider):
            if (after.color_at(target) == (not side) and after.piece_type_at(target) != chess.PAWN
                    and chess.between(slider, target) & chess.BB_SQUARES[move.from_square]
                    and _worth_attacking(after, slider, target)):
                add("discovered_attack", (slider, target))

    def carried(before: set[int]) -> set[int]:
        """Follow a pawn that already had the property to its new square."""
        return before | {move.to_square} if move.from_square in before else before

    for pawn in sorted(_passed_pawns(after, side) - carried(_passed_pawns(root, side))):
        add("passed_pawn", (pawn,))
    if not root.is_castling(move):
        for has_right in (chess.Board.has_kingside_castling_rights, chess.Board.has_queenside_castling_rights):
            if has_right(root, side) and not has_right(after, side):
                home = chess.BB_RANK_1 if side else chess.BB_RANK_8
                rooks = chess.SquareSet(root.castling_rights & home)
                kingside = has_right is chess.Board.has_kingside_castling_rights
                found["castling_rights"].append((_names((root.king(side), max(rooks) if kingside else min(rooks))),
                                                 ("K", "R")))
    if root.piece_type_at(move.from_square) == chess.PAWN and not move.promotion:
        file_mask = chess.BB_FILES[chess.square_file(move.to_square)]
        others = chess.SquareSet(root.pieces_mask(chess.PAWN, side) & file_mask & ~chess.BB_SQUARES[move.from_square])
        if others and chess.square_file(move.from_square) != chess.square_file(move.to_square):
            add("doubled_pawns", (move.to_square, *others))
    for pawn in sorted(_isolated_pawns(after, side) - carried(_isolated_pawns(root, side))):
        add("isolated_pawn", (pawn,))
    if _has_exclusive_bishop_pair(after, side) and not _has_exclusive_bishop_pair(root, side):
        add("bishop_pair", tuple(after.pieces(chess.BISHOP, side)))
    aligned = {(move.to_square if rook == move.from_square else rook,
                move.to_square if pawn == move.from_square else pawn) for rook, pawn in _rooks_behind(root, side)}
    for squares in sorted(_rooks_behind(after, side) - aligned):
        add("rook_behind_passed_pawn", squares)
    if not after.occupied & ~(after.kings | after.pawns):
        ours, theirs = after.king(side), after.king(not side)
        if (chess.square_distance(ours, theirs) == 2
                and (chess.square_file(ours) == chess.square_file(theirs)
                     or chess.square_rank(ours) == chess.square_rank(theirs))
                and not after.occupied & chess.between(ours, theirs)):
            add("king_opposition", (ours, theirs))
    minor = root.piece_type_at(move.from_square)
    starts = {chess.KNIGHT: (chess.B1, chess.G1), chess.BISHOP: (chess.C1, chess.F1)}.get(minor, ())
    if not side:
        starts = tuple(chess.square_mirror(square) for square in starts)
    if move.from_square in starts and chess.square_rank(move.to_square) != chess.square_rank(move.from_square):
        add("piece_development", (move.to_square,))
    return found


def detect_concept_contrasts(
    root: chess.Board, first: chess.Move, second: chess.Move,
) -> list[tuple[int, str, tuple[str, ...], tuple[str, ...]]]:
    """Changes the first move creates and the second creates nowhere on the board."""
    ours, other = concept_witnesses(root, first), concept_witnesses(root, second)
    return [(rank, name, *ours[name][0]) for rank, name in enumerate(CONCEPT_CONTRASTS)
            if ours[name] and not other[name]]
