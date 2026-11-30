"""FastAPI surface. `uvicorn orbit.api:app` runs ORBIT against the in-process simulator."""
from pathlib import Path
from contextlib import asynccontextmanager

import json
import os
import hmac
from statistics import mean, median

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool

from simulator.sim import Sim
from .agents import detect, metrics_agent
from .auth import AuthStore, COOKIE, CSRF_HEADER, InvalidCredentials, LoginRateLimited, User, csrf_token
from .graph import Orbit
from .laya import make_laya
from .store import Store


class NewIncident(BaseModel):
    service: str
    reason: str = "manual"


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: StrictBool
    action_id: str = Field(pattern=r"^A[1-9][0-9]*$", max_length=32)


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=1024)


class Inject(BaseModel):
    name: str
    service: str = "orders"
    delay: float = 0.0


class Advance(BaseModel):
    seconds: float


ROOT = Path(__file__).resolve().parent.parent
HEALTH_METRICS = ["error_rate", "p95_latency", "cpu", "memory", "db_pool", "cache_hit", "dep_error_rate"]


_SIM_EVAL = {}


def _sim_eval():
    """Run the 12 simulator scenarios once per process (about 2s) and cache the per-scenario results."""
    if not _SIM_EVAL:
        from evaluation.run import run_one, summarize
        from evaluation.scenarios import SCENARIOS
        rs = [run_one(sc) for sc in SCENARIOS]
        _SIM_EVAL.update(summary=summarize(rs), scenarios=rs)
    return _SIM_EVAL


def create_app(orbit=None, auth=None):
    """ORBIT_TARGET=sim (default, in-process simulator, in-memory store) or real (docker stack; needs it up)."""
    owns_orbit = orbit is None
    owns_auth = auth is None
    auth = auth if auth is not None else AuthStore.from_env()
    if orbit is None:
        data = ROOT / "data"
        data.mkdir(exist_ok=True)
        if os.environ.get("ORBIT_TARGET") == "real":
            from .real import RealTarget
            target = RealTarget()
            store = Store(str(data / "orbit_real.db"), data / "audit_real.jsonl")
        else:
            target = Sim()
            target.wait(1200)  # healthy history so baselines exist
            store = Store()    # ponytail: incidents on the simulator are demo state; in-memory so a restart is a clean slate
        orbit = Orbit(target, store, laya=make_laya(os.environ.get("ORBIT_LAYA", "heuristic")))
    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            if owns_orbit:
                orbit.close()
            if owns_auth:
                auth.close()

    app = FastAPI(title="ORBIT", description="Observe. Reason. Act. Verify.", lifespan=lifespan)
    origins = [value.strip() for value in os.environ.get("ORBIT_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8000,http://127.0.0.1:8000").split(",") if value.strip()]
    if not origins or "*" in origins:
        raise ValueError("ORBIT_ALLOWED_ORIGINS must contain explicit trusted origins")
    secure_cookie = os.environ.get("ORBIT_COOKIE_SECURE", "0") == "1"
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type", CSRF_HEADER])

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    store, sim = orbit.store, orbit.target
    is_sim = isinstance(sim, Sim)

    def check_origin(request):
        if request.headers.get("origin") is not None and request.headers["origin"] not in origins:
            raise HTTPException(403, "Untrusted request origin")

    def current_user(request: Request):
        try:
            return auth.authenticate(request.cookies.get(COOKIE))
        except InvalidCredentials:
            raise HTTPException(401, "Sign in required")

    def require(permission):
        def allowed(request: Request, user: User = Depends(current_user)):
            if permission not in user.permissions:
                raise HTTPException(403, f"{permission.capitalize()} permission required")
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                check_origin(request)
                supplied = request.headers.get(CSRF_HEADER, "")
                expected = csrf_token(request.cookies[COOKIE])
                if not hmac.compare_digest(supplied.encode(), expected.encode()):
                    raise HTTPException(403, "Invalid CSRF token")
            return user
        return allowed

    read, operate, approval_access = require("read"), require("operate"), require("approve")
    router = APIRouter(dependencies=[Depends(read)])
    app.state.current_user = current_user

    def session(user, token):
        return dict(user=user.public(), csrf_token=csrf_token(token))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path == "/api/auth/login":
            return JSONResponse(status_code=422, content={"detail": "Invalid sign-in request"})
        return await request_validation_exception_handler(request, exc)

    @app.post("/api/auth/login")
    def login(b: Login, request: Request, response: Response):
        check_origin(request)
        try:
            token, user = auth.login(b.username, b.password.get_secret_value(), request.client.host if request.client else "unknown")
        except InvalidCredentials:
            raise HTTPException(401, "Invalid username or password")
        except LoginRateLimited:
            raise HTTPException(429, "Too many sign-in attempts; try again in a minute", headers={"Retry-After": "60"})
        old = request.cookies.get(COOKIE)
        if old:
            auth.logout(old)
        response.set_cookie(COOKIE, token, max_age=auth.session_ttl, httponly=True, secure=secure_cookie, samesite="strict", path="/api")
        response.headers["Cache-Control"] = "no-store"
        return session(user, token)

    @app.get("/api/auth/me")
    def me(request: Request, response: Response, user: User = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        return session(user, request.cookies[COOKIE])

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, user: User = Depends(read)):
        auth.logout(request.cookies[COOKIE])
        response.delete_cookie(COOKIE, path="/api", secure=secure_cookie, httponly=True, samesite="strict")
        response.headers["Cache-Control"] = "no-store"
        return dict(ok=True)

    def inc(id):
        i = store.get(id)
        if not i:
            raise HTTPException(404, "incident not found")
        return i

    # ponytail: investigations run inline (ms against the simulator); move to a worker/queue for real telemetry latency
    @router.post("/api/incidents", dependencies=[Depends(operate)])
    def create(b: NewIncident):
        return orbit.open_incident(b.service, dict(reason=b.reason))

    @router.get("/api/incidents")
    def list_():
        return store.list()

    @router.get("/api/incidents/{id}")
    def get(id: str):
        return inc(id)

    @router.post("/api/incidents/{id}/investigate", dependencies=[Depends(operate)])
    @router.post("/api/incidents/{id}/resume", dependencies=[Depends(operate)])
    def investigate(id: str):
        inc(id)
        try:
            return orbit.investigate(id)
        except ValueError as e:
            raise HTTPException(409, str(e))

    @router.get("/api/incidents/{id}/investigation")
    def investigation(id: str):
        i = inc(id)
        return dict(timeline=i["timeline"], evidence=i["evidence"], rca=i["rca"])

    @router.get("/api/incidents/{id}/hypotheses")
    def hypotheses(id: str):
        return inc(id)["hypotheses"]

    @router.get("/api/incidents/{id}/remediation")
    def remediation(id: str):
        return inc(id)["actions"]

    @router.post("/api/incidents/{id}/remediation/approve")
    def approve(id: str, b: Approval, user: User = Depends(approval_access)):
        inc(id)
        try:
            return orbit.approve(id, user.username, b.approved, actor_role=user.role, action_id=b.action_id)
        except ValueError as e:
            raise HTTPException(409, str(e))

    @router.get("/api/incidents/{id}/recovery")
    def recovery(id: str):
        return inc(id)["recovery"]

    @router.post("/api/detect", dependencies=[Depends(operate)])
    def detect_():
        hit = detect(sim)
        if not hit:
            return dict(detected=False)
        open_ = [i for i in store.list() if i["service"] == hit[0] and i["status"] not in ("CLOSED", "ESCALATED")]
        i = open_[0] if open_ else orbit.investigate(orbit.open_incident(hit[0], dict(reason=hit[1]))["id"])
        return dict(detected=True, incident=i)

    @router.get("/api/audit/verify")
    def audit():
        return dict(chain_ok=store.audit_ok(), events=len(store.audit_log))

    @router.get("/api/mode")
    def mode():
        return dict(target="sim" if is_sim else "real", now=sim.now(), decision_engine=getattr(orbit.laya, "engine", "laya-heuristic"))

    @router.get("/api/stats")
    def stats():
        inc = store.list()
        done = [i for i in inc if i["status"] == "CLOSED"]
        mttr = [i["mttr_s"] for i in done if i.get("mttr_s")]
        return dict(total=len(inc), open=sum(i["status"] not in ("CLOSED", "ESCALATED") for i in inc),
                    awaiting_approval=sum(i["status"] == "AWAITING_APPROVAL" for i in inc),
                    recovered=len(done), escalated=sum(i["status"] == "ESCALATED" for i in inc),
                    recovery_rate=len(done) / len(inc) if inc else None,
                    automation_rate=sum(not i["approvals"] for i in done) / len(done) if done else None,   # recovered with no human approval
                    mttr_mean_s=mean(mttr) if mttr else None, mttr_median_s=median(mttr) if mttr else None)

    @router.get("/api/health")
    def health():
        m = sim.metrics()
        anoms = {(a["service"], a["metric"]): a for a in metrics_agent(sim)}
        out = []
        for svc in sim.services:
            vals = {k[1]: v for k, v in m.items() if k[0] == svc and (k[1] in HEALTH_METRICS or k[1] == "redis_up")}
            bad = [k[1] for k in anoms if k[0] == svc]
            out.append(dict(service=svc, status="degraded" if bad else "healthy", anomalous=bad, metrics=vals))
        return out

    @router.get("/api/changes")
    def changes():
        return sorted(sim.changes(), key=lambda c: -c["t"])[:10]

    @router.get("/api/incidents/{id}/metrics")
    def inc_metrics(id: str):
        """Time series (last 20 min, <=120 points) for the incident's anomalous metrics, with their baselines."""
        i = inc(id)
        keys = {(a["service"], a["metric"]): a["baseline"] for a in i.get("anomalies") or []}
        keys.update({(i["service"], k): None for k in ("error_rate", "p95_latency")} if not keys else {})
        hist = [(t, m) for t, m in sim.history() if t >= sim.now() - 1200]
        step = max(1, len(hist) // 120)
        series = {f"{s}.{m}": [[t, mm[(s, m)]] for t, mm in hist[::step] if (s, m) in mm] for s, m in keys}
        return dict(series=series, baselines={f"{s}.{m}": b for (s, m), b in keys.items()}, started_at=i["started_at"], resolved_at=i.get("resolved_at"))

    @router.get("/api/incidents/{id}/audit")
    def inc_audit(id: str):
        inc(id)
        rows = [json.loads(l)["event"] for l in store.audit_log]
        return [r for r in rows if r.get("incident_id") == id]

    @router.get("/api/evaluation")
    def evaluation():
        reports = ROOT / "evaluation" / "reports"
        load = lambda f: [json.loads(l) for l in (reports / f).read_text().splitlines() if l.strip()] if (reports / f).exists() else []
        return dict(real=load("orbit_real_runs.jsonl"), human=load("human_baseline.jsonl"), sim=_sim_eval())

    # simulator controls (dev only; real targets don't expose these)
    def need_sim():
        if not is_sim:
            raise HTTPException(400, "simulator controls are only available with ORBIT_TARGET=sim")

    @router.post("/api/sim/inject", dependencies=[Depends(operate)])
    def sim_inject(b: Inject):
        need_sim()
        sim.inject(b.name, b.service, b.delay)
        return dict(ok=True)

    @router.post("/api/sim/advance", dependencies=[Depends(operate)])
    def sim_advance(b: Advance):
        need_sim()
        sim.wait(b.seconds)
        return dict(now=sim.now())

    @router.get("/api/sim/metrics")
    def sim_metrics():
        return {f"{s}.{m}": round(v, 3) for (s, m), v in sim.metrics().items()}

    app.include_router(router)
    return app


app = create_app()
