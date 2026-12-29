"""Checkpointed jobs that import public archives or analyze saved games."""
from contextlib import closing
from copy import deepcopy
import logging

import httpx

from backend.app.db import get_connection, get_game, get_game_analysis
from backend.app.dependencies import _scope_game_id_for_user
from backend.app.importers import is_demo_game, save_imported_game
from backend.app.persistence import import_jobs as jobs
from backend.app.services.analysis import run_analysis
from backend.app.services.archives import Archive, identity, parse_public
from backend.app.services.saved_games import load_saved, save_games, select_saved

logger = logging.getLogger(__name__)
SAVE_BATCH = 50


def process(context, archive, row, stamp):
    owner = context.user_id or ""
    key = identity(archive.source, row)
    with closing(get_connection(context.db_path)) as conn:
        mapped = conn.execute("SELECT game_id FROM public_game_ids WHERE owner=? AND identity=?",
                              (owner, key)).fetchone()
        if mapped:
            saved = get_game(conn, mapped["game_id"], user_id=context.user_id, enforce_scope=True)
            if saved and saved["source"] == archive.source and get_game_analysis(conn, mapped["game_id"]):
                return "skipped"
    raw = parse_public(archive.source, archive.user, row, stamp)
    if not raw.moves or is_demo_game(raw) or raw.game_id.startswith(("u_", "guest_", "temp_", "match_")):
        raise ValueError("Invalid public game")
    gid = _scope_game_id_for_user(raw.game_id, context.user_id)
    with closing(get_connection(context.db_path)) as conn, conn:
        conn.execute("""INSERT INTO public_game_ids(owner,identity,game_id) VALUES(?,?,?)
                     ON CONFLICT(owner,identity) DO NOTHING""", (owner, key, gid))
        gid = conn.execute("SELECT game_id FROM public_game_ids WHERE owner=? AND identity=?",
                           (owner, key)).fetchone()["game_id"]
        game = raw.model_copy(update={"game_id": gid})
        existing = get_game(conn, gid, user_id=context.user_id, enforce_scope=True)
        if existing is None:
            save_imported_game(conn, game, user_id=context.user_id)
        elif existing["source"] != game.source:
            raise ValueError("Conflicting source")
        elif get_game_analysis(conn, gid) is not None:
            return "skipped"
        elif existing["pgn"] != game.pgn or existing["user_color"] != game.user_color:
            # Analyze the saved record, preserving its original clocks and perspective.
            game = parse_public(archive.source, archive.user, {**row, "pgn": existing["pgn"]}, stamp)
            game = game.model_copy(update={"game_id": gid, "user_color": existing["user_color"]})
    run_analysis(context, game)
    return "analyzed"


def run_archive_job(context, owner, selection, lease, stop, emit):
    job_id, worker, state = lease
    path = context.db_path
    streams = {}
    heads = {}
    interrupted = False
    finished = False

    def advance(source):
        nonlocal interrupted
        try:
            heads[source] = next(streams[source])
        except StopIteration:
            state[source]["done"] = True
            heads.pop(source, None)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            interrupted = True
            heads.pop(source, None)
            logger.warning("Archive interrupted (%s)", type(exc).__name__)
            archives[source].status("Fetch interrupted. Resume to retry.", failed=True)

    state["chesscom"].setdefault("snapshot", state.get("snapshot"))
    archives = {s: Archive(s, selection, state[s], stop, emit)
                for s in ("chesscom", "lichess")
                if getattr(selection, s + "_username") and not state[s].get("done")}
    try:
        emit("counts", jobs.counts(state))
        if state["fetched"] == selection.count:
            jobs.discard(path, owner, job_id)
            finished = True
            emit("finished", jobs.counts(state))
            return
        for source, archive in archives.items():
            streams[source] = archive.games()
            advance(source)
        while heads and not stop.is_set():
            source = max(heads, key=lambda s: heads[s][:2])
            stamp, key, row = heads[source]
            with closing(get_connection(path)) as conn:
                pending = jobs.pending(conn, job_id, worker, key)
            if pending:
                try:
                    outcome = process(context, archives[source], row, stamp)
                except Exception as exc:
                    logger.warning("Public game failed (%s)", type(exc).__name__)
                    outcome = "failed"
                state["fetched"] += 1
                state[outcome] += 1
                jobs.save(path, job_id, worker, state, key, outcome)
                emit("counts", jobs.counts(state))
                if state["fetched"] == selection.count:
                    break
            if not stop.is_set():
                advance(source)
        if not stop.is_set() and (not interrupted or state["fetched"] == selection.count):
            jobs.discard(path, owner, job_id)
            finished = True
            emit("finished", jobs.counts(state))
            return
    except InterruptedError:
        logger.debug("Import paused")
    finally:
        for stream in streams.values():
            stream.close()
        if not finished:
            try:
                jobs.save(path, job_id, worker, state, release=True)
            except InterruptedError:
                logger.debug("Import already closed")


def _release(path, job_id, worker, state):
    try:
        jobs.save(path, job_id, worker, state, release=True)
    except InterruptedError:
        logger.debug("Job already closed")


def run_import_job(context, owner, selection, lease, stop, emit):
    """Save each archive in turn. No engine runs, so one page of games takes seconds."""
    job_id, worker, state = lease
    path = context.db_path
    # The cursor moves ahead of the games it covers. Only a saved copy is safe to resume from.
    safe = deepcopy(state)
    interrupted = finished = False

    def flush(archive, batch):
        nonlocal safe
        with closing(get_connection(path)) as conn:
            jobs.check_running(conn, job_id, worker)
        fresh = [item for item in batch if item[1] not in done]
        outcomes = save_games(path, context.user_id, archive.source, archive.user, fresh)
        for outcome in outcomes.values():
            state["fetched"] += 1
            state[outcome] += 1
        jobs.save(path, job_id, worker, state, outcomes=outcomes)
        done.update(outcomes)
        safe = deepcopy(state)
        emit("counts", jobs.counts(state))

    try:
        with closing(get_connection(path)) as conn:
            done = jobs.finished_keys(conn, job_id)
        emit("counts", jobs.counts(state))
        for source in ("chesscom", "lichess"):
            if not getattr(selection, source + "_username") or state[source].get("done"):
                continue
            state[source].setdefault("snapshot", state["snapshot"])
            archive = Archive(source, selection, state[source], stop, emit)
            batch = []
            games = archive.games()
            try:
                for item in games:
                    batch.append(item)
                    if len(batch) == SAVE_BATCH:
                        flush(archive, batch)
                        batch = []
                state[source]["done"] = True
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                interrupted = True
                logger.warning("Archive interrupted (%s)", type(exc).__name__)
                archive.status(_problem(exc), failed=True)
            finally:
                games.close()
            flush(archive, batch)
            if state[source].get("done"):
                archive.status("Import complete")
        if not interrupted:
            jobs.discard(path, owner, job_id)
            finished = True
            emit("finished", jobs.counts(state))
    except InterruptedError:
        logger.debug("Import paused")
    finally:
        if not finished:
            _release(path, job_id, worker, safe)


def _problem(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 404:
            return "Account not found."
        return f"The platform returned HTTP {code}. Resume to retry."
    return "Fetch interrupted. Resume to retry."


def run_saved_job(context, owner, selection, lease, stop, emit):
    """Analyze saved games, newest first. This never contacts a chess platform."""
    job_id, worker, state = lease
    path = context.db_path
    finished = False
    try:
        with closing(get_connection(path)) as conn:
            done = jobs.finished_keys(conn, job_id)
            rows = select_saved(conn, context.user_id, selection.platform_scope, selection.time_controls,
                                selection.from_date, selection.to_date)
        waiting = [row["game_id"] for row in rows if not row["analyzed"] and row["game_id"] not in done]
        if selection.count is not None:
            waiting = waiting[:max(0, selection.count - state["fetched"])]
        state["total"] = state["fetched"] + len(waiting)
        emit("counts", jobs.counts(state))
        for game_id in waiting:
            if stop.is_set():
                return
            with closing(get_connection(path)) as conn:
                jobs.check_running(conn, job_id, worker)
                analyzed = get_game_analysis(conn, game_id) is not None
            outcome = "skipped"
            if not analyzed:
                try:
                    with closing(get_connection(path)) as conn:
                        game = load_saved(conn, game_id, context.user_id)
                    if game is not None:
                        run_analysis(context, game)
                        outcome = "analyzed"
                except Exception as exc:
                    logger.warning("Saved game failed (%s)", type(exc).__name__)
                    outcome = "failed"
            state["fetched"] += 1
            state[outcome] += 1
            jobs.save(path, job_id, worker, state, game_id, outcome)
            emit("counts", jobs.counts(state))
        jobs.discard(path, owner, job_id)
        finished = True
        emit("finished", jobs.counts(state))
    except InterruptedError:
        logger.debug("Analysis paused")
    finally:
        if not finished:
            _release(path, job_id, worker, state)


def run_job(context, owner, selection, lease, stop, emit):
    run = {"import": run_import_job, "analyze": run_saved_job, "both": run_archive_job}[selection.task]
    run(context, owner, selection, lease, stop, emit)
