"""Mémoire (phase 2) : sources obligatoires, contradictions présentées ensemble (AT-11), rappel plein texte
sous budget de tokens (jeu de requêtes fixe), expériences construites par le noyau et leçons sourcées."""

from __future__ import annotations

import json

import pytest

from fred import journal
from fred.memory import experiences
from fred.memory import recall as memory_recall
from fred.inference.fake import call, respond

from conftest import make_step, one, step

FINISH = respond(call("finish_cycle", summary="fin"))


def remember(**kw) -> object:
    return respond(call("record_memory", **kw))


def result_of(admin, n: int = 0) -> dict:
    rows = admin.execute("SELECT state, result_ref FROM tool_executions WHERE tool = 'record_memory' "
                         "ORDER BY created_at").fetchall()
    r = rows[n]
    return {"state": r["state"], **json.loads(r["result_ref"] or "{}")}


def test_sourced_kinds_need_real_sources(make_rt, admin):
    ev = journal.emit_row(admin, "observation", {"note": "le relecteur a répondu"})["id"]
    rt = make_rt([
        remember(kind="fact", content="Le relecteur répond vite."),                                  # sans source
        remember(kind="lesson", content="Relancer après deux jours.",
                 source_refs=["event:00000000-0000-0000-0000-000000000000"]),                       # introuvable
        remember(kind="procedure", content="Écrire puis relire.", source_refs=["nimporte:quoi"]),  # mal formée
        remember(kind="hypothesis", content="Le relecteur préfère le matin."),                       # intuition
        remember(kind="fact", content="Le relecteur a répondu à la note.", source_refs=[f"event:{ev}"]),
        FINISH])
    make_step(rt.conn)
    step(rt)
    states = [result_of(admin, i)["state"] for i in range(5)]
    assert states == ["failed", "failed", "failed", "succeeded", "succeeded"]
    assert "source" in result_of(admin, 0)["message"]
    assert one(admin, "SELECT count(*) FROM memory_records") == 2
    assert one(admin, "SELECT source_refs FROM memory_records WHERE kind = 'fact'") == [f"event:{ev}"]


def test_at11_contradictions_shown_together_never_half(make_rt, admin, cfg):
    ev = journal.emit_row(admin, "observation", {"note": "calendrier"})["id"]
    rt = make_rt([remember(kind="fact", content="Le relecteur principal est disponible le lundi.",
                           source_refs=[f"event:{ev}"]), FINISH])
    make_step(rt.conn)
    step(rt)
    first = one(admin, "SELECT id FROM memory_records")
    rt2 = make_rt([remember(kind="fact", content="En hiver, le relecteur principal ne travaille jamais le lundi.",
                            source_refs=[f"event:{ev}"], contradicts=[str(first)]), FINISH])
    make_step(rt2.conn)
    step(rt2)
    second = one(admin, "SELECT id FROM memory_records WHERE id <> %s", (first,))
    res = memory_recall.recall(rt2.conn, cfg, "hiver")                # seule la seconde correspond à la requête
    refs = {i.ref: i for i in res.items}
    assert set(refs) == {f"memory:{first}", f"memory:{second}"}       # le partenaire est toujours présenté
    assert refs[f"memory:{second}"].conflict_with == [f"memory:{first}"]
    assert refs[f"memory:{first}"].conflict_with == [f"memory:{second}"]
    assert "Contredit" in memory_recall.render(res)
    one_only = max(i.tokens for i in res.items) + 1                    # place pour un seul des deux
    assert one_only < sum(i.tokens for i in res.items)
    tight = memory_recall.recall(rt2.conn, cfg, "hiver", token_budget=max(one_only, 50))
    assert tight.items == [] and tight.dropped == 2                   # jamais la moitié d'une contradiction


MEMORIES = [
    ("fact", "Le budget LLM mensuel est plafonné à cinq euros.", 70),
    ("fact", "Les tests PostgreSQL utilisent le port 5433 en local.", 50),
    ("lesson", "Écrire la note de cadrage avant de demander une relecture.", 60),
    ("hypothesis", "Les relecteurs répondent en général sous quarante-huit heures.", 40),
    ("procedure", "Pour publier une note : l'écrire, la faire relire, puis l'archiver.", 50),
]

RECALL_SET = [                                                         # requête -> premier souvenir attendu
    ("budget mensuel", 0),
    ("port PostgreSQL", 1),
    ("relecture de la note", 2),
    ("délai des relecteurs", 3),
    ("archiver une note", 4),
]


@pytest.fixture
def corpus(admin):
    ids = []
    for kind, content, importance in MEMORIES:
        ids.append(admin.execute(
            """INSERT INTO memory_records (kind, status, content, provenance, source_refs, importance)
               VALUES (%s, 'validated', %s, 'fred', ARRAY['owner:jeu de test'], %s) RETURNING id""",
            (kind, content, importance)).fetchone()["id"])
    return ids


@pytest.mark.parametrize("query,expected", RECALL_SET)
def test_fixed_recall_query_set(worker_conn, cfg, corpus, query, expected):
    res = memory_recall.recall(worker_conn, cfg, query, profile="planning")
    assert res.items, f"aucun résultat pour {query!r}"
    assert res.items[0].ref == f"memory:{corpus[expected]}"
    assert res.tokens <= res.budget


def test_recall_without_match_is_empty_and_budget_respected(worker_conn, cfg, corpus):
    assert memory_recall.recall(worker_conn, cfg, "astronomie galactique").items == []
    small = memory_recall.recall(worker_conn, cfg, "note relecture budget port relecteurs", token_budget=60)
    assert small.tokens <= small.budget == 60
    assert small.dropped >= 1


def test_exact_duplicates_grouped_with_all_refs(worker_conn, admin, cfg):
    ids = [admin.execute("""INSERT INTO memory_records (kind, status, content, provenance, source_refs)
                            VALUES ('fact', 'validated', 'Le serveur de test écoute sur 5433.', 'fred',
                                    ARRAY['owner:x']) RETURNING id""").fetchone()["id"] for _ in range(2)]
    res = memory_recall.recall(worker_conn, cfg, "serveur 5433")
    assert len(res.items) == 1
    assert {res.items[0].ref, *res.items[0].duplicates} == {f"memory:{i}" for i in ids}


def test_profiles_weigh_kinds_differently(cfg):
    planning, budget_p = memory_recall.profile_settings(cfg, "planning")
    research, budget_r = memory_recall.profile_settings(cfg, "research")
    assert planning["lesson"] > planning["hypothesis"] and research["fact"] > research["procedure"]
    assert budget_p == 600 and budget_r == 800


def test_experience_built_by_kernel_then_learned_in_review(make_rt, admin, cfg):
    rt = make_rt([respond(call("write_file", path="notes/a.md", content="# A\n",
                               expected_result="le fichier notes/a.md existe")),
                  respond(call("complete_task", summary="fait"), call("finish_cycle", summary="fin"))])
    task = rt.conn.execute(
        """INSERT INTO tasks (goal_id, kind, title, profile, state, priority, payload)
           SELECT id, 'step', 'Écrire la note A', 'development', 'ready', 80,
                  '{"instructions": "écrire", "acceptance_artifact": "notes/a.md"}'::jsonb
           FROM goals WHERE permanent AND goal_domain = 'project' RETURNING id""").fetchone()["id"]
    step(rt)
    assert one(admin, "SELECT state FROM tasks WHERE id = %s", (task,)) == "succeeded"
    exp = admin.execute("SELECT id, outcome, expected, observed, evidence_event_ids FROM experiences "
                        "WHERE task_id = %s", (task,)).fetchone()
    assert exp["outcome"] == "success"
    assert "write_file → le fichier notes/a.md existe" in exp["expected"]
    assert "write_file : succeeded" in exp["observed"] and exp["evidence_event_ids"]
    assert experiences.build(admin, task) is None                       # idempotent : une par tâche
    assert one(admin, "SELECT count(*) FROM experiences") == 1
    assert [e["id"] for e in experiences.to_learn(admin)] == [exp["id"]]
    found = memory_recall.recall(rt.conn, cfg, "note A", profile="reflection")
    assert f"experience:{exp['id']}" in found.refs
    rt2 = make_rt([remember(kind="lesson", content="Un contrôle d'acceptation simple suffit pour une note.",
                            source_refs=[f"experience:{exp['id']}"]), FINISH])
    make_step(rt2.conn)
    step(rt2)
    assert experiences.to_learn(admin) == []                            # la leçon cite l'expérience
