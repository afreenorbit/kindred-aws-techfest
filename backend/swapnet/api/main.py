"""HTTP API for the KindRed web app. Every response that comes from the graph carries the
named queries that produced it (`queries`), so the UI can show the Cypher."""
import json
import re
import threading
import time
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from swapnet import access, chat, config, explore, organs, personas, programs, reasoning, records, scenario, voice, worlds
from swapnet import events as event_bus  # not "events": the /api/events endpoint below takes that name
from swapnet.access import Viewer
from contextlib import asynccontextmanager

import anthropic
import httpx
from botocore.exceptions import BotoCoreError, ClientError

from swapnet import budget

from swapnet.agents import ask as ask_agent
from swapnet.agents import core, watch
from swapnet.agents import health as health_agent
from swapnet.graph import db


@asynccontextmanager
async def lifespan(_app):
    watch.start()
    yield
    watch.stop()


async def _world(request: Request, x_kindred_world: str | None = Header(default=None)):
    """Every request runs in the caller's world: the shared demo, or the private copy named in X-KindRed-World.
    Async, so the world is set in the request's own context and every sync endpoint inherits it. Each request also
    checks its graphs against DynamoDB once (another Lambda instance may have written since)."""
    db.invalidate()
    watch.seen()
    if not x_kindred_world or (request.url.path == "/api/worlds" and request.method == "POST"):
        return
    if not worlds.touch(x_kindred_world):
        raise HTTPException(410, "Your private demo copy has expired or doesn't exist. Start a new one, or use the shared demo.")
    db.set_world(x_kindred_world)


app = FastAPI(title="KindRed API", description="Synthetic demo data. No real patients.", lifespan=lifespan,
              dependencies=[Depends(_world)])
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(Exception)
async def _crashed(request: Request, exc: Exception):
    """An unexpected error still answers in JSON with the CORS header, so the web app sees a real (retryable) error
    instead of a blocked response, e.g. a query that ran while Restart demo was rebuilding the graph."""
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": f"the server hit an error ({type(exc).__name__}); try again in a moment"}, status_code=500,
                        headers={"Access-Control-Allow-Origin": "*"})
_busy = threading.Lock()

ACTIVE = ["selected", "offered", "testing", "committee", "locked", "broken"]


@app.get("/api/health")
def health():
    db.ping()
    return {"ok": True, "store": db.store().kind}


@app.post("/api/demo/reset")
def reset():
    if not _busy.acquire(blocking=False):
        raise HTTPException(409, "a reset is already running")
    try:
        with core.LOCK:
            r = scenario.load()
        return {"ok": True, "seed": r["seed"], "pairs": r["pairs"], "plan": _plan_brief(r["plan"])}
    finally:
        _busy.release()


@app.post("/api/demo/add-chennai")
def add_chennai():
    with core.LOCK:
        return scenario.add_chennai()


def _plan_brief(p: dict) -> dict:
    return {k: p[k] for k in ("run_id", "optimal", "solve_ms", "expected_tx", "planned_tx", "candidates", "components", "queries")}


@app.post("/api/plan/run")
def run_plan():
    with core.LOCK:
        return _plan_brief(core.MatchingAgent().run_plan())


@app.get("/api/organs")
def organ_list():
    """The organs the exchange runs, for labels and filters in the web app."""
    return [{"name": o.name, "prefix": o.prefix, "test_name": o.test_name, "hospitals": o.hospitals()}
            for o in organs.ORGANS.values()]


def _organ(organ: str | None) -> str | None:
    try:
        return programs.check_organ(organ)
    except KeyError as e:
        raise HTTPException(400, str(e.args[0]))


def _program_visible(v: Viewer, organ: str) -> None:
    if organ not in v.programs():
        raise HTTPException(403, f"{v.name} has no access to the {organ} program")


def _loop_scope(loop_id: str) -> tuple[str, list[str]]:
    """A loop's organ and the hospitals of its families, for scope checks."""
    rows = db.raw("MATCH (p:Pair)-[:IN_LOOP]->(l:Loop {loop_id: $l}) MATCH (p)-[:REGISTERED_AT]->(h:Hospital) "
                  "RETURN l.organ AS o, collect(DISTINCT h.code) AS hs", {"l": loop_id})
    if not rows or rows[0]["o"] is None:
        raise HTTPException(404, "no such loop")
    return rows[0]["o"], rows[0]["hs"]


@app.get("/api/me")
def me(v: Viewer = Depends(access.viewer)):
    """The demo identity making requests, its role, programs and scope. There is no authentication."""
    return v.public()


@app.get("/api/programs")
def program_list(v: Viewer = Depends(access.viewer)):
    """The transplant programs this viewer can see, with live counts. One platform, one entry per organ."""
    loops = _loops()
    counts = {r["o"]: r for r in db.raw("MATCH (p:Pair) RETURN p.organ AS o, count(p) AS pairs, "
                                         "sum(CASE WHEN p.status = 'waiting' THEN 1 ELSE 0 END) AS waiting")}
    out = []
    for name in v.programs():
        live = [l for l in loops if l["organ"] == name and l["status"] != "broken"]
        out.append({**programs.program(name), "pairs": counts.get(name, {}).get("pairs", 0),
                    "waiting": counts.get(name, {}).get("waiting", 0), "loops": len(live),
                    "expected_tx": round(sum(l["expected_tx"] for l in live), 1)})
    return out


@app.get("/api/programs/{organ}")
def program_detail(organ: str, v: Viewer = Depends(access.viewer)):
    organ = _organ(organ)
    if organ is None:
        raise HTTPException(400, "name one program")
    _program_visible(v, organ)
    return {**programs.program(organ), "scenario_state": programs.scenario(organ)}


@app.get("/api/pairs")
def pair_list(organ: str | None = None, v: Viewer = Depends(access.viewer)):
    """Shared exchange facts per pair, in one program or every program the viewer can see."""
    organ = _organ(organ)
    if organ:
        _program_visible(v, organ)
    with db.track() as tr:
        rows = [r for r in programs.pairs(organ) if v.sees(r["code"], r["organ"])]
    return {"organ": organ, "pairs": rows, "privacy": "Shared exchange data only: no names, documents or clinical notes.",
            "queries": tr.ran}


@app.get("/api/families/{pair_id}/explore")
def family_explore(pair_id: str, hops: int = 1, v: Viewer = Depends(access.viewer)):
    """One family as a small graph: its parts (patient, donor, blood groups, antigens, antibodies), why its own donor
    can't give, and the families around it at 1, 2 or 3 hops, with the swaps that close back to it (Q55-Q57)."""
    pid = pair_id.upper()
    out = _cached(f"explore:{pid}:{hops}", lambda: (lambda g: g and reasoning.annotate(g))(explore.family(pid, hops)))
    if out is None:
        raise HTTPException(404, f"{pair_id} is not in the graph")
    fam = next(n for n in out["nodes"] if n["id"] == f"fam:{out['center']}")
    hosp = next(n for n in out["nodes"] if n["type"] == "hospital")
    if not v.sees(hosp["data"]["code"], fam["data"]["organ"]):
        raise HTTPException(403, f"{pair_id} is outside your hospitals or programs")
    return out


# ---------------------------------------------------------------- the reasoning layer: walkthroughs and voice

def _localise(steps: list[dict], lang: str) -> dict:
    """Steps in the asked language (translated by Amazon Translate), each with the text a voice should read."""
    if lang not in voice.LANGUAGES:
        raise HTTPException(400, f"unsupported language {lang}; try one of {', '.join(voice.LANGUAGES)}")
    try:
        out = [{**s, "text": voice.translate(s["text"], lang), "spoken": voice.translate(reasoning.spoken(s["text"]), lang)}
               for s in steps]
    except (BotoCoreError, ClientError) as e:
        raise HTTPException(502, f"translation failed ({type(e).__name__}); try English")
    return {"lang": lang, "steps": out, "voice": voice.can_speak(lang), "source": "Every sentence is built from graph data; "
            "Amazon Translate only translates it and Amazon Polly reads it."}


@app.get("/api/voice")
def voice_status():
    """Whether spoken walkthroughs are available (Amazon Polly and Translate), and in which languages."""
    return voice.status()


class SpeakBody(BaseModel):
    text: str
    lang: str = "en-IN"


@app.post("/api/voice/speak")
def voice_speak(body: SpeakBody):
    """The text read aloud (MP3), by Amazon Polly with the backend's own role. Cached in S3, within the daily budget."""
    if not voice.enabled():
        raise HTTPException(503, "spoken walkthroughs need KINDRED_VOICE=polly and AWS credentials")
    if not body.text.strip() or len(body.text) > 2500:
        raise HTTPException(400, "text must be 1-2500 characters")
    try:
        audio = voice.speak(body.text, body.lang)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except budget.OverBudget as e:
        raise HTTPException(429, str(e))
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        raise HTTPException(429 if "Throttl" in code else 502, f"Amazon Polly returned {code}")
    except BotoCoreError as e:
        raise HTTPException(502, f"couldn't reach Amazon Polly ({type(e).__name__})")
    return Response(content=audio, media_type="audio/mpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/families/{pair_id}/walkthrough")
def family_walkthrough(pair_id: str, lang: str = "en-IN"):
    """A spoken, step-by-step explanation of one family's graph: who they are, why their own donor can't give, who the
    graph tried and why each failed, the 2-way and 3-way swaps found, and what the agents chose."""
    steps = reasoning.family_walkthrough(pair_id.upper())
    if steps is None:
        raise HTTPException(404, f"{pair_id} is not in the graph")
    return _localise(steps, lang)


@app.get("/api/swaps/{loop_id}/walkthrough")
def swap_walkthrough(loop_id: str, lang: str = "en-IN"):
    """A spoken, step-by-step explanation of one swap: each donation and why it works, any failure, the backup, the
    committee, and the overall chance."""
    return _localise(reasoning.swap_walkthrough(loop_detail(loop_id)), lang)


@app.get("/api/exchanges")
def exchange_list(organ: str | None = None, v: Viewer = Depends(access.viewer)):
    """Loops (exchanges) in one program, or every program the viewer can see."""
    organ = _organ(organ)
    if organ:
        _program_visible(v, organ)
    return [l for l in _cached("loops", _loops) if (organ is None or l["organ"] == organ)
            and all(v.sees(p["code"], l["organ"]) for p in l["pairs"])]


@app.get("/api/loops/{loop_id}/evidence")
@app.get("/api/exchanges/{loop_id}/evidence")
def loop_evidence(loop_id: str, v: Viewer = Depends(access.viewer)):
    organ, hs = _loop_scope(loop_id)
    v.require_scope(hs, organ)
    with db.track() as tr:
        ev = programs.evidence(loop_id)
    return {**ev, "queries": tr.ran}


@app.get("/api/matches")
def matches(organ: str, pair_id: str, v: Viewer = Depends(access.viewer)):
    """Possible donations to and from one pair inside its program. The organ is required and must match the pair."""
    organ = _organ(organ)
    if organ is None:
        raise HTTPException(400, "organ is required")
    _program_visible(v, organ)
    with db.track() as tr:
        rows = db.run("Q30_exchange_candidates", {"pair_id": pair_id, "organ": organ})
    if not rows:
        raise HTTPException(404, f"{pair_id} is not a {organ} pair")
    r = rows[0]
    return {**r, "gives": [g for g in r["gives"] if g], "receives": [x for x in r["receives"] if x], "queries": tr.ran}


@app.get("/api/integrity")
def integrity(organ: str | None = None, v: Viewer = Depends(access.viewer)):
    """Shared and program-specific workflow checks (never medical judgements)."""
    organ = _organ(organ)
    if organ:
        _program_visible(v, organ)
    out = programs.integrity(organ)
    out["findings"] = [f for f in out["findings"] if f["organ"] in v.programs() or f["organ"] is None]
    return out


@app.get("/api/simulations")
def simulations(organ: str | None = None, v: Viewer = Depends(access.viewer)):
    """Each program's demo scenario (initial state, failure event, repair strategy, review step) and its live state."""
    organ = _organ(organ)
    names = [organ] if organ else v.programs()
    for n in names:
        _program_visible(v, n)
    return [programs.scenario(n) for n in names]


@app.get("/api/audit")
def audit(organ: str | None = None, since: int = 0, v: Viewer = Depends(access.viewer)):
    """Events tagged with the program they belong to ('shared' when they span programs)."""
    organ = _organ(organ)
    if organ:
        _program_visible(v, organ)
    rows = _tag_events(db.run("Q18_events_since", {"since": since}))
    return [e for e in rows if organ is None or e["organ"] in (organ, "shared")]


_LOOP_REF = re.compile(r"\b([A-Z])-\d{4}\b")
_PAIR_REF = re.compile(r"\bP-\d{4}\b")


def _tag_events(rows: list[dict]) -> list[dict]:
    """Which program an event belongs to, from the loops and pairs it names (or the organ word it uses)."""
    pair_organ = {r["p"]: r["o"] for r in db.raw("MATCH (p:Pair) RETURN p.pair_id AS p, p.organ AS o")}
    prefix = {o.prefix: o.name for o in organs.ORGANS.values()}
    for e in rows:
        seen = {prefix[m + "-"] for m in _LOOP_REF.findall(e["text"]) if m + "-" in prefix}
        seen |= {pair_organ[p] for p in _PAIR_REF.findall(e["text"]) if p in pair_organ}
        if not seen:
            seen = {o for o in organs.names() if re.search(rf"\b{o}\b", e["text"], re.I)}
        e["organ"] = seen.pop() if len(seen) == 1 else "shared"
    return rows


_cache: dict[tuple, tuple[int, float, object]] = {}
CACHE_S = 2.0


def _cached(name: str, fn):
    """A whole-pool read, shared by everyone looking at the same world until the exchange graph is written to (or
    CACHE_S passes, for writes made by another process). Under load, many visitors polling the pool then cost one
    traversal instead of one each."""
    key, stamp = (db.world(), name), db.writes()
    hit = _cache.get(key)
    if hit and hit[0] == stamp and time.monotonic() - hit[1] < CACHE_S:
        return hit[2]
    out = fn()
    _cache[key] = (stamp, time.monotonic(), out)
    return out


@app.get("/api/pool")
def pool():
    return _cached("pool", _pool_now)


def _pool_now():
    with db.track() as tr:
        tiles = db.run("Q20_pool_summary", {"urgent_meld": organs.get("liver").params()["urgent_meld"]})[0]
        comps = db.run("Q07_components")
    # Organ counts from a collected list: sum(CASE ...) after this OPTIONAL MATCH would count hospitals without pairs.
    hospitals = db.raw("MATCH (h:Hospital) OPTIONAL MATCH (h)<-[:REGISTERED_AT]-(p:Pair) WITH h, collect(p.organ) AS os "
                       "RETURN h.code AS code, h.city AS city, h.lat AS lat, h.lon AS lon, size(os) AS pairs, "
                       "size([o IN os WHERE o = 'liver']) AS liver_pairs ORDER BY code")
    plan = db.raw("MATCH (p:Plan) WHERE NOT p.run_id STARTS WITH 'repair' AND NOT p.run_id STARTS WITH 'rematch' "
                  "RETURN p ORDER BY p.at DESC LIMIT 1")
    loops = _loops()
    with db.track() as tr2:
        links = db.run("Q24_loop_links", {"loop_ids": [l["loop_id"] for l in loops]})
        bridges = db.run("Q19_bridge_pairs", {"limit": 5})
    tr.ran += tr2.ran
    broken = sum(1 for l in loops if l["status"] == "broken")
    live = [l for l in loops if l["status"] != "broken"]
    by_organ = {o: {"loops": len([l for l in live if l["organ"] == o]),
                    "expected_tx": round(sum(l["expected_tx"] for l in live if l["organ"] == o), 1),
                    "planned_tx": sum(len(l["pairs"]) for l in live if l["organ"] == o)} for o in organs.names()}
    return {
        "tiles": {**tiles, "loops": len(live), "broken": broken,
                  "expected_tx": round(sum(l["expected_tx"] for l in live), 1),
                  "planned_tx": sum(len(l["pairs"]) for l in live),
                  "components": len(comps)},
        "by_organ": by_organ,
        "hospitals": hospitals,
        "plan": plan[0]["p"].properties if plan else None,
        "loops": loops,
        "links": links,
        "demo": _demo_story(),
        "bridges": bridges,
        "open_tasks": _tasks(),
        "escalations": _escalations(),
        "queries": tr.ran,
    }


def _loops() -> list[dict]:
    rows = db.raw("""MATCH (p:Pair)-[r:IN_LOOP]->(l:Loop) WHERE l.status IN $s
                     MATCH (p)-[:REGISTERED_AT]->(h:Hospital)
                     WITH l, p, h ORDER BY r.pos
                     OPTIONAL MATCH (l)-[:REPLACED_BY]->(n:Loop)
                     RETURN l.loop_id AS loop_id, coalesce(l.organ, 'kidney') AS organ, l.kind AS kind, l.status AS status, l.p_success AS p_success,
                            l.expected_tx AS expected_tx, l.has_fallback AS has_fallback, l.created_at AS created_at,
                            n.loop_id AS replaced_by,
                            collect({pair_id: p.pair_id, code: h.code, city: h.city, lat: h.lat, lon: h.lon}) AS pairs
                     ORDER BY l.created_at DESC, loop_id""", {"s": ACTIVE})
    return rows


def _demo_story() -> dict:
    """Where the scripted demo stands, so the web app can suggest the next step."""
    r = db.raw("""OPTIONAL MATCH (c:Pair {pair_id: 'P-0377'})
                  OPTIONAL MATCH (:Pair {pair_id: 'P-0154'})-[:IN_LOOP]->(l:Loop) WHERE l.status <> 'fallback'
                  WITH c, l ORDER BY l.created_at
                  RETURN c IS NOT NULL AS chennai, collect({id: l.loop_id, status: l.status}) AS loops""")
    row = r[0] if r else {"chennai": False, "loops": []}
    loops = [l for l in row["loops"] if l.get("id")]
    hero = loops[0] if loops else None
    now = loops[-1] if loops else None
    return {"chennai_added": bool(row["chennai"]), "hero_loop": hero and hero["id"], "hero_status": hero and hero["status"],
            "repaired_into": now["id"] if now and hero and now["id"] != hero["id"] else None,
            "family_pair": "P-0154", "new_family_pair": "P-0377"}


def _tasks() -> list[dict]:
    """Repairs waiting for a person's decision."""
    return db.raw("MATCH (t:Task {status: 'open'})-[:ABOUT]->(l:Loop) WHERE t.kind IN ['approve_repair', 'escalate'] "
                  "RETURN t.task_id AS task_id, t.kind AS kind, l.loop_id AS loop_id, t.created_at AS at ORDER BY at DESC")


def _escalations() -> list[dict]:
    """Committee files the clerk escalated to the coordinator."""
    rows = db.raw("MATCH (t:Task {status: 'open', kind: 'committee_escalation'})-[:ABOUT]->(l:Loop) "
                  "RETURN t.task_id AS task_id, l.loop_id AS loop_id, t.created_at AS at, t.payload AS p ORDER BY at DESC")
    return [{**{k: r[k] for k in ("task_id", "loop_id", "at")}, **json.loads(r["p"])} for r in rows]


@app.get("/api/loops/{loop_id}")
def loop_detail(loop_id: str):
    with db.track() as tr:
        links = db.run("Q13_explain_loop", {"loop_id": loop_id})
        if not links:
            raise HTTPException(404, "no such loop")
        fams = db.raw("""MATCH (p:Pair)-[r:IN_LOOP]->(:Loop {loop_id: $l})
                         MATCH (p)-[:REGISTERED_AT]->(h:Hospital), (p)-[:HAS_DONOR]->(d:Donor), (p)-[:HAS_PATIENT]->(t:Patient)
                         OPTIONAL MATCH (d)-[:HAS_LIVER]->(lv:LiverProfile)
                         RETURN p.pair_id AS pair_id, coalesce(p.organ, 'kidney') AS organ, h.city AS city, h.code AS code,
                                d.abo AS donor_abo, d.relation AS donor_relation, d.untyped_loci AS untyped, t.abo AS patient_abo,
                                t.cpra AS cpra, t.meld AS meld, t.weight_kg AS patient_weight_kg, p.failed_count AS failed_count,
                                CASE WHEN lv IS NULL THEN null ELSE properties(lv) END AS liver ORDER BY r.pos""", {"l": loop_id})
        for f in fams:
            f["own_clash"] = organs.get(f["organ"]).own_clash(f)
        meta = db.raw("""MATCH (l:Loop {loop_id: $l}) OPTIONAL MATCH (l)-[:REPLACED_BY]->(n:Loop)
                         OPTIONAL MATCH (o:Loop)-[:REPLACED_BY]->(l)
                         OPTIONAL MATCH (fb:Loop)-[:FALLBACK_FOR]->(l)
                         RETURN l AS l, n.loop_id AS replaced_by, o.loop_id AS replaces, fb.loop_id AS fallback""", {"l": loop_id})[0]
        workflow = _workflow(loop_id, links)
        readiness = core.CommitteeClerk().readiness(loop_id)
        ev = programs.evidence(loop_id)
        props = meta["l"].properties
        checklist = programs.checklist(loop_id, props.get("organ") or organs.DEFAULT, readiness, ev)
        failures = db.raw("MATCH (f:Failure)-[:BROKE]->(:Loop {loop_id: $l}) RETURN f.failure_id AS id", {"l": loop_id})
        trail_ids = [loop_id] + [x for x in (meta["replaced_by"], meta["replaces"]) if x]
        trail = db.run("Q14_decision_trail", {"loop_ids": trail_ids, "failure_ids": [f["id"] for f in failures],
                                              "pair_ids": []})
        task = db.raw("""MATCH (t:Task)-[:ABOUT]->(l:Loop) WHERE l.loop_id IN $ids AND t.kind IN ['approve_repair', 'escalate']
                         RETURN t.task_id AS task_id, t.kind AS kind, t.status AS status, t.payload AS payload, t.result AS result,
                                t.declined_by AS declined_by, t.done_at AS done_at
                         ORDER BY t.created_at DESC LIMIT 1""", {"ids": trail_ids})
    proposal = None
    if task:
        proposal = {**json.loads(task[0]["payload"]), "task_id": task[0]["task_id"], "kind": task[0]["kind"],
                    "status": task[0]["status"], "result": task[0]["result"], "declined_by": task[0]["declined_by"],
                    "done_at": task[0]["done_at"]}
    return {"loop": props, "replaced_by": meta["replaced_by"], "replaces": meta["replaces"],
            "fallback": meta["fallback"], "families": fams, "links": links, "workflow": workflow,
            "committee": readiness, "decisions": trail, "proposal": proposal,
            "evidence": ev, "checklist": checklist, "timeline": programs.timeline(props),
            "exchange_label": programs.program(props.get("organ") or organs.DEFAULT)["exchange_label"], "queries": tr.ran}


@app.get("/api/loops/{loop_id}/records")
def loop_records(loop_id: str):
    """The swap's records in Amazon S3 (Object Lock: they can't be changed or deleted while retained), newest first,
    each with a download link that works for a few minutes. Off without KINDRED_RECORDS_BUCKET."""
    if not db.raw("MATCH (l:Loop {loop_id: $l}) RETURN l.loop_id AS l", {"l": loop_id}):
        raise HTTPException(404, "no such loop")
    try:
        return records.list_for(loop_id)
    except (BotoCoreError, ClientError) as e:
        raise HTTPException(503, f"the records bucket can't be read right now: {e}")


@app.get("/api/aws/workflow")
def aws_workflow():
    """Which of the event-driven AWS pieces this deployment has switched on (for the How it works screen)."""
    return {"event_bus": event_bus.BUS or None, "records_bucket": records.BUCKET or None,
            "records_retain_days": records.RETAIN_DAYS if records.BUCKET else None,
            "recent_events": [{"type": e["detail_type"], "loop_id": e["detail"].get("loop_id"), "at": e["detail"]["at"],
                               "type_of_world": "private copy" if e["detail"].get("world") else "shared demo"}
                              for e in event_bus.SENT if e["detail"].get("world", "") == db.world()][-20:][::-1]}


def _workflow(loop_id: str, links: list[dict]) -> list[dict]:
    offers = {r["p"]: r["resp"] for r in db.raw(
        "MATCH (o:Offer)-[:FOR]->(:Loop {loop_id: $l}) MATCH (o)-[:TO]->(p:Pair) RETURN p.pair_id AS p, o.response AS resp",
        {"l": loop_id})}
    tests = {(r["a"], r["b"]): r for r in db.raw(
        """MATCH (x:Crossmatch)-[:IN]->(:Loop {loop_id: $l}) MATCH (x)-[:DONOR_OF]->(a:Pair), (x)-[:PATIENT_OF]->(b:Pair)
           RETURN a.pair_id AS a, b.pair_id AS b, x.result AS result, x.antibody AS antibody, x.test_id AS test_id, x.due_at AS due,
                  coalesce(x.kind, 'crossmatch') AS kind""",
        {"l": loop_id})}
    out = []
    for l in links:
        a, b = l["from_pair"], l["to_pair"]
        accepted = [offers.get(a), offers.get(b)]
        t = tests.get((a, b))
        out.append({"link": f"{l['from_city']} → {l['to_city']}", "from_pair": a, "to_pair": b,
                    "offered": bool(offers), "accepts": sum(1 for x in accepted if x == "accept"),
                    "holds": sum(1 for x in accepted if x == "hold"),
                    "test": t and ("done" if t["result"] != "pending" else "requested"), "test_kind": t and t["kind"],
                    "result": t and t["result"], "antibody": t and t["antibody"], "due": t and t["due"]})
    return out


@app.get("/api/committee")
def committee(organ: str | None = None):
    """Committee readiness for every loop that is past matching, most urgent first, with each loop's own
    program checklist (data/params `program.committee_review`)."""
    organ = _organ(organ)
    with db.track() as tr:
        rows = [l for l in _loops() if l["status"] in ("testing", "committee", "locked", "offered")
                and (organ is None or l["organ"] == organ)]
        out = []
        for l in rows:
            r = core.CommitteeClerk().readiness(l["loop_id"])
            days_left = min((p["days_left"] for p in r["pairs"]), default=None)
            out.append({**l, "committee": r, "days_left": days_left, "checklist": programs.checklist(l["loop_id"], l["organ"], r),
                        "ready": all(not p["missing"] for p in r["pairs"])})
    out.sort(key=lambda x: (x["ready"], x["days_left"] if x["days_left"] is not None else 999))
    return {"loops": out, "queries": tr.ran}


@app.post("/api/loops/{loop_id}/lab")
def run_lab(loop_id: str, v: Viewer = Depends(access.viewer)):
    v.require("can_run_tests")
    organ, hs = _loop_scope(loop_id)
    v.require_scope(hs, organ)
    with core.LOCK, db.track() as tr:
        try:
            res = core.CrossmatchCoordinator().run_lab(loop_id)
        except core.LoopClosed as e:
            raise HTTPException(409, str(e))
    return {"results": res, "queries": tr.ran}


@app.post("/api/loops/{loop_id}/chase")
def chase(loop_id: str):
    with core.LOCK:
        step = core.CommitteeClerk().chase(loop_id)
    return {"ok": True, "step": step}


class Approve(BaseModel):
    choice: str = "recommended"


def _task_scope(v: Viewer, task_id: str) -> None:
    """Approving or declining a repair is a human decision: it needs the role and every hospital in scope."""
    v.require("can_approve")
    r = db.raw("MATCH (t:Task {task_id: $t}) OPTIONAL MATCH (t)-[:ABOUT]->(l:Loop) RETURN t.status AS s, l.loop_id AS l",
               {"t": task_id})
    if not r:
        raise HTTPException(404, f"no task {task_id} in the graph")
    if r[0]["s"] != "open":
        raise HTTPException(409, f"task {task_id} is already {r[0]['s']}")
    if r[0]["l"]:
        organ, hs = _loop_scope(r[0]["l"])
        v.require_scope(hs, organ)


@app.post("/api/tasks/{task_id}/approve")
def approve(task_id: str, body: Approve, v: Viewer = Depends(access.viewer)):
    _task_scope(v, task_id)
    with core.LOCK:
        r = core.MatchingAgent().approve(task_id, body.choice)
    if "error" in r:
        raise HTTPException(400, r["error"])
    return r


class Decline(BaseModel):
    reason: str


@app.post("/api/tasks/{task_id}/decline")
def decline(task_id: str, body: Decline, v: Viewer = Depends(access.viewer)):
    _task_scope(v, task_id)
    if not body.reason.strip():
        raise HTTPException(400, "a reason is required")
    with core.LOCK:
        r = core.MatchingAgent().decline(task_id, body.reason.strip())
    if "error" in r:
        raise HTTPException(400, r["error"])
    return r


class AskBody(BaseModel):
    question: str
    history: list[dict] = []


@app.get("/api/ask/status")
def ask_status():
    """Which model answers (Claude, or a local model through Ollama) and whether it is reachable right now."""
    return {**ask_agent.status(), "tools": [t["name"] for t in ask_agent.TOOLS]}


@app.get("/api/ask/history")
def ask_history(v: Viewer = Depends(access.viewer)):
    """Answered questions remembered in the graph (Question nodes) that this viewer may see."""
    with db.track() as tr:
        rows = ask_agent.recent(v)
    return {"questions": rows, "queries": tr.ran}


@app.get("/api/ask/examples")
def ask_examples(v: Viewer = Depends(access.viewer)):
    """Example conversations for the Ask page: the same tools a model picks, run live on the graph, with a sentence
    written by code instead of a model (each answer says so)."""
    from swapnet.agents import examples
    return {"examples": _cached(f"ask-examples:{v.name}", lambda: examples.build(v))}


@app.post("/api/ask")
def ask(body: AskBody, v: Viewer = Depends(access.viewer)):
    """Ask KindRed: a model (Claude or a local one) answers from the graph through a fixed set of read-only tools."""
    q = body.question.strip()
    if not q:
        raise HTTPException(400, "a question is required")
    if len(q) > 2000:
        raise HTTPException(400, "keep the question under 2000 characters")
    st = ask_agent.status()
    if not st["enabled"]:
        raise HTTPException(503, f"Ask KindRed's model ({st['model']}) isn't available: {st['how']}")
    try:
        return ask_agent.ask(q, v, body.history)
    except budget.OverBudget as e:
        raise HTTPException(429, str(e))
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if "Throttl" in code:
            raise HTTPException(429, "the model is rate limited right now; try again in a minute")
        raise HTTPException(503 if code in ("AccessDeniedException", "UnrecognizedClientException") else 502,
                            f"Amazon Bedrock returned {code}")
    except BotoCoreError as e:
        raise HTTPException(503, f"couldn't reach Amazon Bedrock: {type(e).__name__}")
    except httpx.TimeoutException:
        raise HTTPException(504, f"the model ({st['model']}) took too long to answer; try a narrower question")
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code == 429:
            raise HTTPException(429, "the model is rate limited right now; try again in a minute")
        raise HTTPException(503 if code in (401, 403) else 502, f"{st['model']} returned {code}"
                            + ("; check the API key in .env" if code in (401, 403) else ""))
    except httpx.HTTPError as e:
        raise HTTPException(503, f"couldn't reach {st['model']}: {type(e).__name__}")
    except anthropic.AuthenticationError:
        raise HTTPException(503, "the Anthropic API key was rejected; check ANTHROPIC_API_KEY in .env")
    except anthropic.RateLimitError:
        raise HTTPException(429, "the model is rate limited right now; try again in a minute")
    except anthropic.APIConnectionError:
        raise HTTPException(503, "couldn't reach the Anthropic API")
    except anthropic.APIStatusError as e:
        raise HTTPException(502, f"model error {e.status_code}: {e.message}")


@app.get("/api/agents")
def agents():
    """What the background watch has been doing, in the caller's world."""
    st = watch.public_state()
    return {**{k: v for k, v in st.items() if k != "worlds"}, "last_actions": (st.get("worlds") or {}).get(db.world(), [])}


# ---------------------------------------------------------------- private demo copies (worlds)

@app.post("/api/worlds")
def world_create():
    """Start a private copy of the whole demo for one visitor: their own pool, patients and memory, in their own
    graphs. Send its id as X-KindRed-World on every request."""
    if not _busy.acquire(blocking=False):
        raise HTTPException(409, "a demo is being loaded right now; try again in a few seconds")
    try:
        with core.LOCK:
            return worlds.create()
    except worlds.Full as e:
        raise HTTPException(503, str(e))
    finally:
        _busy.release()


@app.get("/api/worlds/current")
def world_current():
    """Which world this request is in: the shared demo, or a private copy (with how long until it expires)."""
    w = db.world()
    return {"shared": True, "id": None} if not w else {"shared": False, **(worlds.info(w) or {"id": w})}


@app.get("/api/worlds/current/stats")
def world_stats():
    """How many chat messages and page visits each graph of this world holds. The load test (loadtest/) checks these
    against what it wrote, so a lost or doubled write shows up."""
    out = {}
    for g in db.graphs():
        if g.startswith(("chat_", "mem_")):
            r = db.raw("MATCH (m:Message) WITH count(m) AS m OPTIONAL MATCH (s:Session) RETURN m, count(s) AS s", graph=g)
            out[g] = {"messages": r[0]["m"], "sessions": r[0]["s"]} if r else {"messages": 0, "sessions": 0}
    return {"world": db.world() or None, "graphs": out}


@app.delete("/api/worlds/current")
def world_delete():
    w = db.world()
    if not w:
        raise HTTPException(400, "the shared demo can't be deleted")
    worlds.delete(w)
    for k in [k for k in _cache if k[0] == w]:
        _cache.pop(k, None)
    return {"deleted": w}


@app.get("/api/agents/graph")
def agents_graph():
    """The agents as a graph, read from the graph itself: what drives each, which graphs it reads and writes, the open hand-offs
    between them, and what they just did (the Agents page)."""
    from swapnet.agents import network
    return network.build()


@app.post("/api/agents/sweep")
def agents_sweep():
    """Run the watch now instead of waiting for the next tick."""
    return watch.sweep()


@app.post("/api/agents/run-week")
def agents_run_week():
    """Run the agents through one simulated week now: every demo patient moves on a week (a finished journey starts
    again) and the watch sweeps. It runs in the background; the Agents page plays each action as it lands."""
    if watch.paused():
        raise HTTPException(409, "the agents are paused while a test run holds the graph; try again in a few minutes")
    return {"started": watch.run_week(db.world())}


class AutoplayBody(BaseModel):
    on: bool
    minutes: float | None = None


@app.post("/api/agents/autoplay")
def agents_autoplay(body: AutoplayBody):
    """Autoplay for the caller's world: on every sweep the next demo patient moves on a week, so every agent gets work
    while nobody presses anything. It turns itself off after `minutes` (default 15)."""
    return watch.autoplay(db.world(), body.on, body.minutes)


# ---------------------------------------------------------------- demo patients (docs/personas.md)

def _persona(pid: str) -> dict:
    p = personas.get(pid)
    if not p:
        raise HTTPException(404, f"no demo patient {pid!r}")
    if not db.raw("MATCH (me:Person {persona_id: $p}) RETURN me.week AS w", {"p": pid}, graph=personas.memory_graph(pid)):
        raise HTTPException(409, "the demo patients aren't loaded yet; press Restart demo")
    return p


@app.get("/api/personas")
def persona_list():
    """The demo patients a visitor can open without signing up, with their current stage."""
    out = []
    for pid in personas.ids():
        try:
            _persona(pid)
            out.append(personas.summary(pid))
        except HTTPException:
            continue
    return out


@app.get("/api/personas/{pid}")
def persona_detail(pid: str):
    """One demo patient's journey: readings (hospital graph), memory (persona graph), hand-offs (exchange graph)."""
    _persona(pid)
    return personas.journey(pid)


@app.post("/api/personas/{pid}/session")
def persona_session(pid: str):
    """A visit to the patient's page. The greeting comes from memory: what changed since the last visit."""
    _persona(pid)
    with core.LOCK:
        return personas.start_session(pid)


_journey_lock = personas.journey_lock


@app.post("/api/personas/{pid}/advance")
def persona_advance(pid: str, week: int | None = None):
    """One simulated week: new families may join, the agents move the case one step on their own, a new reading
    arrives, the health watch assesses it and agents pick up their hand-offs. No step waits for a person.

    Two people on the same demo can't move one journey at once: `week` is the week the caller is looking at, and the
    request is refused if the journey has moved on since (optimistic locking), or while another advance is running."""
    p = _persona(pid)
    lock = _journey_lock(pid)
    if not lock.acquire(blocking=False):
        raise HTTPException(409, f"Someone else is moving {p['name']}'s journey right now. Wait a moment, or start your own private copy.")
    try:
        if week is not None and personas.clock(pid)["week"] != week:
            raise HTTPException(409, f"{p['name']}'s journey moved on while you were looking (someone else pressed Next week). "
                                     "The page now shows the latest week.")
        with core.LOCK, db.track() as tr:
            try:
                r = health_agent.advance(pid)
            except health_agent.EndOfJourney as e:
                raise HTTPException(409, str(e))
        return {**r, "queries": tr.ran}
    finally:
        lock.release()


class ChatBody(BaseModel):
    message: str


def _subject(key: str) -> dict:
    s = chat.subject(key)
    if not s:
        raise HTTPException(404, f"{key} is not in the graph")
    return s


def _chat_reply(s: dict, body: ChatBody, v: Viewer) -> dict:
    """One turn of a chat about one patient: turned away if it names another family, otherwise answered by Ask KindRed
    from the graph with the earlier turns as context. Both turns are stored in the patient's chat graph."""
    q = body.message.strip()
    if not q:
        raise HTTPException(400, "a message is required")
    if len(q) > 1000:
        raise HTTPException(400, "keep the message under 1000 characters")
    history = [{"role": m["role"], "content": m["text"]} for m in chat.history(s)][-6:]
    redirect = chat.off_topic(s, q)
    if redirect:
        answer, tools, model, trace, memory = redirect, [], "guard (no model)", [], []
    else:
        st = ask_agent.status()
        if not st["enabled"]:
            raise HTTPException(503, f"Ask KindRed's model ({st['model']}) isn't available: {st['how']}")
        try:
            out = ask_agent.ask(chat.frame(s, q), v, history)
        except budget.OverBudget as e:
            raise HTTPException(429, str(e))
        except (httpx.HTTPError, ClientError, BotoCoreError) as e:
            raise HTTPException(503, f"couldn't reach {st['model']}: {type(e).__name__}")
        answer, tools, model, trace = out["answer"], [t["tool"] for t in out["trace"]], out.get("model"), out["trace"]
        memory = out.get("from_memory") or []
    with core.LOCK:
        personas.add_message(s["key"], "user", q)
        personas.add_message(s["key"], "assistant", answer, tools, model, memory=memory)
    return {"messages": personas.conversation(s["key"]), "answer": answer, "trace": trace, "from_memory": memory,
            "about": s["name"]}


@app.get("/api/personas/{pid}/chat")
def persona_chat_history(pid: str):
    """The ongoing conversation about this patient, stored in its own graph, so every browser sees it. A new chat
    starts with a few questions already answered from the graph."""
    _persona(pid)
    s = _subject(pid)
    return {"messages": chat.history(s), "about": s["name"]}


@app.post("/api/personas/{pid}/chat")
def persona_chat(pid: str, body: ChatBody, v: Viewer = Depends(access.viewer)):
    """Ask about this patient only."""
    _persona(pid)
    return _chat_reply(_subject(pid), body, v)


@app.get("/api/families/{pair_id}/chat")
def family_chat_history(pair_id: str):
    """The conversation about one family (any family in the pool), started from the graph like a patient's."""
    s = _subject(pair_id)
    return {"messages": chat.history(s), "about": s["name"]}


@app.post("/api/families/{pair_id}/chat")
def family_chat(pair_id: str, body: ChatBody, v: Viewer = Depends(access.viewer)):
    """Ask about this family only."""
    return _chat_reply(_subject(pair_id), body, v)


@app.post("/api/personas/{pid}/reset")
def persona_reset(pid: str):
    """Replay this patient's journey from the six months on file."""
    if not personas.get(pid):
        raise HTTPException(404, f"no demo patient {pid!r}")
    lock = _journey_lock(pid)
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "Someone else is moving this journey right now; try Replay again in a moment.")
    try:
        with core.LOCK:
            return personas.reset(pid)
    finally:
        lock.release()


@app.get("/api/family/{pair_id}")
def family(pair_id: str, lang: str = "en"):
    r = core.family_status(pair_id, lang)
    if "error" in r:
        raise HTTPException(404, r["error"])
    return r


@app.get("/api/hospital/{code}")
def hospital(code: str):
    """One hospital's private view: its own pairs, and the loops it could make on its own."""
    code = code.upper()
    if code not in {h["code"] for h in config.hospitals()["hospitals"]}:
        raise HTTPException(404, f"no hospital {code} in the exchange")
    g = config.hospital_graph(code)
    pairs = db.raw("MATCH (p:Pair)-[:PATIENT]->(r:Person) OPTIONAL MATCH (p)-[:NEEDS_DOC]->(d:Document {status: 'missing'}) "
                   "RETURN p.pair_id AS pair_id, coalesce(p.organ, 'kidney') AS organ, r.name AS patient, p.published AS published, "
                   "count(d) AS missing_docs "
                   "ORDER BY pair_id", graph=g)
    ids = [p["pair_id"] for p in pairs]
    with db.track() as tr:
        rows = db.run("Q04_two_way_loops", {"ids": ids, "organ": None}) + db.run("Q05_three_way_loops", {"ids": ids, "organ": None})
    alone = [r for r in rows if set(r["pairs"]) <= set(ids)]
    return {"code": code, "pairs": pairs, "loops_alone": len(alone), "queries": tr.ran}


@app.get("/api/events")
def events(since: int = 0):
    return db.run("Q18_events_since", {"since": since})


@app.get("/api/queries")
def queries():
    return db.all_queries()


@app.get("/api/sim")
def sim():
    p = config.DATA / "generated" / "sim_results.json"
    if not p.exists():
        return {"ready": False}
    return {"ready": True, **json.loads(p.read_text(encoding="utf-8"))}


@app.get("/api/concurrency")
def concurrency():
    """The measured concurrency test (swapnet/sim/concurrency.py): many agents writing while the matcher reads."""
    p = config.DATA / "generated" / "concurrency.json"
    if not p.exists():
        return {"ready": False}
    return {"ready": True, **json.loads(p.read_text(encoding="utf-8"))}


@app.get("/api/loadtest")
def loadtest():
    """The measured load test through the API (loadtest/, Artillery): many visitors reading and writing at once."""
    p = config.DATA / "generated" / "loadtest.json"
    if not p.exists():
        return {"ready": False}
    return {"ready": True, **json.loads(p.read_text(encoding="utf-8"))}


@app.get("/api/graph/overview")
def graph_overview():
    """What lives in the graphs right now, and which named queries have been running against them."""
    graphs = []
    for g in sorted(db.graphs()):
        if g != config.EXCHANGE and not g.startswith(("hosp_", "mem_", "chat_")):
            continue
        nodes = db.raw("MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY n DESC", graph=g)
        rels = db.raw("MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY n DESC", graph=g)
        graphs.append({"name": g, "nodes": nodes, "relationships": rels,
                       "node_total": sum(r["n"] for r in nodes), "rel_total": sum(r["n"] for r in rels)})
    stats: dict[str, dict] = {}
    for e in db.LOG:
        s = stats.setdefault(e["query"], {"runs": 0, "ms": []})
        s["runs"] += 1
        s["ms"].append(e["ms"])
    queries = []
    for name, text in db.all_queries().items():
        first = next((l.strip("/ ").strip() for l in text.splitlines() if l.strip().startswith("//")), "")
        s = stats.get(name)
        ms = sorted(s["ms"]) if s else []
        queries.append({"name": name, "about": first, "runs": s["runs"] if s else 0,
                        "p50_ms": ms[len(ms) // 2] if ms else None,
                        "p95_ms": ms[min(len(ms) - 1, int(len(ms) * 0.95))] if ms else None})
    return {"graphs": graphs, "queries": queries, "recent": list(db.LOG)[-40:][::-1], "tools": _mcp_tools()}


def _mcp_tools() -> list[dict]:
    """The MCP tools agents can choose from, read from the server module without starting it."""
    import ast
    src = Path(__file__).resolve().parents[1] / "mcp" / "server.py"
    out = []
    for node in ast.parse(src.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef) and any("tool" in ast.unparse(d) for d in node.decorator_list):
            doc = " ".join((ast.get_docstring(node) or "").split())
            doc = doc.split(". ")[0].rstrip(".") + "."
            out.append({"name": node.name, "about": doc})
    return out
