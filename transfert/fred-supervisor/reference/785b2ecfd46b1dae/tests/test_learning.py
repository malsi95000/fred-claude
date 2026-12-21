"""Apprentissage (phase 4, §8.3–8.4) : une procédure ou une leçon n'est validée qu'après des applications
déclarées AVANT d'agir et réussies avec une preuve constatée par le noyau, dans au moins deux tâches racines.
Le LLM ne peut ni affirmer une réussite, ni promouvoir un souvenir sans ces preuves ; faits et hypothèses
restent validés par le propriétaire seul."""

from __future__ import annotations

import json

import psycopg
import pytest

from fred import learning, owner
from fred.db import jsonb, set_actor
from fred.inference.fake import call, respond

from conftest import make_goal, make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))


def procedure(admin, kind: str = "procedure", status: str = "candidate", content: str | None = None):
    return admin.execute(
        """INSERT INTO memory_records (kind, status, content, provenance, author_depth, source_refs)
           VALUES (%s, %s, %s, 'fred', 0, ARRAY['event:test']) RETURNING id""",
        (kind, status, content or "Écrire le résultat dans out/ puis clôturer la tâche.")).fetchone()["id"]


def goal_with_artifact(admin, path: str):
    goal = make_goal(admin)
    admin.execute("UPDATE goals SET criteria = %s WHERE id = %s",
                  (jsonb([{"type": "artifact_exists", "path": path}]), goal))
    return goal


def apply_and_succeed(make_rt, admin, memory_id, path: str):
    """Une tâche racine applique la procédure, produit l'artefact attendu (critère constaté) et se clôt."""
    task = make_step(admin, goal_id=goal_with_artifact(admin, path))
    rt = make_rt([respond(call("apply_procedure", memory_id=f"memory:{memory_id}",   # référence du rappel
                               expected=f"le fichier {path} existe"),
                          call("write_file", path=path, content="résultat"),
                          call("complete_task", summary="fait")), FINISH, FINISH])
    step(rt)
    return task


def running_task(admin):
    task = make_step(admin)
    admin.execute("UPDATE tasks SET state = 'running' WHERE id = %s", (task,))
    return task


def declare(worker_conn, memory_id, task, expected: str = "le contrôle passe"):
    with worker_conn.transaction():
        set_actor(worker_conn, task, 0)
        return worker_conn.execute("SELECT memory_declare_use(%s, %s, %s) AS id",
                                   (memory_id, task, expected)).fetchone()["id"]


def end_task(admin, task, state: str):
    admin.execute("UPDATE tasks SET state = %s WHERE id = %s", (state, task))


def evidence(admin, task, kind: str = "check_passed"):
    cyc = admin.execute("INSERT INTO cycles (task_id, ended_at, outcome) VALUES (%s, now(), 'progress') RETURNING id",
                        (task,)).fetchone()["id"]
    admin.execute("""INSERT INTO progress_evidence (task_id, cycle_id, kind, fingerprint, ref)
                     VALUES (%s, %s, %s, %s, 'test')""", (task, cyc, kind, f"fp:{cyc}"))


# ---------------------------------------------------------------------------
# Parcours réel : outil apply_procedure, critère constaté par le noyau, promotion à la fin du cycle
# ---------------------------------------------------------------------------

def test_procedure_is_validated_after_two_verified_successes_in_two_root_tasks(make_rt, admin):
    proc = procedure(admin)
    t1 = apply_and_succeed(make_rt, admin, proc, "out/premier.txt")
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (t1,)) == "succeeded"
    use = admin.execute("SELECT outcome, evidence_ref, expected FROM memory_uses WHERE task_id = %s", (t1,)).fetchone()
    assert use["outcome"] == "success" and use["evidence_ref"].startswith("evidence:")
    assert one(admin, "SELECT status FROM memory_records WHERE id = %s", (proc,)) == "candidate"   # une seule

    apply_and_succeed(make_rt, admin, proc, "out/second.txt")
    rec = admin.execute("SELECT status, source_refs FROM memory_records WHERE id = %s", (proc,)).fetchone()
    assert rec["status"] == "validated" and "uses:2/2" in rec["source_refs"]
    ev = admin.execute("SELECT actor, payload FROM events WHERE kind = 'memory_promoted'").fetchone()
    assert ev["actor"] == "kernel" and ev["payload"]["stats"]["success_roots"] == 2


def test_a_claimed_success_without_kernel_evidence_proves_nothing(make_rt, admin, worker_conn):
    proc = procedure(admin)
    for _ in range(3):                                   # trois tâches « réussies » sans aucune preuve vérifiée
        task = make_step(admin)
        rt = make_rt([respond(call("apply_procedure", memory_id=str(proc), expected="tout fonctionne"),
                              call("complete_task", summary="J'ai appliqué la procédure, c'est parfait.")),
                      FINISH, FINISH])
        step(rt)
        assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) == "succeeded"
    assert [r["outcome"] for r in admin.execute("SELECT outcome FROM memory_uses")] == ["inconclusive"] * 3
    assert one(admin, "SELECT status FROM memory_records WHERE id = %s", (proc,)) == "candidate"
    with pytest.raises(psycopg.errors.RaiseException, match="preuves insuffisantes"):
        with worker_conn.transaction():                  # le LLM (rôle worker) ne force pas la promotion
            set_actor(worker_conn, None, 0)
            worker_conn.execute("SELECT memory_set_status(%s, 'validated', 'je le jure', NULL)", (proc,))


def test_two_successes_in_the_same_root_task_are_not_enough(admin, worker_conn):
    proc = procedure(admin)
    root = running_task(admin)
    child = admin.execute("""INSERT INTO tasks (goal_id, parent_id, kind, title, profile, state, priority, payload)
                             SELECT goal_id, id, 'step', 'sous-tâche', 'development', 'running', 50, '{}'
                             FROM tasks WHERE id = %s RETURNING id""", (root,)).fetchone()["id"]
    for task in (root, child):
        declare(worker_conn, proc, task)
        evidence(admin, task)
        end_task(admin, task, "succeeded")
    assert learning.resolve_and_promote(worker_conn) == {"validated": [], "refuted": []}
    assert learning.stats(admin, proc) == {"successes": 2, "success_roots": 1, "failures": 0, "recent_failures": 0}
    assert one(admin, "SELECT status FROM memory_records WHERE id = %s", (proc,)) == "candidate"


def test_failures_weigh_against_promotion_and_refute_a_validated_procedure(admin, worker_conn):
    proc = procedure(admin)

    def apply(state: str) -> None:
        task = running_task(admin)
        declare(worker_conn, proc, task)
        if state == "succeeded":
            evidence(admin, task, "criterion_met")
        end_task(admin, task, state)

    for state in ("succeeded", "failed", "failed", "succeeded"):    # 2 réussites, 2 échecs : il en faut 2 × plus
        apply(state)
    assert learning.resolve_and_promote(worker_conn)["validated"] == []
    assert learning.stats(admin, proc)["failures"] == 2
    apply("succeeded")
    apply("succeeded")
    assert learning.resolve_and_promote(worker_conn)["validated"] == [str(proc)]      # 4 réussites, 2 échecs

    apply("failed")
    assert learning.resolve_and_promote(worker_conn)["refuted"] == []              # un seul échec récent
    apply("cancelled")                                  # deux échecs parmi les trois dernières applications
    assert learning.resolve_and_promote(worker_conn)["refuted"] == [str(proc)]
    rec = admin.execute("SELECT status, valid_to FROM memory_records WHERE id = %s", (proc,)).fetchone()
    assert rec["status"] == "refuted" and rec["valid_to"] is not None
    assert one(admin, "SELECT count(*) FROM events WHERE kind = 'memory_refuted'") == 1


def test_evidence_recorded_before_the_declaration_does_not_count(admin, worker_conn):
    proc = procedure(admin)
    task = running_task(admin)
    evidence(admin, task)                                # preuve antérieure : la prédiction vient trop tard
    declare(worker_conn, proc, task)
    end_task(admin, task, "succeeded")
    learning.resolve_and_promote(worker_conn)
    assert one(admin, "SELECT outcome FROM memory_uses WHERE task_id = %s", (task,)) == "inconclusive"


def test_only_a_running_task_declares_and_only_an_active_procedure_or_lesson_applies(admin, worker_conn, make_rt):
    proc, fact = procedure(admin), procedure(admin, kind="fact", content="Le serveur répond en 2 s.")
    ready = make_step(admin)                             # tâche pas encore commencée
    with pytest.raises(psycopg.errors.RaiseException, match="tâche en cours"):
        declare(worker_conn, proc, ready)
    task = running_task(admin)
    with pytest.raises(psycopg.errors.RaiseException, match="procédure ou une leçon"):
        declare(worker_conn, fact, task)
    first = declare(worker_conn, proc, task)
    assert declare(worker_conn, proc, task, "autre chose") == first               # une déclaration par tâche
    with pytest.raises(psycopg.errors.InsufficientPrivilege):                     # pas d'écriture directe
        worker_conn.execute("UPDATE memory_uses SET outcome = 'success'")

    make_step(admin)                                     # par l'outil : refus propre, rendu au LLM
    rt = make_rt([respond(call("apply_procedure", memory_id=str(fact), expected="ça marche")), FINISH])
    step(rt)
    res = admin.execute("SELECT state, result_ref FROM tool_executions WHERE tool = 'apply_procedure'").fetchone()
    assert res["state"] == "failed" and "procédure ou une leçon" in json.loads(res["result_ref"])["message"]


def test_a_candidate_from_another_root_subtask_stays_invisible(admin, worker_conn):
    root = running_task(admin)
    child = admin.execute("""INSERT INTO tasks (goal_id, parent_id, kind, title, profile, state, priority, payload)
                             SELECT goal_id, id, 'step', 'sous-tâche', 'development', 'running', 50, '{}'
                             FROM tasks WHERE id = %s RETURNING id""", (root,)).fetchone()["id"]
    depth = 1                                            # auteur : un sous-agent (mandat) sous `root`
    proc = admin.execute(
        """INSERT INTO memory_records (kind, status, content, provenance, author_task_id, author_root_task_id,
                                       author_depth, source_refs)
           VALUES ('procedure', 'candidate', 'procédure d''une sous-tâche', 'fred', %s, %s, %s, ARRAY['event:x'])
           RETURNING id""", (child, root, depth)).fetchone()["id"]
    other = running_task(admin)
    with pytest.raises(psycopg.errors.RaiseException, match="introuvable"):
        declare(worker_conn, proc, other)


def test_facts_and_hypotheses_are_validated_by_the_owner_only(admin, worker_conn):
    fact = procedure(admin, kind="fact", content="Le relecteur répond le lundi.")
    hyp = procedure(admin, kind="hypothesis", content="Le relecteur préfère le matin.")
    for rec in (fact, hyp):
        with pytest.raises(psycopg.errors.RaiseException, match="réservée au propriétaire"):
            with worker_conn.transaction():
                set_actor(worker_conn, None, 0)
                worker_conn.execute("SELECT memory_set_status(%s, 'validated', 'sûr', NULL)", (rec,))
    owner.validate_memory(admin, str(fact)[:8], "vérifié au téléphone")
    assert one(admin, "SELECT status FROM memory_records WHERE id = %s", (fact,)) == "validated"


def test_procedures_in_trial_lists_candidates_with_their_record(admin, worker_conn):
    proc = procedure(admin)
    task = running_task(admin)
    declare(worker_conn, proc, task)
    evidence(admin, task)
    end_task(admin, task, "succeeded")
    learning.resolve_and_promote(worker_conn)
    trial = learning.procedures_in_trial(admin)
    assert trial[0]["id"] == proc and trial[0]["successes"] == 1
