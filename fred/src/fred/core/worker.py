"""Worker synchrone (D2) : démarrage, boucle de réclamation, battement de cœur du bail."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import psycopg

from .. import causal, journal, skills
from ..contracts import CycleOutcome, LLMClient
from ..db import connect
from ..errors import LeaseLost
from ..policy.budget import BudgetGuard
from ..policy.engine import PolicyEngine
from ..settings import Config
from ..delegation import MultiAgentOrchestrator
from ..memory import experiences
from ..sandbox import runner as sandboxes
from ..tools import channel as channels
from ..tools import sandbox as sandbox_tool
from ..tools import web as webs
from ..tools.registry import ToolEnv, ToolRegistry
from . import approvals, continuity, cycle, tasks
from .context import ContextBuilder


@dataclass
class Runtime:
    cfg: Config
    conn: psycopg.Connection          # connexion du worker, rôle fred_worker
    dsn: str
    llm: LLMClient                    # modèle principal
    worker_id: str
    env: ToolEnv
    registry: ToolRegistry
    policy: PolicyEngine
    budget: BudgetGuard
    context: ContextBuilder
    lease_lost: threading.Event
    delegation: MultiAgentOrchestrator
    llms: dict[str, LLMClient] = field(default_factory=dict)   # adaptateur par clé de modèle (§6.7)

    def client(self, model_key: str) -> LLMClient | None:
        return self.llm if model_key == "main" else self.llms.get(model_key)

    @classmethod
    def create(cls, cfg: Config, llm: LLMClient, dsn: str | None = None, worker_id: str | None = None,
               channel: Any = None, sandbox: Any = None, web: Any = None, skill_sandbox: Any = None,
               fallback: dict[str, LLMClient] | None = None) -> Runtime:
        dsn = dsn or cfg.db.worker_dsn
        conn = connect(dsn)
        env = ToolEnv(conn=conn, cfg=cfg, channel=channel or channels.from_config(cfg),
                      sandbox=sandbox if sandbox is not None else sandboxes.from_config(cfg),
                      skill_sandbox=skill_sandbox or sandbox or sandboxes.from_config(cfg, strict=True),
                      web=web if web is not None else webs.from_config(cfg))
        registry = ToolRegistry(env)
        worker_id = worker_id or f"worker-{os.getpid()}-{uuid4().hex[:6]}"
        policy, budget = PolicyEngine(cfg), BudgetGuard()
        env.delegation = MultiAgentOrchestrator(conn, cfg, registry, policy, budget, worker_id)
        return cls(cfg=cfg, conn=conn, dsn=dsn, llm=llm, worker_id=worker_id,
                   env=env, registry=registry, policy=policy, budget=budget, delegation=env.delegation,
                   context=ContextBuilder(cfg, registry), lease_lost=threading.Event(),
                   llms=dict(fallback or {}))

    def close(self) -> None:
        self.conn.close()


def beat(conn: psycopg.Connection, worker_id: str, state: str) -> None:
    """Battement de cœur observé par le superviseur (§2.5, SV-05) ; sans effet si la table manque."""
    try:
        conn.execute(
            """INSERT INTO worker_heartbeats (worker_id, pid, release, state, ts) VALUES (%s, %s, %s, %s, now())
               ON CONFLICT (worker_id) DO UPDATE SET pid = EXCLUDED.pid, release = EXCLUDED.release,
                                                     state = EXCLUDED.state, ts = now()""",
            (worker_id, os.getpid(), os.environ.get("FRED_RELEASE"), state))
    except psycopg.errors.UndefinedTable:
        pass


class Heartbeat(threading.Thread):
    """Renouvelle le bail toutes les lease/3 secondes, appels LLM compris, sur sa propre connexion (§5.3).

    Bat aussi pour le superviseur pendant un cycle : un programme ou une expérience dure plus que son délai de
    surveillance (120 s). Au-delà de la durée la plus longue d'un cycle normal, il se tait : le processus est figé."""
    BEAT_S = 20.0

    def __init__(self, rt: Runtime, task_id: UUID, lease_s: float):
        super().__init__(daemon=True, name=f"heartbeat-{task_id}")
        self.rt, self.task_id, self.lease_s = rt, task_id, lease_s
        self._stop_event = threading.Event()
        # temps d'un cycle, puis le dernier outil lancé juste avant sa fin, démarrages compris, et la vérification
        self.longest = (float(rt.cfg.limits.get("max_cycle_seconds", 300)) + 300
                        + max(float(rt.cfg.section("sandbox").get("max_timeout_seconds", 300)),
                              float(rt.cfg.section("causal").get("max_total_seconds", 240)),
                              2 * float(rt.cfg.section("skills").get("max_total_seconds", 240))))

    def run(self) -> None:
        try:
            started = time.monotonic()
            with connect(self.rt.dsn) as conn:
                while not self._stop_event.wait(min(self.lease_s / 3, self.BEAT_S)):
                    if time.monotonic() - started < self.longest:
                        beat(conn, self.rt.worker_id, "running")
                    if not tasks.heartbeat(conn, self.task_id, self.rt.worker_id, self.lease_s):
                        self.rt.lease_lost.set()
                        return
        except psycopg.Error:
            self.rt.lease_lost.set()

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=5)


class Worker:
    def __init__(self, rt: Runtime):
        self.rt = rt
        self.cycles_run = 0

    def bootstrap(self) -> list[str]:
        """Étapes déterministes de `fred run` (§6.1) : aucun appel LLM."""
        conn, out = self.rt.conn, []
        recovered = tasks.recover_expired_leases(conn, self.rt.budget)
        if recovered:
            out.append(f"{len(recovered)} tâche(s) reprise(s) après crash")
        if tasks.ensure_open_review(conn):
            out.append("revue ouverte créée")
        if tasks.ensure_first_start(conn):
            out.append("premier démarrage planifié")
        journal.emit(conn, "worker_started", {"worker_id": self.rt.worker_id})
        return out

    def beat(self, state: str) -> None:
        beat(self.rt.conn, self.rt.worker_id, state)

    def step(self) -> str:
        """Un tour de boucle : 'paused', 'tripped', 'idle', 'deferred' ou 'cycle'."""
        rt, conn = self.rt, self.rt.conn
        mode = cycle.runtime_mode(conn)
        self.beat(mode)
        if mode != "running":
            return "paused"                      # la pause ne déclenche aucun cycle du raisonneur
        if cycle.tripped(conn):
            return "tripped"
        tasks.recover_expired_leases(conn, rt.budget)
        sandbox_tool.recover(conn, rt.cfg)       # programmes interrompus avec leur cycle
        causal.recover(conn, rt.cfg)             # expériences interrompues de même
        skills.recover(conn)                     # essais et usages de compétences
        tasks.ensure_open_review(conn)
        approvals.wake_decided(conn)             # décisions du propriétaire ou demandes expirées
        rt.delegation.sweep()                    # mandats échus, annulés ou orphelins (phase 5)
        experiences.sweep(conn)                  # tâches terminées sans expérience (crash, annulation)
        now = conn.execute("SELECT now() AS t").fetchone()["t"]
        continuity.respond(conn, rt.cfg, continuity.observe(conn, rt.cfg), now)
        lease_s = float(rt.cfg.limits.get("lease_seconds", 300))
        task = tasks.claim_next(conn, rt.worker_id, lease_s)
        if not task:
            return "idle"
        rt.lease_lost.clear()
        hb = Heartbeat(rt, task["id"], lease_s)
        hb.start()
        try:
            outcome = cycle.run_cycle(rt, task)
        except LeaseLost:
            journal.emit(conn, "lease_lost", {"task_id": task["id"]}, task_id=task["id"],
                         root_task_id=task["root_id"])
            outcome = CycleOutcome.ERROR
        finally:
            hb.stop()
        if outcome is None:
            return "deferred"
        self.cycles_run += 1
        return "cycle"

    def seconds_until_next(self) -> float:
        poll, wait = float(self.rt.cfg.scheduler.get("idle_poll_seconds", 5)), tasks.seconds_until_next(self.rt.conn)
        return poll if wait is None else max(0.0, min(poll, wait))

    def run(self, max_cycles: int | None = None, until_idle: bool = False,
            max_seconds: float | None = None, log: Any = None, stop: threading.Event | None = None) -> int:
        """Boucle du worker ; `stop` (interface web) arrête proprement entre deux cycles, jamais au milieu."""
        start = time.monotonic()
        while True:
            if stop is not None and stop.is_set():
                break
            state = self.step()
            if log and state != "idle":
                log(state)
            if max_cycles is not None and self.cycles_run >= max_cycles:
                break
            if max_seconds is not None and time.monotonic() - start > max_seconds:
                break
            if state in ("idle", "paused", "tripped"):
                if until_idle:
                    break
                delay = (self.seconds_until_next() if state == "idle" else
                         float(self.rt.cfg.scheduler.get("idle_poll_seconds", 5)))
                if stop is not None:
                    stop.wait(delay)
                else:
                    time.sleep(delay)
        return self.cycles_run
