"""Save public games without an engine, and select saved games for analysis."""
from contextlib import closing
import logging

from backend.app.contracts.stats import RangeSpec
from backend.app.db import get_connection, get_game
from backend.app.dependencies import _scope_game_id_for_user
from backend.app.importers import classify_time_control, is_demo_game, parse_pgn, save_imported_game
from backend.app.persistence.adapter import _user_scope_clause
from backend.app.services.archives import parse_public

logger = logging.getLogger(__name__)


def _parse(source, username, row, stamp):
    """Return a game that belongs to this account, or None when it has no moves."""
    game = parse_public(source, username, row, stamp)
    if not game.moves:
        return None
    if game.user_color is None or is_demo_game(game):
        raise ValueError("Not a game of this account")
    if source == "lichess" and f'[GameId "{row["id"]}"]' not in game.pgn.splitlines():
        raise ValueError("Game ID does not match its PGN")
    return game


def save_games(path, user_id, source, username, batch):
    """Save (stamp, identity, row) entries and return the outcome of each identity."""
    owner = user_id or ""
    rows = {key: (stamp, row) for stamp, key, row in batch}
    if not rows:
        return {}
    marks = ",".join("?" * len(rows))
    scope, params = _user_scope_clause("g", user_id)
    with closing(get_connection(path)) as conn:
        mapped = {item["identity"]: item for item in conn.execute(f"""
            SELECT p.identity, p.game_id, g.game_id AS saved_id FROM public_game_ids p
            LEFT JOIN games g ON g.game_id = p.game_id AND g.source = ? AND {scope}
                AND g.is_ephemeral = 0 AND g.is_seed = 0
            WHERE p.owner = ? AND p.identity IN ({marks})""",
            (source, *params, owner, *rows)).fetchall()}

    outcomes, parsed = {}, {}
    for key, (stamp, row) in rows.items():
        if key in mapped and mapped[key]["saved_id"]:
            outcomes[key] = "skipped"
            continue
        try:
            game = _parse(source, username, row, stamp)
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("Public game rejected (%s)", type(exc).__name__)
            outcomes[key] = "failed"
            continue
        if game is None:
            outcomes[key] = "skipped"
        else:
            parsed[key] = game

    with closing(get_connection(path)) as conn, conn:
        for key, game in parsed.items():
            gid = mapped[key]["game_id"] if key in mapped else _scope_game_id_for_user(game.game_id, user_id)
            existing = get_game(conn, gid, user_id=user_id, enforce_scope=True)
            if existing is None:
                try:
                    save_imported_game(conn, game.model_copy(update={"game_id": gid}), user_id=user_id)
                except ValueError:
                    outcomes[key] = "failed"
                    continue
                outcomes[key] = "imported"
            elif existing["source"] != source:
                outcomes[key] = "failed"
                continue
            else:
                outcomes[key] = "skipped"
            conn.execute("""INSERT INTO public_game_ids(owner,identity,game_id) VALUES(?,?,?)
                         ON CONFLICT(owner,identity) DO NOTHING""", (owner, key, gid))
    return outcomes


def saved_ids(path, user_id, keys):
    """Map each public identity to the account's own game ID."""
    if not keys:
        return {}
    with closing(get_connection(path)) as conn:
        return {row["identity"]: row["game_id"] for row in conn.execute(
            f"""SELECT identity, game_id FROM public_game_ids
                WHERE owner = ? AND identity IN ({",".join("?" * len(keys))})""",
            (user_id or "", *keys)).fetchall()}


def select_saved(conn, user_id, platform_scope, time_controls, from_date=None, to_date=None):
    """Saved platform games matching the filters, newest first, with their analysis state."""
    scope, params = _user_scope_clause("g", user_id)
    sources = ("chesscom", "lichess") if platform_scope == "combined" else (platform_scope,)
    rows = conn.execute(f"""
        SELECT g.game_id, g.time_control, g.created_at,
               CASE WHEN a.game_id IS NULL THEN 0 ELSE 1 END AS analyzed
        FROM games g LEFT JOIN game_analysis a ON a.game_id = g.game_id
        WHERE {scope} AND g.is_ephemeral = 0 AND g.is_seed = 0
          AND g.source IN ({",".join("?" * len(sources))})
        ORDER BY g.created_at DESC, g.game_id DESC""", (*params, *sources)).fetchall()
    dates = RangeSpec(mode="all", from_date=from_date, to_date=to_date)
    controls = set(time_controls)

    def matches(row):
        speed = classify_time_control(row["time_control"])
        # Unknown time controls match only when every category is selected, as in Stats.
        return dates.includes(row["created_at"]) and (
            speed in controls or (speed is None and len(controls) == 4))

    return [row for row in rows if matches(row)]


def load_saved(conn, game_id, user_id):
    row = get_game(conn, game_id, user_id=user_id, enforce_scope=True)
    if row is None:
        return None
    game = parse_pgn(row["pgn"], source=row["source"], user_color=row["user_color"], game_id=game_id,
                     time_control=row["time_control"], opening_eco=row["opening_eco"],
                     opening_name=row["opening_name"])
    return game.model_copy(update={"created_at": row["created_at"]})
