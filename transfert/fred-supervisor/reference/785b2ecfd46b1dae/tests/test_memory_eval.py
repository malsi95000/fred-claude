"""Mesure avec et sans mémoire (phase 4) : mêmes cas dans deux bases jetables ; la réussite est celle que le
noyau constate (critère d'objectif), pas la clôture déclarée par le modèle ; la règle est fixée d'avance."""

from __future__ import annotations

import json

from fred.db import connect
from fred.learning import memory_eval


def test_memory_eval_compares_both_arms_on_kernel_evidence(base_cfg, tmp_path):
    cfg, _ = base_cfg
    out = tmp_path / "rapport.json"
    r = memory_eval.evaluate(cfg, db_prefix="fred_test_memeval", out=out)
    w, wo = r["with_memory"], r["without_memory"]
    assert w["cases"] == wo["cases"] == len(memory_eval.CASES)
    assert w["verified_successes"] == len(memory_eval.CASES)
    assert all(p["procedure_uses"] == 1 for p in w["per_case"])            # déclarée avant d'agir
    assert all(p["procedure_uses"] == 0 for p in wo["per_case"])           # aucun rappel, aucune déclaration
    guessable = {c.key for c in memory_eval.CASES if c.guess == c.path}
    assert {p["case"] for p in wo["per_case"] if p["verified"]} == guessable
    # le modèle a « réussi » toutes ses tâches selon lui : la mesure ne le croit pas
    assert all(p["task_state"] == "succeeded" for p in wo["per_case"])
    assert w["llm_calls"] < wo["llm_calls"] and w["cost_per_success_eur_micros"] < wo["cost_per_success_eur_micros"]
    assert r["gain"] is True and "simulé" in r["warning"]
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["rule"] == memory_eval.RULE and saved["gain"] is True
    with connect(cfg.db.super_dsn()) as conn:                               # bases jetables supprimées
        assert conn.execute("SELECT count(*) AS n FROM pg_database WHERE datname LIKE 'fred_test_memeval%%'"
                            ).fetchone()["n"] == 0


def test_verdict_rule():
    def arm(rate, cps):
        return {"success_rate": rate, "cost_per_success_eur_micros": cps}
    assert memory_eval.verdict(arm(0.8, 50), arm(0.5, 10))         # plus de réussites
    assert not memory_eval.verdict(arm(0.4, 1), arm(0.5, 100))     # moins de réussites, même bon marché
    assert memory_eval.verdict(arm(0.5, 10), arm(0.5, 20))         # même taux, moins cher
    assert not memory_eval.verdict(arm(0.5, 20), arm(0.5, 20))     # rien de mieux
    assert not memory_eval.verdict(arm(0.0, None), arm(0.0, None))
