"""The agents' own clock. Every few seconds the watch looks for work nobody pressed a button for:
held offers whose lab test is already back, overdue lab tests, committee deadlines closing in,
demo patients' new lab readings (agents/health.py),
and families waiting to be re-matched. Each agent acts in its own role; every action is an event
and a Decision in the graph, so the audit trail shows it.

KINDRED_WATCH=0 turns it off; KINDRED_WATCH_SECONDS sets the interval (default 30). Another process (the test suite)
can pause every watch sharing these graphs by setting the PAUSE_KEY key (swapnet/kv.py); it expires on its own.

On AWS Lambda there is no thread between requests: an EventBridge Scheduler rule invokes the function every minute
with {"kindred_task": "sweep"} (swapnet/aws_lambda.py), and the watch's state, autoplay switches and busy flags live in
the kv store so every Lambda instance sees the same. A sweep is skipped while nobody has used the site for
KINDRED_IDLE_MINUTES (default 20), so an unused demo costs nothing.

The labs answer on their own too: tests out for KINDRED_LAB_SECONDS (default 60) get their results. Autoplay
(off unless someone turns it on, for KINDRED_AUTOPLAY_MINUTES) moves one demo patient a week on every sweep, so every
agent gets work while a visitor just watches.
"""
import os
import threading
import time
from functools import lru_cache

from swapnet import kv, runtime
from swapnet.agents import core, health
from swapnet.graph import db

INTERVAL = float(os.getenv("KINDRED_WATCH_SECONDS", "30"))
ENABLED = os.getenv("KINDRED_WATCH", "1") != "0"
# Most committee chases per sweep, so a large pool doesn't flood the feed.
MAX_CHASES = 1
LAB_SECONDS = float(os.getenv("KINDRED_LAB_SECONDS", "60"))
AUTOPLAY_MINUTES = float(os.getenv("KINDRED_AUTOPLAY_MINUTES", "15"))

PAUSE_KEY = "kindred:watch:paused"
STATE_KEY = "kindred:watch:state"
AUTOPLAY_KEY = "kindred:watch:autoplay"
BUSY_PREFIX = "kindred:watch:busy:"
SEEN_KEY = "kindred:site:seen"
IDLE_MINUTES = float(os.getenv("KINDRED_IDLE_MINUTES", "20"))

# worlds: each world's last actions. checked: each world's count of what the last sweep looked at. autoplay: world -> when it turns itself off (ms). busy: world -> when a
# "run a week" round started (ms), while it runs.
state = {"enabled": ENABLED, "interval_s": INTERVAL, "sweeps": 0, "last_at": None, "last_actions": [], "running": False,
         "worlds": {}, "checked": {}, "autoplay": {}, "busy": {}}
_turn: dict[str, int] = {}
_stop = threading.Event()


def _ms() -> int:
    return int(time.time() * 1000)


@lru_cache
def _story_pairs() -> tuple[str, ...]:
    """Families whose swaps a person (the demo story) or the coordinator agent (the demo patients) tests on cue."""
    from swapnet import personas, scenario
    return (*scenario.scripted(), *scenario.scripted_liver(), *(personas.get(p)["pair_id"] for p in personas.ids()))


def _lab_returns() -> list[str]:
    """The (simulated) labs send results back without anyone pressing Run lab tests: the swap whose tests have been
    out longest, once they are LAB_SECONDS old, one swap per sweep. A positive result breaks the link and the matching
    agent repairs around it, exactly as when a person runs the tests."""
    rows = db.raw("""MATCH (x:Crossmatch {result: 'pending'})-[:IN]->(l:Loop {status: 'testing'})
                     WHERE x.requested_at < $cut
                     RETURN l.loop_id AS l, min(x.requested_at) AS at ORDER BY at""",
                  {"cut": _ms() - int(LAB_SECONDS * 1000)})
    if not rows:
        return []
    story = {r["l"] for r in db.raw("MATCH (p:Pair)-[:IN_LOOP]->(l:Loop) WHERE p.pair_id IN $keep RETURN DISTINCT l.loop_id AS l",
                                    {"keep": list(_story_pairs())})}
    loop_id = next((r["l"] for r in rows if r["l"] not in story), None)
    if not loop_id:
        return []
    res = core.CrossmatchCoordinator().run_lab(loop_id)
    failed = [r for r in res if r["result"] == "positive"]
    return [f"Lab results back for {loop_id}: " + (f"{failed[0]['a']} → {failed[0]['b']} failed" if failed else f"{len(res)} passed")]


def _stale_holds() -> list[str]:
    """Holds whose incoming test is already negative (e.g. recorded while the hold was being written)."""
    rows = db.raw("""MATCH (o:Offer {response: 'hold'})-[:FOR]->(l:Loop), (o)-[:TO]->(p:Pair)
                     MATCH (x:Crossmatch {result: 'negative'})-[:IN]->(l), (x)-[:PATIENT_OF]->(p)
                     RETURN DISTINCT l.loop_id AS l, p.pair_id AS p""")
    out = []
    for r in rows:
        if core.intake_for(r["p"]).resolve_hold(r["l"], r["p"]):
            out.append(f"Hold released for {r['p']} in {r['l']}")
    return out


def _committee() -> list[str]:
    loops = db.raw("""MATCH (l:Loop) WHERE l.status IN ['offered', 'testing', 'committee', 'locked']
                      RETURN l.loop_id AS id ORDER BY l.created_at""")
    clerk, out = core.CommitteeClerk(), []
    ranked = []
    for r in loops:
        rd = clerk.readiness(r["id"])
        if rd["blocking"]:
            b = next(x for x in rd["pairs"] if x["pair_id"] == rd["blocking"])
            ranked.append((b["days_left"], r["id"]))
    for _, loop_id in sorted(ranked):
        if len(out) >= MAX_CHASES:
            break
        step = clerk.chase(loop_id, auto=True)
        if step:
            out.append(f"{step['step']}: {step['pair_id']} ({loop_id})")
    return out


def _rematch() -> list[str]:
    ids = [r["p"] for r in db.raw("MATCH (p:Pair {status: 'waiting', needs_rematch: true}) RETURN p.pair_id AS p")]
    if not ids:
        return []
    loops = core.MatchingAgent().rematch(ids)
    return [f"Re-matched into {l['loop_id']}" for l in loops] or [f"Checked {len(ids)} waiting famil{'y' if len(ids) == 1 else 'ies'}"]


def _checked() -> dict:
    """What a sweep looked at, so a quiet sweep still shows its work: the counts each duty above reads."""
    def n(cypher: str) -> int:
        rows = db.raw(cypher)
        return rows[0]["n"] if rows else 0
    return {"holds": n("MATCH (o:Offer {response: 'hold'}) RETURN count(o) AS n"),
            "tests": n("MATCH (x:Crossmatch {result: 'pending'}) RETURN count(x) AS n"),
            "swaps": n("MATCH (l:Loop) WHERE l.status IN ['offered', 'testing', 'committee', 'locked'] RETURN count(l) AS n"),
            "tasks": n("MATCH (t:Task {status: 'open'}) RETURN count(t) AS n"),
            "waiting": n("MATCH (p:Pair {status: 'waiting', needs_rematch: true}) RETURN count(p) AS n")}


def sweep() -> dict:
    """One pass over every duty. Skips if a reset or another action holds the graph, or the watch is paused."""
    if paused():
        return {"skipped": True, "paused": True, **state}
    if not core.LOCK.acquire(blocking=False):
        return {"skipped": True, **state}
    try:
        state["running"] = True
        from swapnet import worlds
        # The shared demo and every live private copy: each world's agents keep working on their own.
        for w in ["", *worlds.active()]:
            with db.in_world(w):
                actions = []
                for fn in (_stale_holds, _lab_returns, core.CrossmatchCoordinator().check_overdue, _committee, health.sweep, _rematch):
                    try:
                        actions += fn()
                    except Exception as e:  # one failing duty must not stop the others
                        db.event("Watch", f"{fn.__name__} failed: {type(e).__name__}", "warn")
                state["worlds"][w] = actions
                try:
                    state["checked"][w] = _checked()
                except Exception:
                    state["checked"].pop(w, None)
        if state["sweeps"] % 20 == 0:
            worlds.cleanup()
        state.update(sweeps=state["sweeps"] + 1, last_at=int(time.time() * 1000), last_actions=state["worlds"].get("", []))
        _save_state()
        return {"skipped": False, **state}
    finally:
        state["running"] = False
        core.LOCK.release()


def _save_state() -> None:
    """On Lambda the next request may land on another instance: keep what the watch did in the kv store."""
    if not runtime.on_lambda():
        return
    try:
        kv.set_json(STATE_KEY, {k: v for k, v in state.items() if k not in ("autoplay", "busy", "running")}, ttl=7 * 86400)
    except Exception:
        pass


def public_state() -> dict:
    """The watch's state as the Agents page shows it, from whichever instance last swept."""
    if runtime.on_lambda():
        saved = kv.get_json(STATE_KEY) or {}
        out = {**state, **saved}
        out["autoplay"] = _autoplay_map()
        out["busy"] = {k[len(BUSY_PREFIX):]: int(v) for k in kv.keys(BUSY_PREFIX) if (v := kv.get(k))}
        out["interval_s"] = 60.0
        return out
    return state


_seen_at = 0.0


def seen() -> None:
    """Someone used the site: keep the scheduled sweeps going (written at most once a minute per instance)."""
    global _seen_at
    now = time.time()
    if runtime.on_lambda() and now - _seen_at > 60:
        _seen_at = now
        try:
            kv.set(SEEN_KEY, str(int(now)), ttl=86400)
        except Exception:
            pass


def idle() -> bool:
    v = kv.get(SEEN_KEY)
    return not v or time.time() - float(v) > IDLE_MINUTES * 60


def scheduled() -> dict:
    """One scheduled tick on Lambda: sweep and autoplay, unless the site has been idle."""
    if idle() and not _autoplay_map():
        return {"skipped": True, "idle": True}
    out = sweep()
    if not paused():
        _autoplay_tick()
    return {"skipped": out.get("skipped", False)}


def paused() -> bool:
    try:
        return kv.exists(PAUSE_KEY)
    except Exception:
        return False


def pause(seconds: int = 900) -> None:
    kv.set(PAUSE_KEY, "1", ttl=seconds)


def resume() -> None:
    kv.delete(PAUSE_KEY)


def _advance(pid: str) -> str | None:
    """One simulated week for a demo patient, the same as pressing Next week; a finished journey starts again. None if
    someone else is moving that journey right now, or the patients aren't loaded."""
    from swapnet import personas
    lock = personas.journey_lock(pid)
    if not lock.acquire(blocking=False):
        return None
    try:
        with core.LOCK:
            try:
                return f"{pid}: week {health.advance(pid)['week']}"
            except health.EndOfJourney:
                personas.reset(pid)
                return f"{pid}: journey replayed from the start"
    except Exception:
        return None  # not seeded yet, or mid-reset
    finally:
        lock.release()


def run_week(w: str) -> bool:
    """Run the agents through one simulated week in world `w`, in the background: every demo patient moves on a week,
    then the watch sweeps. False if a round is already running there."""
    if _busy(w):
        return False
    _set_busy(w, True)
    runtime.in_background("run_week", {"world": w}, lambda: run_week_now(w))
    return True


def run_week_now(w: str) -> None:
    """The work of run_week, in this process (a thread locally, an async invocation on Lambda)."""
    from swapnet import personas
    try:
        with db.in_world(w):
            for pid in personas.journeys():
                _advance(pid)
        sweep()
    finally:
        _set_busy(w, False)


def _busy(w: str) -> bool:
    if runtime.on_lambda():
        return kv.exists(BUSY_PREFIX + (w or "shared"))
    return bool(state["busy"].get(w))


def _set_busy(w: str, on: bool) -> None:
    if on:
        state["busy"][w] = _ms()
        if runtime.on_lambda():
            kv.set(BUSY_PREFIX + (w or "shared"), str(_ms()), ttl=600)
    else:
        state["busy"].pop(w, None)
        if runtime.on_lambda():
            kv.delete(BUSY_PREFIX + (w or "shared"))


def autoplay(w: str, on: bool, minutes: float | None = None) -> dict:
    """Turn autoplay on or off for world `w`. It turns itself off after `minutes` (default AUTOPLAY_MINUTES)."""
    current = _autoplay_map()
    if on:
        current[w] = _ms() + int(60_000 * min(60.0, max(1.0, minutes or AUTOPLAY_MINUTES)))
    else:
        current.pop(w, None)
    _save_autoplay(current)
    return {"autoplay_until": current.get(w)}


def _autoplay_map() -> dict:
    if runtime.on_lambda():
        try:
            return {k: v for k, v in (kv.get_json(AUTOPLAY_KEY) or {}).items() if v > _ms()}
        except Exception:
            return {}
    return state["autoplay"]


def _save_autoplay(m: dict) -> None:
    if runtime.on_lambda():
        kv.set_json(AUTOPLAY_KEY, m, ttl=3600)
    else:
        state["autoplay"] = m


def _autoplay_tick() -> None:
    """Each world with autoplay on: the next demo patient, in turn, moves on a week."""
    from swapnet import personas, worlds
    live = set(worlds.active())
    current = _autoplay_map()
    for w, until in list(current.items()):
        if _ms() > until or (w and w not in live):
            current.pop(w, None)
            _save_autoplay(current)
            continue
        if _busy(w):
            continue
        with db.in_world(w):
            ids = personas.journeys()
            _turn[w] = _turn.get(w, -1) + 1
            _advance(ids[_turn[w] % len(ids)])


def _loop() -> None:
    _stop.wait(5)  # let the API finish starting
    while not _stop.is_set():
        try:
            sweep()
            if not paused():
                _autoplay_tick()
        except Exception:
            pass  # the graph may be mid-reset; try again next tick
        _stop.wait(INTERVAL)


def start() -> None:
    if runtime.on_lambda():
        return   # EventBridge Scheduler drives the watch there (scheduled())
    if ENABLED and not any(t.name == "kindred-watch" for t in threading.enumerate()):
        threading.Thread(target=_loop, name="kindred-watch", daemon=True).start()


def stop() -> None:
    _stop.set()
