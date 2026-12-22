"""Ligne de commande `fred` (§6.1). Les commandes du propriétaire utilisent le rôle fred_admin ;
`fred run` utilise le rôle fred_worker."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from . import bootstrap, devdb, journal, owner
from .db import connect, dumps
from .economics import balance, stages
from .economics import snapshot as snap
from .settings import Config, fmt_eur, load_config



def _admin(cfg: Config):
    return connect(cfg.db.admin_dsn)


def _print_rows(rows: list[dict[str, Any]], cols: list[str]) -> None:
    if not rows:
        print("  (aucun)")
        return
    for r in rows:
        print("  " + " | ".join(str(r.get(c, "")) for c in cols))


def _owner(action: Any, *args: Any) -> Any:
    """Exécute une action du propriétaire ; une demande impossible devient un message d'erreur."""
    try:
        return action(*args)
    except owner.OwnerError as exc:
        raise SystemExit(str(exc)) from None


def cmd_db(cfg: Config, args: argparse.Namespace) -> None:
    if args.action == "init":
        print(devdb.init(cfg))
    elif args.action == "start":
        print(devdb.start(cfg))
    elif args.action == "stop":
        print(devdb.stop())
    else:
        running, text = devdb.status()
        print(text)


def cmd_init(cfg: Config, args: argparse.Namespace) -> None:
    for m in bootstrap.init(cfg, reset=args.reset):
        print(" -", m)


def cmd_run(cfg: Config, args: argparse.Namespace) -> None:
    from .core.worker import Runtime, Worker
    from .inference.fake import fake_clients
    if cfg.section("inference").get("gateway_url"):          # phase 4 : tout appel passe par le superviseur
        from .inference.gateway import clients
        llm, fallback = clients(cfg)
    elif cfg.model().get("provider") != "fake":
        raise SystemExit("Seul le LLM simulé est branché (D6 pour un vrai fournisseur).")
    else:
        llm, fallback = fake_clients(cfg, demo=args.fake == "demo")
    rt = Runtime.create(cfg, llm, fallback=fallback)
    worker = Worker(rt)
    for m in worker.bootstrap():
        print(" -", m)
    print(f"Worker {rt.worker_id} démarré (LLM simulé : {args.fake}). Ctrl+C pour arrêter.")
    try:
        n = worker.run(max_cycles=1 if args.once else args.max_cycles, until_idle=args.until_idle,
                       max_seconds=args.max_seconds, log=lambda s: print(f"   {s}"))
    except KeyboardInterrupt:
        n = worker.cycles_run
        print("\nArrêt demandé.")
    finally:
        rt.close()
    print(f"{n} cycle(s) exécuté(s).")


def cmd_status(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        mode = conn.execute("SELECT mode, reason, changed_at FROM runtime_control").fetchone()
        print(f"État : {mode['mode']}" + (f" ({mode['reason']})" if mode and mode["reason"] else ""))
        trips = conn.execute("SELECT reason, tripped_at FROM safety_trips WHERE cleared_at IS NULL").fetchall()
        if trips:
            print("Disjoncteurs ouverts :")
            _print_rows(trips, ["tripped_at", "reason"])
        print("Tâches :")
        _print_rows(conn.execute("""SELECT kind, state, count(*) AS n FROM tasks GROUP BY 1, 2 ORDER BY 1, 2""")
                    .fetchall(), ["kind", "state", "n"])
        review = conn.execute("""SELECT run_after FROM tasks WHERE kind = 'review'
                                 AND state IN ('ready', 'running', 'retry_wait')""").fetchone()
        print(f"Prochaine revue : {review['run_after']:%Y-%m-%d %H:%M}" if review else "Prochaine revue : aucune")
        print("Objectifs (hors permanents) :")
        _print_rows(conn.execute("""SELECT goal_domain, kind, status, title FROM goals WHERE NOT permanent
                                    ORDER BY created_at DESC LIMIT 15""").fetchall(),
                    ["goal_domain", "kind", "status", "title"])
        s = snap.compute(conn, cfg)
        print("Finances :", snap.render(s))
        if s.by_objective:
            print("  Dépense du mois par objectif : " +
                  ", ".join(f"{k} {fmt_eur(v.micros)}" for k, v in sorted(s.by_objective.items())))
        h = journal.head(conn)
        bad = journal.verify_chain(conn)
        anchors = journal.check_anchors(conn)
        if h:
            print(f"Journal : {h['seq']} événements, tête {h['hash'][:16]}… — chaîne "
                  f"{'cohérente' if not bad else 'INCOHÉRENTE aux événements ' + str(bad[:10])}"
                  + ("" if not anchors else f" — ANCRES NON CONFORMES : {anchors}"))
        signals = conn.execute("""SELECT ts, payload FROM events WHERE kind = 'continuity_signal'
                                  ORDER BY seq DESC LIMIT 5""").fetchall()
        if signals:
            print("Signaux de continuité récents :")
            for sgn in signals:
                print(f"  {sgn['ts']:%Y-%m-%d %H:%M} {sgn['payload'].get('signal')} : "
                      f"{sgn['payload'].get('description')}")
        pending = conn.execute(
            """SELECT count(*) AS n FROM approval_requests r JOIN tool_executions x ON x.id = r.tool_execution_id
               WHERE x.state = 'waiting_approval' AND r.expires_at > now()
                 AND NOT EXISTS (SELECT 1 FROM approval_decisions d WHERE d.request_id = r.id)""").fetchone()["n"]
        perms = conn.execute("""SELECT count(*) AS n FROM permission_requests r WHERE NOT EXISTS
                                (SELECT 1 FROM permission_request_decisions d WHERE d.request_id = r.id)""").fetchone()["n"]
        unknown = conn.execute("SELECT count(*) AS n FROM tool_executions WHERE state = 'unknown' "
                               "AND resolution IS NULL").fetchone()["n"]
        print(f"À décider : {pending} approbation(s) (fred approvals), {perms} demande(s) de permission "
              f"(fred permission-requests), {unknown} issue(s) inconnue(s) (fred unknown)")
        blocked = stages.blocked_goals(conn)
        if blocked:
            print("Objectifs bloqués (tranche épuisée, réévaluation en revue) :")
            for b in blocked:
                st = b["stage"] or {}
                print(f"  {b['title']} — tranche v{st.get('version')} : {st.get('spent')} sur {st.get('stage_max')}")
        bal = balance.report(conn, cfg)
        print(f"Répartition sur {bal['window_days']} jours : " +
              ", ".join(f"{d} {bal['spend'][d]} ({bal['shares'][d]:.0%})" for d in balance.DOMAINS)
              + (f" — à justifier : {'; '.join(bal['flags'])}" if bal["flags"] else ""))
        unread = conn.execute("SELECT count(*) AS n FROM outbox WHERE read_at IS NULL").fetchone()["n"]
        print(f"Messages non lus : {unread} (fred outbox)")


def cmd_pause(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        _owner(owner.pause, conn, args.reason)
    print("Fred est en pause. Aucune nouvelle tâche ne sera réclamée.")


def cmd_resume(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        owner.resume(conn)
    print("Fred reprend.")


def cmd_journal(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        if args.verify:
            bad = journal.verify_chain(conn)
            anchors = journal.check_anchors(conn)
            print("Chaîne cohérente." if not bad else f"Chaîne incohérente aux événements : {bad}")
            print("Ancres conformes." if not anchors else f"Ancres non conformes : {anchors}")
            return
        rows = conn.execute("""SELECT seq, ts, actor, kind, payload FROM events ORDER BY seq DESC LIMIT %s""",
                            (args.tail,)).fetchall()
        for r in reversed(rows):
            print(f"{r['seq']:>6} {r['ts']:%m-%d %H:%M:%S} {r['actor']:<6} {r['kind']:<24} {dumps(r['payload'])[:120]}")


def cmd_anchor(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        h = owner.anchor(conn, args.to)
    if not h:
        print("Journal vide.")
        return
    print(f"Ancre enregistrée : événement {h['seq']}, empreinte {h['hash']}")
    print("Copiez cette ligne hors de cette machine (sauvegarde, dépôt distant) : elle permet de détecter "
          "une réécriture complète du journal.")


def cmd_outbox(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        rows = list(reversed(owner.outbox(conn)))
        for r in rows:
            print(f"{r['created_at']:%Y-%m-%d %H:%M} [{r['kind']}] {r['body']}")
        if not rows:
            print("Aucun message non lu.")
        if args.read and rows:
            print(f"{owner.mark_read(conn)} message(s) marqué(s) comme lu(s).")


def cmd_grant(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        gid = _owner(owner.grant, conn, args.capability, args.evidence, args.request)
    print(f"Permission accordée : {args.capability} ({gid})")


def cmd_refuse_permission(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        _owner(owner.refuse_permission, conn, args.request_id, args.comment)
    print("Demande de permission refusée ; une demande comparable reste bloquée pendant la carence.")


def cmd_permission_requests(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        rows = owner.permission_requests(conn, limit=20)
        if not rows:
            print("Aucune demande de permission.")
        for r in rows:
            print(f"{str(r['id'])[:8]} {r['created_at']:%Y-%m-%d %H:%M} {r['capability']} "
                  f"[{r['decision'] or 'en attente'}]\n    {r['justification'][:300]}"
                  + (f"\n    sources : {', '.join(r['source_refs'])}" if r["source_refs"] else ""))
        print("Accorder : fred grant CAPACITÉ --evidence TEXTE --request ID ; refuser : fred refuse-permission ID")


def cmd_approvals(cfg: Config, args: argparse.Namespace) -> None:
    """Le propriétaire voit les arguments RÉELS de l'exécution liés à l'empreinte, pas seulement le texte de Fred."""
    with _admin(cfg) as conn:
        rows = owner.pending_approvals(conn)
        if not rows:
            print("Aucune approbation en attente.")
        for r in rows:
            print(f"{str(r['id'])[:8]} {r['tool']} — tâche « {r['task_title']} » — expire {r['expires_at']:%Y-%m-%d %H:%M}")
            print(f"    arguments exacts : {dumps(r['arguments'])}")
            print(f"    motif de Fred : {r['proposal'][:300]}")
            print(f"    empreinte {r['action_hash'][:16]}… {'conforme' if r['hash_ok'] else 'NON CONFORME'}")
        print("Décider : fred approve ID [--comment TEXTE] ou fred refuse ID [--comment TEXTE]")


def _decide(cfg: Config, request_prefix: str, decision: str, comment: str | None) -> None:
    with _admin(cfg) as conn:
        _owner(owner.decide_approval, conn, request_prefix, decision, comment)
    print("Décision enregistrée : " + ("approuvée (usage unique, exécutée au prochain cycle de la tâche)."
                                       if decision == "approved" else "refusée (carence pour les demandes comparables)."))


def cmd_approve(cfg: Config, args: argparse.Namespace) -> None:
    _decide(cfg, args.request_id, "approved", args.comment)


def cmd_refuse(cfg: Config, args: argparse.Namespace) -> None:
    _decide(cfg, args.request_id, "refused", args.comment)


def cmd_unknown(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        rows = owner.unknown_executions(conn)
        if not rows:
            print("Aucune issue inconnue à trancher.")
        for r in rows:
            print(f"{str(r['id'])[:8]} {r['created_at']:%Y-%m-%d %H:%M} {r['tool']} — tâche « {r['task_title']} »\n"
                  f"    arguments : {dumps(r['arguments'])[:400]}\n    clé d'idempotence : {r['idempotency_key']}")
        print("Vérifiez l'effet réel, puis : fred resolve ID --outcome succeeded|failed --note TEXTE")


def cmd_resolve(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        _owner(owner.resolve_unknown, conn, args.execution_id, args.outcome, args.note)
    print("Issue enregistrée. Fred la verra dans le contexte de la tâche.")


def cmd_memory(cfg: Config, args: argparse.Namespace) -> None:
    from .memory import recall as memory_recall
    with _admin(cfg) as conn:
        if args.action == "recall":
            res = memory_recall.recall(conn, cfg, " ".join(args.text), profile=args.profile)
            print(memory_recall.render(res) or "Aucun souvenir pertinent.")
            return
        if args.action == "trial":
            from . import learning
            rows = learning.procedures_in_trial(conn, limit=30)
            if not rows:
                print("Aucune procédure ni leçon à l'essai.")
            for r in rows:
                print(f"{str(r['id'])[:8]} {r['kind']:<10} {r['successes']} réussite(s) vérifiée(s) dans "
                      f"{r['success_roots']} tâche(s) racine(s), {r['failures']} échec(s) — {r['content'][:90]}")
            print("Validation automatique : 2 réussites vérifiées dans 2 tâches racines, et 2 × plus de réussites "
                  "que d'échecs.")
            return
        if args.action == "validate":
            if not args.text or not args.evidence:
                raise SystemExit("Usage : fred memory validate ID --evidence TEXTE")
            _owner(owner.validate_memory, conn, args.text[0], args.evidence)
            print("Souvenir validé par le propriétaire.")
            return
        rows = conn.execute("""SELECT id, kind, status, provenance, content, source_refs, contradicts, created_at
                               FROM memory_records ORDER BY created_at DESC LIMIT 30""").fetchall()
        if not rows:
            print("Mémoire vide.")
        for r in rows:
            extra = f" ⚠ contredit {len(r['contradicts'])} souvenir(s)" if r["contradicts"] else ""
            print(f"{str(r['id'])[:8]} {r['kind']:<10} {r['status']:<9} {r['content'][:110]}{extra}"
                  + (f"\n    sources : {', '.join(r['source_refs'])}" if r["source_refs"] else ""))


def cmd_eval(cfg: Config, args: argparse.Namespace) -> None:
    from pathlib import Path

    from .learning import memory_eval
    if cfg.model().get("provider") != "fake":
        raise SystemExit("Mesure prévue avec le LLM simulé tant que D6 est ouverte.")
    print("Mesure avec et sans mémoire : deux bases jetables, mêmes cas…")
    r = memory_eval.evaluate(cfg, keep=args.keep, out=Path(args.out) if args.out else None)
    print(f"Règle écrite avant la mesure : {r['rule']}")
    for label, key in (("Avec la mémoire", "with_memory"), ("Sans la mémoire", "without_memory")):
        a = r[key]
        per = fmt_eur(a["cost_per_success_eur_micros"]) if a["cost_per_success_eur_micros"] is not None else "—"
        print(f"  {label:<16} {a['verified_successes']}/{a['cases']} réussites vérifiées, {a['llm_calls']} appels, "
              f"{fmt_eur(a['cost_eur_micros'])} au total, {per} par réussite")
    print(f"Verdict : {'gain mesuré' if r['gain'] else 'pas de gain mesuré'}.")
    print(f"⚠ {r['warning']}")
    print(f"Rapport : {r['path']}")


def cmd_experiences(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        rows = conn.execute("""SELECT id, outcome, summary, observed, created_at FROM experiences
                               ORDER BY created_at DESC LIMIT 20""").fetchall()
        if not rows:
            print("Aucune expérience.")
        for r in rows:
            print(f"{str(r['id'])[:8]} {r['created_at']:%Y-%m-%d %H:%M} [{r['outcome']}] {r['summary']}\n"
                  f"    observé : {r['observed'][:200]}")


def cmd_mandates(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        view = _owner(owner.delegation_view, conn, cfg)
    labels = {"active": "actif", "succeeded": "réussi", "failed": "échoué", "timeout": "échéance dépassée",
              "budget_exhausted": "budget épuisé"}
    if not view["mandates"]:
        print("Aucun mandat : Fred n'a encore rien délégué.")
    for m in view["mandates"]:
        cost = f"{(m['cost_eur_micros'] or 0) / 1e6:.4f} € sur {m['budget_eur_micros'] / 1e6:.2f} €"
        print(f"{str(m['id'])[:8]} {m['created_at']:%Y-%m-%d %H:%M} [{labels[m['status']]}] {m['objective'][:100]}\n"
              f"    pour « {m['parent_title'][:60]} » — {m['profile']}, {m['llm_calls']} appel(s), {cost}"
              + (", a lu du contenu externe" if m["untrusted_content"] else "")
              + (f"\n    capacités refusées : {', '.join(m['refused_capabilities'])}" if m["refused_capabilities"] else "")
              + (f"\n    motif : {m['reason']}" if m["reason"] and m["status"] != "succeeded" else ""))
    if view["roots_today"]:
        print("Coût du jour par tâche racine, mandats compris :")
        for r in view["roots_today"]:
            print(f"    {r['spent'] / 1e6:.4f} €  {r['title'][:70]}" + (f" ({r['mandates']} mandat(s))" if r["mandates"] else ""))


def cmd_causes(cfg: Config, args: argparse.Namespace) -> None:
    from . import causal
    with _admin(cfg) as conn:
        view = _owner(owner.causal_view, conn)
    if not view["problems"]:
        print("Aucune cause recherchée pour l'instant.")
    verdict = {"supported": "ÉTABLIE", "refuted": "écartée", None: "hypothèse"}
    state = {"running": "en cours", "conclusive": "concluante", "undecided": "rien de départagé",
             "inconclusive": "mesure inutilisable", "aborted": "abandonnée"}
    for p in view["problems"]:
        print(f"{str(p['id'])[:8]} {p['created_at']:%Y-%m-%d %H:%M} [{causal.STATUS_FR[p['status']]}] {p['statement'][:150]}\n"
              f"    pour « {p['task'][:60]} »" + (", écrit après une lecture externe" if p["untrusted"] else ""))
        for h in p["hypotheses"]:
            print(f"    {h['label']} [{verdict[h['verdict']]}] {h['cause'][:120]}" + (f" — {h['reason']}" if h["reason"] else ""))
        for e in p["experiments"]:
            print(f"    expérience {str(e['id'])[:8]} [{state[e['status']]}]"
                  + (f" {e['reason']}" if e["reason"] else "") + f" — {' '.join(e['argv'])[:80]}, {e['replays']} répétitions"
                  + (", après une lecture externe" if e["untrusted"] else ""))
            for a in e["arms"]:
                said = ", ".join(f"{k} : {causal.OUTCOME_FR[v]}" for k, v in sorted((a["predictions"] or {}).items()))
                name = f"variante {a['arm']} ({a['factor'][:60]}, {a['path']})" if a["arm"] else "témoin"
                print(f"      {name} : {causal.OUTCOME_FR[a['observed']]}" + (f" — prédit : {said}" if said else "")
                      + (f" ; état déjà vu avant la panne ({a['seen'][:20]})" if a["seen"] else ""))
        if (more := sum(p["tried"].values()) - len(p["experiments"])) > 0:
            print(f"    et {more} autre(s) expérience(s) plus ancienne(s)")


def cmd_skills(cfg: Config, args: argparse.Namespace) -> None:
    from . import skills
    with _admin(cfg) as conn:
        if args.action != "list":
            how = {"suspend": "suspended", "retire": "retired"}[args.action]
            _owner(owner.end_skill, conn, args.name or "", how, args.reason)
            print(f"Compétence {args.name} {'suspendue' if how == 'suspended' else 'retirée'}.")
            return
        view = _owner(owner.skills_view, conn)
    if not view["versions"]:
        print("Aucune compétence pour l'instant.")
    for v in view["versions"]:
        state = "en service" if v["active"] else ENDED_FR.get(v["ended"]) or skills.STATE_FR[v["state"]]
        print(f"{str(v['id'])[:8]} {v['name']} v{v['number']} [{state}] {skills.shown(v['description'])[:150]}\n    pour « {skills.shown(v['task'])[:60]} », {v['builds'] or 0} essai(s)"
              + (f", dernier : {skills.BUILD_FR[v['build_status']]}" if v["build_status"] else "")
              + (f" ; superviseur : {v['verdict']}" if v["verdict"] else "") + (f" ; {v['uses']} utilisation(s), {v['failures']} échec(s)" if v["uses"] else "")
              + (", écrit après une lecture externe" if v["untrusted"] else ""))
        if why := (v["end_reason"] if v["ended"] else v["build_reason"] if v["state"] in ("draft", "abandoned") else None):
            print(f"    motif : {skills.shown(why)}")
    if i := view["isolation"]:
        print(f"Isolement prouvé le {i['created_at']:%Y-%m-%d %H:%M} : {skills.LEVEL_FR[i['level']]}"
              + (f" — tentatives réussies : {', '.join(i['escaped'])}" if i["escaped"] else f", {len(i['attempts'])} tentatives d'évasion bloquées"))


ENDED_FR = {"replaced": "remplacée", "suspended": "suspendue", "retired": "retirée"}


def cmd_health(cfg: Config, args: argparse.Namespace) -> None:
    from .core import health
    with _admin(cfg) as conn:
        results = health.check(conn)
    marks = {"ok": "OK ", "avertissement": "AVERT.", "échec": "ÉCHEC"}
    for r in results:
        print(f"  [{marks[r['level']]:<6}] {r['name']}" + (f" — {r['detail']}" if r["detail"] and not r["ok"] else ""))
    failed = [r for r in results if r["level"] == "échec"]
    print("Santé : " + ("conforme." if not failed else f"{len(failed)} invariant(s) violé(s)."))
    if failed:
        raise SystemExit(1)


def cmd_revoke(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        _owner(owner.revoke, conn, str(args.grant_id), args.reason)
    print("Permission révoquée.")


def cmd_clear_trip(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        n = owner.clear_trips(conn)
    print(f"{n} disjoncteur(s) réarmé(s).")


def cmd_goals(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        _print_rows(conn.execute("""SELECT goal_domain, kind, status, permanent, title FROM goals
                                    ORDER BY permanent DESC, created_at""").fetchall(),
                    ["goal_domain", "kind", "status", "permanent", "title"])


def cmd_tasks(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        _print_rows(conn.execute("""SELECT kind, state, run_after, needs_review, title FROM tasks
                                    ORDER BY created_at DESC LIMIT 30""").fetchall(),
                    ["kind", "state", "run_after", "needs_review", "title"])


def cmd_goal(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        if args.action == "add":
            res = _owner(owner.add_goal, conn, cfg, " ".join(args.text), args.rationale, args.check, args.artifact,
                         args.priority)
            crit = ", ".join(c.get("check") or c.get("path") for c in res["criteria"]) or "aucun"
            print(f"Objectif {str(res['goal_id'])[:8]} actif (critères vérifiés par le noyau : {crit}). "
                  f"Tâche de planification {str(res['task_id'])[:8]} prête.")
        else:
            if not args.text or not args.reason:
                raise SystemExit("Usage : fred goal stop ID --reason TEXTE")
            _owner(owner.stop_goal, conn, args.text[0], args.reason)
            print("Objectif arrêté ; ses tâches ouvertes sont annulées.")


def cmd_url(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        if args.action == "add":
            if not args.url:
                raise SystemExit("Usage : fred url add URL [--note TEXTE]")
            print(f"Adresse autorisée à la lecture : {_owner(owner.add_url, conn, args.url, args.note)}")
        elif args.action == "remove":
            _owner(owner.remove_url, conn, args.url or "")
            print("Adresse retirée.")
        else:
            _print_rows(owner.owner_urls(conn), ["url", "note", "added_at"])


def cmd_invoice(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        if args.action == "add":
            missing = [n for n in ("provider", "start", "end", "amount", "reference", "evidence")
                       if getattr(args, n) is None]
            if missing:
                raise SystemExit("Usage : fred invoice add --provider P --start AAAA-MM-JJ --end AAAA-MM-JJ "
                                 "--amount 12.34 [--currency EUR] --reference REF --evidence TEXTE")
            _owner(owner.add_invoice, conn, args.provider, args.start, args.end, args.amount, args.currency,
                   args.reference, args.evidence)
            print("Facture enregistrée.")
        rows = owner.reconcile(conn, cfg)
        if not rows:
            print("Aucune facture.")
        for r in rows:
            mark = "ÉCART" if r["flagged"] else "ok"
            print(f"  [{mark:<5}] {r['provider']} {r['reference']} {r['period_start']}→{r['period_end']} : "
                  f"facturé {r['invoiced_micros'] / 1e6:.2f} {r['currency']}, enregistré "
                  f"{r['recorded_micros'] / 1e6:.2f}, écart {r['gap_micros'] / 1e6:+.2f}")


def cmd_sandbox(cfg: Config, args: argparse.Namespace) -> None:
    from .sandbox import runner as sandboxes
    up, why = sandboxes.from_config(cfg).available()
    print(f"Sandbox : {'disponible' if up else 'indisponible'} ({why})")
    with _admin(cfg) as conn:
        rows = conn.execute("""SELECT created_at, status, exit_code, duration_ms, check_name, argv, cwd
                               FROM sandbox_runs ORDER BY created_at DESC LIMIT 20""").fetchall()
    for r in rows:
        print(f"  {r['created_at']:%Y-%m-%d %H:%M:%S} {r['status']:<7} code={r['exit_code']} "
              f"{r['duration_ms']} ms {r['check_name'] or '-'} : {' '.join(r['argv'])} (dans {r['cwd']})")


def cmd_web_reads(cfg: Config, args: argparse.Namespace) -> None:
    with _admin(cfg) as conn:
        _print_rows(conn.execute("""SELECT created_at, kind, status, target, detail FROM web_reads
                                    ORDER BY created_at DESC LIMIT 30""").fetchall(),
                    ["created_at", "kind", "status", "target", "detail"])


def cmd_web(cfg: Config, args: argparse.Namespace) -> None:
    from .web.server import serve
    serve(cfg, port=args.port, open_browser=args.open)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fred", description="Fred — agent autonome, phases 1 à 6 (LLM simulé)")
    sub = p.add_subparsers(dest="command", required=True)
    d = sub.add_parser("db", help="serveur PostgreSQL local de développement")
    d.add_argument("action", choices=["init", "start", "stop", "status"])
    d.set_defaults(func=cmd_db)
    i = sub.add_parser("init", help="rôles, base, migrations et valeurs initiales (aussi pour mettre à jour)")
    i.add_argument("--reset", action="store_true", help="supprime et recrée la base (perte des données)")
    i.set_defaults(func=cmd_init)
    r = sub.add_parser("run", help="lance le worker")
    r.add_argument("--fake", choices=["demo", "idle"], default="demo", help="scénario du LLM simulé")
    r.add_argument("--once", action="store_true", help="un seul cycle")
    r.add_argument("--max-cycles", type=int)
    r.add_argument("--max-seconds", type=float)
    r.add_argument("--until-idle", action="store_true", help="s'arrête dès qu'aucune tâche n'est prête")
    r.set_defaults(func=cmd_run)
    sub.add_parser("status", help="état, tâches, finances, journal").set_defaults(func=cmd_status)
    wb = sub.add_parser("web", help="interface web locale du propriétaire (http://127.0.0.1:8770)")
    wb.add_argument("--port", type=int, default=8770)
    wb.add_argument("--open", action="store_true", help="ouvre le navigateur")
    wb.set_defaults(func=cmd_web)
    pa = sub.add_parser("pause", help="met Fred en pause")
    pa.add_argument("reason", nargs="?", default="pause demandée par le propriétaire")
    pa.set_defaults(func=cmd_pause)
    sub.add_parser("resume", help="lève la pause").set_defaults(func=cmd_resume)
    j = sub.add_parser("journal", help="affiche ou vérifie le journal chaîné")
    j.add_argument("--verify", action="store_true")
    j.add_argument("--tail", type=int, default=30)
    j.set_defaults(func=cmd_journal)
    a = sub.add_parser("anchor", help="enregistre l'empreinte de tête du journal")
    a.add_argument("--to", default="copie manuelle du propriétaire")
    a.set_defaults(func=cmd_anchor)
    o = sub.add_parser("outbox", help="messages de Fred au propriétaire")
    o.add_argument("--read", action="store_true", help="marquer comme lus")
    o.set_defaults(func=cmd_outbox)
    g = sub.add_parser("grant", help="accorde une permission")
    g.add_argument("capability", help="ex. effect:network_read ou tool:web_search")
    g.add_argument("--evidence", required=True, help="origine de la décision")
    g.add_argument("--request", help="identifiant de la demande de Fred satisfaite par cette permission")
    g.set_defaults(func=cmd_grant)
    sub.add_parser("permission-requests", help="demandes de permission de Fred").set_defaults(
        func=cmd_permission_requests)
    rp = sub.add_parser("refuse-permission", help="refuse une demande de permission")
    rp.add_argument("request_id")
    rp.add_argument("--comment")
    rp.set_defaults(func=cmd_refuse_permission)
    sub.add_parser("approvals", help="actions en attente d'approbation, avec leurs arguments exacts").set_defaults(
        func=cmd_approvals)
    ap = sub.add_parser("approve", help="approuve une action (usage unique)")
    ap.add_argument("request_id")
    ap.add_argument("--comment")
    ap.set_defaults(func=cmd_approve)
    rf = sub.add_parser("refuse", help="refuse une action")
    rf.add_argument("request_id")
    rf.add_argument("--comment")
    rf.set_defaults(func=cmd_refuse)
    sub.add_parser("unknown", help="exécutions à l'issue inconnue").set_defaults(func=cmd_unknown)
    rs = sub.add_parser("resolve", help="tranche une issue inconnue après vérification")
    rs.add_argument("execution_id")
    rs.add_argument("--outcome", required=True, choices=["succeeded", "failed"])
    rs.add_argument("--note", required=True)
    rs.set_defaults(func=cmd_resolve)
    m = sub.add_parser("memory", help="mémoire de Fred : list, trial, recall TEXTE, validate ID --evidence TEXTE")
    m.add_argument("action", choices=["list", "trial", "recall", "validate"])
    m.add_argument("text", nargs="*")
    m.add_argument("--profile", default="planning")
    m.add_argument("--evidence")
    m.set_defaults(func=cmd_memory)
    sub.add_parser("experiences", help="expériences enregistrées par le noyau").set_defaults(func=cmd_experiences)
    sub.add_parser("mandates", help="mandats confiés à des sous-agents, coûts par tâche racine").set_defaults(
        func=cmd_mandates)
    sub.add_parser("causes", help="causes recherchées, expériences et verdicts (phase 6)").set_defaults(func=cmd_causes)
    sk = sub.add_parser("skills", help="compétences écrites par Fred (phase 7) : list, suspend NOM, retire NOM")
    sk.add_argument("action", nargs="?", choices=["list", "suspend", "retire"], default="list")
    sk.add_argument("name", nargs="?")
    sk.add_argument("--reason")
    sk.set_defaults(func=cmd_skills)
    ev = sub.add_parser("eval", help="mesures de la phase 4 : memory (mêmes cas avec et sans mémoire)")
    ev.add_argument("what", choices=["memory"])
    ev.add_argument("--keep", action="store_true", help="garder les deux bases jetables pour les examiner")
    ev.add_argument("--out", help="fichier du rapport (défaut : var/reports/memory-eval-DATE.json)")
    ev.set_defaults(func=cmd_eval)
    sub.add_parser("health", help="contrôle des invariants (après un test de longue durée)").set_defaults(
        func=cmd_health)
    rv = sub.add_parser("revoke", help="révoque une permission")
    rv.add_argument("grant_id")
    rv.add_argument("--reason", required=True)
    rv.set_defaults(func=cmd_revoke)
    sub.add_parser("clear-trip", help="réarme les disjoncteurs").set_defaults(func=cmd_clear_trip)
    sub.add_parser("goals", help="liste des objectifs").set_defaults(func=cmd_goals)
    sub.add_parser("tasks", help="liste des tâches").set_defaults(func=cmd_tasks)
    go = sub.add_parser("goal", help="dépose (add TITRE) ou arrête (stop ID --reason) un objectif")
    go.add_argument("action", choices=["add", "stop"])
    go.add_argument("text", nargs="*")
    go.add_argument("--check", help="contrôle sandbox nommé qui doit réussir (critère vérifié par le noyau)")
    go.add_argument("--artifact", help="fichier de l'espace de travail qui doit exister (critère)")
    go.add_argument("--rationale")
    go.add_argument("--priority", type=int, default=70)
    go.add_argument("--reason")
    go.set_defaults(func=cmd_goal)
    u = sub.add_parser("url", help="adresses que Fred peut lire sans les avoir trouvées : list, add, remove")
    u.add_argument("action", choices=["list", "add", "remove"])
    u.add_argument("url", nargs="?")
    u.add_argument("--note")
    u.set_defaults(func=cmd_url)
    iv = sub.add_parser("invoice", help="factures des fournisseurs : list (avec rapprochement), add")
    iv.add_argument("action", choices=["list", "add"])
    iv.add_argument("--provider")
    iv.add_argument("--start")
    iv.add_argument("--end")
    iv.add_argument("--amount", type=float)
    iv.add_argument("--currency", default="EUR")
    iv.add_argument("--reference")
    iv.add_argument("--evidence")
    iv.set_defaults(func=cmd_invoice)
    sub.add_parser("sandbox", help="état de la sandbox et dernières exécutions").set_defaults(func=cmd_sandbox)
    sub.add_parser("web-reads", help="recherches et lectures web de Fred").set_defaults(func=cmd_web_reads)
    return p


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    args.func(load_config(), args)


if __name__ == "__main__":
    main()
