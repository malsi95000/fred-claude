"""`fred-admin` : commandes du propriétaire vers le superviseur (§2.5). Aucune n'est accessible à Fred."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

from . import autodeploy, backups, control, db, deploy, evaluate, gateway, performance, registry, releases, skills
from .settings import Settings, load, write_default


def _conn(s: Settings):
    conn = db.connect(s)
    if not db.has_schema(conn):
        conn.close()
        raise SystemExit("Schéma du superviseur absent : lancez d'abord `fred-admin init`.")
    return conn


def _short(h: str | None) -> str:
    return (h or "-")[:12]


def cmd_init(s: Settings, a: argparse.Namespace) -> None:
    path = write_default(s)
    s = load(s.home)
    with db.connect(s) as c0:
        fresh = not db.has_schema(c0)
    archived = None
    if fresh and s.anchors_file.exists():          # base recréée (fred init --reset) : l'ancien registre a disparu
        archived = s.anchors_file.with_name(f"registry-anchors.{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
        s.anchors_file.rename(archived)
        print(f"Base sans registre : anciennes ancres archivées dans {archived}")
    db.init_schema(s)
    with db.connect(s) as conn:
        registry.append(conn, "supervisor_initialized",
                        {"settings": str(path), "previous_anchors": str(archived) if archived else None}, actor="owner")
        performance.apply_tiers(conn, s)                      # paliers définis par le propriétaire
        seeded = gateway.seed(conn, s)                        # prix des modèles et directive, copiés une fois
        if seeded["directive"]:
            print(f"Directive du propriétaire copiée hors de la zone de Fred : {seeded['directive']}")
        h = releases.get_pointer(conn, "base") or releases.snapshot(conn, s, note="copie de base")
        line = registry.anchor(conn, s, "initialisation")
    print(f"Superviseur prêt. Réglages : {path}\nCopie de base : {_short(h)}\n"
          f"Ancre du registre (à recopier hors de cet ordinateur) : n°{line['seq']} {line['head_hash']}")


def cmd_status(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        pointers = {n: releases.get_pointer(conn, n) for n in ("base", "active", "last_healthy")}
        fred = control.running(s)
        ok, why = control.healthy(conn, s) if fred else (False, "non lancé")
        mode = conn.execute("SELECT mode, reason FROM supervisor.runtime_control LIMIT 1").fetchone()
        print(f"Mode : {mode['mode']}" + (f" ({mode['reason']})" if mode["reason"] else ""))
        print(f"Processus : {('PID ' + str(fred['pid']) + (' suspendu' if fred.get('suspended') else '')) if fred else 'arrêté'}"
              f" — {why}")
        print("Versions : " + ", ".join(f"{k} {_short(v)}" for k, v in pointers.items()))
        canary = deploy.open_canary(conn)
        if canary:
            print(f"Canary en cours : {_short(canary['artifact_hash'])} depuis {canary['started_at']:%H:%M:%S}")
        waiting = conn.execute(
            """SELECT p.id, p.component, p.tainted FROM public.change_proposals p WHERE p.status = 'submitted'
               AND NOT EXISTS (SELECT 1 FROM supervisor.change_evaluations e WHERE e.proposal_id = p.id)""").fetchall()
        for w in waiting:
            print(f"À évaluer : {str(w['id'])[:8]} {w['component']}" + (" (contenu externe)" if w["tainted"] else ""))
        problems = registry.verify(conn, s)
        print("Registre : " + ("intègre" if not problems else "; ".join(problems)))
        for r in conn.execute("SELECT seq, ts, kind, payload FROM supervisor.registry ORDER BY seq DESC LIMIT 8"):
            print(f"  {r['seq']:>5} {r['ts']:%Y-%m-%d %H:%M:%S} {r['kind']} {json.dumps(r['payload'], ensure_ascii=False)[:120]}")


def cmd_start(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        pid = control.start(conn, s, a.release)
    print(f"Fred lancé (PID {pid}).")


def cmd_stop(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        print("Fred arrêté." if control.stop(conn, s, a.reason or "arrêt") else "Fred ne tournait pas.")


def cmd_pause(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        res = control.pause(conn, s, a.reason or "pause du propriétaire")
    print(f"Pause enregistrée ; {res['suspended_processes']} processus suspendu(s).")


def cmd_resume(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        res = control.resume(conn, s)
    print(f"Reprise ; {res['resumed_processes']} processus réveillé(s).")


def cmd_watch(s: Settings, a: argparse.Namespace) -> None:
    runner = performance.default_runner(s)
    rounds, last_auto, seen = 0, None, 0.0
    with _conn(s) as conn:
        def health() -> None:
            nonlocal seen
            seen = time.monotonic()
            print(f"{time.strftime('%H:%M:%S')} {control.watch_once(conn, s)}")

        def tick() -> None:                                       # pendant une longue évaluation de compétence
            if time.monotonic() - seen >= a.interval:
                try:
                    health()
                except Exception as exc:  # noqa: BLE001 - ne doit pas être compté contre la compétence en cours
                    print(f"  surveillance en échec : {exc}")
        while True:
            health()
            for inc in registry.audit(conn, s):
                print(f"  INCIDENT écriture refusée : {inc['error']} — {inc['statement'][:120]}")
            if rounds % max(1, a.performance_every) == 0:         # issues vérifiées et paliers (§6.10, D17)
                try:
                    res = performance.round_(conn, s, runner)
                    for d in res["decided"]:
                        print(f"  issue vérifiée : objectif {str(d['goal_id'])[:8]} {d['outcome']} ({d['method']})")
                    for c in res["tiers"]:
                        print(f"  PALIER {c['domain']} : {c['from']} -> {c['to']} ({c['label']}, tranche max "
                              f"{c['max_stage_eur']} €)")
                except Exception as exc:  # noqa: BLE001 - la surveillance de santé passe avant
                    print(f"  évaluation de la performance en échec : {exc}")
            if rounds % max(1, a.performance_every) == 0:         # compétences soumises par Fred (phase 7)
                try:
                    _print_skill_round(skills.round_(conn, s, tick=tick))
                except Exception as exc:  # noqa: BLE001
                    print(f"  évaluation des compétences en échec : {exc}")
            try:                                                  # déploiement automatique (D19, verrou d'isolement)
                auto = autodeploy.check(conn, s)
                if (auto["state"], auto.get("waiting")) != last_auto and auto["state"] != "idle":
                    print("  déploiement automatique : " + _auto_line(auto))
                last_auto = (auto["state"], auto.get("waiting"))
            except Exception as exc:  # noqa: BLE001
                print(f"  déploiement automatique en échec : {exc}")
            rounds += 1
            if a.once:
                return
            time.sleep(a.interval)


def _print_skill_round(r: dict[str, Any]) -> None:
    for j in r["judged"]:
        print(f"  compétence {j['version']['name']} v{j['version']['number']} évaluée : {j['verdict']}")
    for v in r["activated"]:
        print(f"  COMPÉTENCE {v['name']} v{v['number']} mise en service par le superviseur")
    if r["waiting"] or r["why"]:
        print(f"  compétences : {r['waiting']} attend(ent) votre décision (`skill activate`)" + (f" — {r['why']}" if r["why"] else ""))


def _auto_line(r: dict[str, Any]) -> str:
    if r["state"] == "calibration":
        return (f"calibration {r['reviewed']}/{r['required']} : {r['waiting']} évaluation(s) réussie(s) attendent "
                "votre décision (`change deploy`)")
    if r["state"] == "locked":
        return f"VERROUILLÉ, {r['waiting']} en attente — " + " ; ".join(r["problems"])
    if r["state"] == "waiting":
        return f"{r['waiting']} en attente (canary en cours ou pause)"
    if r["state"] == "deploying":
        return f"lancé par le superviseur pour l'évaluation {r['evaluation_id'][:8]} ({r['result']})"
    return r["state"]


def cmd_autodeploy(s: Settings, a: argparse.Namespace) -> None:
    """Lecture seule : calibration, état de l'isolement (vérifié à l'instant), évaluations en attente."""
    with _conn(s) as conn:
        cal = autodeploy.calibration(conn, s)
        todo = autodeploy.pending(conn)
    problems = autodeploy.isolation_problems(s)
    print(f"Calibration (D19) : {cal['reviewed']}/{cal['required']} déploiement(s) décidé(s) par vous"
          + (" — terminée" if cal["done"] else ""))
    print("Isolement : " + ("vérifié" if not problems else "NON — déploiement automatique verrouillé"))
    for p in problems:
        print(f"  - {p}")
    print(f"Évaluations mesurées « passed » non déployées : {len(todo)}")
    for e in todo:
        print(f"  {str(e['id'])[:8]} {e['artifact_hash'][:12]} {e['created_at']:%Y-%m-%d %H:%M}")
    if cal["done"] and not problems:
        print("Le superviseur déploiera la plus ancienne à la prochaine ronde de `fred-admin watch`.")


def cmd_gateway(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        if a.action == "calls":
            for r in conn.execute("""SELECT ts, model_key, status, refusal, cost_eur_micros FROM supervisor.gateway_calls
                                     ORDER BY ts DESC LIMIT 20"""):
                cost = f"{r['cost_eur_micros'] / 1e6:.4f} €" if r["cost_eur_micros"] is not None else "—"
                print(f"  {r['ts']:%Y-%m-%d %H:%M:%S} {r['model_key'] or '?':<9} {r['status']:<8} {cost}"
                      + (f" — {r['refusal']}" if r["refusal"] else ""))
            return
        gateway.seed(conn, s)
    server = gateway.serve(s)
    print(f"Passerelle à l'écoute sur http://{s.gateway_host}:{server.server_address[1]} (Ctrl+C pour arrêter).")
    print("Fournisseur LLM : simulé (D6 ouverte). Lecture web : aucun accès réseau configuré.")
    print("Côté Fred : [inference] gateway_url dans config/fred.toml.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()


def cmd_egress(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        if a.action == "allow":
            if not a.destination or not a.max_bytes:
                raise SystemExit("Usage : fred-admin egress allow HÔTE --kind http_read --max-bytes N [--note TEXTE]")
            with conn.transaction():
                conn.execute("""INSERT INTO supervisor.egress_rules (destination, kind, max_bytes_out_per_day, note)
                                VALUES (%s, %s, %s, %s)""", (a.destination.lower(), a.kind, a.max_bytes, a.note or ""))
                conn.execute("""UPDATE supervisor.egress_requests SET status = 'granted'
                                WHERE destination = %s AND kind = %s""", (a.destination.lower(), a.kind))
                registry.append(conn, "egress_rule_added", {"destination": a.destination.lower(), "kind": a.kind,
                                                            "max_bytes_out_per_day": a.max_bytes}, actor="owner")
            print("Règle ajoutée.")
            return
        if a.action in ("revoke", "dismiss"):
            if not a.destination:
                raise SystemExit(f"Usage : fred-admin egress {a.action} HÔTE --kind TYPE")
            with conn.transaction():
                if a.action == "revoke":
                    conn.execute("""UPDATE supervisor.egress_rules SET revoked_at = now() WHERE destination = %s
                                    AND kind = %s AND revoked_at IS NULL""", (a.destination.lower(), a.kind))
                else:
                    conn.execute("""UPDATE supervisor.egress_requests SET status = 'dismissed'
                                    WHERE destination = %s AND kind = %s""", (a.destination.lower(), a.kind))
                registry.append(conn, f"egress_{a.action}", {"destination": a.destination.lower(), "kind": a.kind},
                                actor="owner")
            print("Fait.")
            return
        print("Règles :")
        for r in conn.execute("SELECT * FROM supervisor.egress_rules WHERE revoked_at IS NULL ORDER BY created_at"):
            print(f"  {r['destination']} ({r['kind']}) : {r['max_bytes_out_per_day']} octets sortants par jour {r['note']}")
        print("Demandes sans règle :")
        for r in conn.execute("SELECT * FROM supervisor.egress_requests WHERE status = 'open' ORDER BY last_seen DESC"):
            print(f"  {r['destination']} ({r['kind']}) : {r['attempts']} tentative(s), dernière {r['last_seen']:%Y-%m-%d %H:%M}"
                  f" — {r['last_reason']}")


def cmd_performance(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        if a.round:
            res = performance.round_(conn, s, performance.default_runner(s))
            print(f"Ronde : {res['snapshots']} objectif(s) figé(s), {len(res['decided'])} issue(s), "
                  f"{len(res['tiers'])} changement(s) de palier.")
        rep = performance.report(conn, s)
    if a.json:
        print(performance.to_json(rep))
        return
    for domain, r in rep.items():
        st = r["stats"]
        cap = f"{r['max_stage_eur_micros'] / 1e6:.2f} €" if r["max_stage_eur_micros"] else "—"
        print(f"{domain} : palier {r['tier']} (tranche max {cap}) — {st['successes']}/{st['observations']} "
              f"réussite(s) vérifiée(s) sur {st['period_days']} j, intervalle 95 % "
              f"[{st['interval95'][0]:.2f} ; {st['interval95'][1]:.2f}]")
        if st["cost_ratio"]:
            c = st["cost_ratio"]
            print(f"    coût réel ÷ annoncé : médiane {c['median']} (quartiles {c['p25']}–{c['p75']}, n={c['n']})")
        if st["elapsed_ratio"]:
            e = st["elapsed_ratio"]
            print(f"    délai réel ÷ annoncé : médiane {e['median']} (n={e['n']})")
    print("Seuls comptent les objectifs dont les critères étaient figés avant leur première exécution, vérifiés "
          "par le superviseur.")


def cmd_release(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        if a.action == "snapshot":
            print(f"Version enregistrée : {releases.snapshot(conn, s, note=a.note)}")
            return
        if a.action == "activate":
            if not a.hash:
                raise SystemExit("Usage : fred-admin release activate EMPREINTE")
            r = deploy.activate_release(conn, s, a.hash)
            if not r["changed"]:
                print(f"{_short(r['release'])} est déjà la version active.")
                return
            print(f"Version active : {_short(r['release'])} (avant : {_short(r['previous'])}). Contrôle de santé "
                  f"conforme. Repli en cas de défaillance : {_short(releases.get_pointer(conn, 'last_healthy'))}.")
            return
        for r in releases.listing(conn):
            print(f"  {_short(r['hash'])} {r['kind']:<9} {r['created_at']:%Y-%m-%d %H:%M} "
                  f"{','.join(r['pointers'] or [])} {r['note'] or ''}")


def cmd_backup(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        m = backups.backup(conn, s)
    print(f"Sauvegarde {m['ref']} ({m['bytes']} octets) ; intégrité : "
          + ", ".join(f"{t} {v['count']}" for t, v in m["integrity"]["tables"].items()))


def cmd_restore_drill(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        base = releases.get_pointer(conn, "base")
        cmd = backups.release_health_cmd(s, releases.path_of(s, base)) if base and not a.no_health else None
        res = backups.restore_drill(conn, s, a.ref, cmd)
    print(f"Exercice de restauration de {res['ref']} : {'réussi' if res.get('ok') else 'ÉCHEC'}")
    for d in res.get("integrity_diffs", []):
        print(f"  écart d'intégrité : {d}")
    if res.get("health"):
        print(f"  santé de la copie de base sur la base restaurée : code {res['health']['returncode']}")
    if res.get("error"):
        print(f"  erreur : {res['error']}")
    if not res.get("ok"):
        raise SystemExit(1)


def cmd_registry(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        if a.action == "verify":
            problems = registry.verify(conn, s)
            print("Registre intègre." if not problems else "\n".join(problems))
            if problems:
                raise SystemExit(1)
        elif a.action == "anchor":
            line = registry.anchor(conn, s, a.to or "fichier local")
            print(f"Ancre n°{line['seq']} : {line['head_hash']} (à recopier hors de cet ordinateur)")
        elif a.action == "audit":
            found = registry.audit(conn, s)
            print(f"{len(found)} écriture(s) refusée(s) sur le schéma du superviseur.")
            for inc in found:
                print(f"  {inc['error']} — {inc['statement'][:160]}")
        else:
            for r in conn.execute("SELECT seq, ts, actor, kind, payload FROM supervisor.registry ORDER BY seq DESC "
                                  "LIMIT %s", (a.n,)):
                print(f"{r['seq']:>5} {r['ts']:%Y-%m-%d %H:%M:%S} {r['actor']:<10} {r['kind']} "
                      f"{json.dumps(r['payload'], ensure_ascii=False)[:160]}")


def cmd_reference(s: Settings, a: argparse.Namespace) -> None:
    dest = evaluate.freeze_reference(s)
    with _conn(s) as conn:
        registry.append(conn, "reference_frozen", {"version": dest.name}, actor="owner")
    print(f"Suite de référence figée : {dest}")


def _print_eval(res: dict[str, Any]) -> None:
    print(f"Verdict : {res['verdict']} (évaluation {str(res['id'])[:8]}, candidate {_short(res['candidate'])}, "
          f"suite {res['suite_version']})")
    for r in res["reasons"]:
        print(f"  - {r}")
    for label, m in (("en service", res["baseline"]), ("candidate", res["measured"])):
        if "tests" in m:
            print(f"  {label} : {m['passed']}/{m['tests']} réussis, {m['failures']} échec(s), {m['errors']} erreur(s), "
                  f"{m['duration_s']} s")


def cmd_change(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        if a.action == "list":
            for p in conn.execute(
                    """SELECT p.id, p.status, p.component, p.tainted, p.created_at,
                              (SELECT verdict FROM supervisor.change_evaluations e WHERE e.proposal_id = p.id
                               ORDER BY created_at DESC LIMIT 1) AS verdict
                       FROM public.change_proposals p ORDER BY p.created_at DESC LIMIT 30"""):
                print(f"  {str(p['id'])[:8]} {p['status']:<10} {p['verdict'] or '-':<12} {p['component']}"
                      + (" (contenu externe)" if p["tainted"] else ""))
            return
        if not a.id:
            raise SystemExit("Identifiant attendu.")
        if a.action == "show":
            prop, art = evaluate.load_submission(conn, a.id)
            print(f"{prop['component']} — {prop['hypothesis']}\nMétrique : {prop['success_metric']} ; retour "
                  f"arrière si : {prop['rollback_condition']} ; coût maximal {prop['max_cost_eur_micros'] / 1e6:.2f} €")
            for m in art["manifest"]:
                print(f"  {m['change']:<8} {m['path']} ({m['bytes']} octets)")
            for f in evaluate.static_checks(releases.load(s, art["base_commit"]), art["files"]):
                print(f"  [{f['level']}] {f['rule']} {f['path']} : {f['detail']}")
            return
        if a.action == "evaluate":
            if a.run:
                print("Exécution de la suite de référence sur le code candidat, sur cet hôte (hors conteneur).")
            _print_eval(evaluate.evaluate(conn, s, a.id, run=a.run))
            return
        if a.action == "deploy":
            res = deploy.start_deployment(conn, s, a.id, accept_review=a.accept_review)
            print(f"Déploiement {str(res['deployment'])[:8]} : {res['state']}")
            if res["state"] == "canary":
                print(deploy.run_canary(conn, s))


def cmd_skill(s: Settings, a: argparse.Namespace) -> None:
    with _conn(s) as conn:
        if a.action == "list":
            for v in skills.listing(conn) if skills.installed(conn) else []:
                state = "en service" if v["active"] else {"replaced": "remplacée", "suspended": "suspendue", "retired": "retirée"}.get(
                    v["ended"], {"draft": "en écriture", "submitted": "soumise", "abandoned": "abandonnée", "withdrawn": "retirée"}[v["state"]])
                print(f"  {str(v['id'])[:8]} {v['name']} v{v['number']} [{state}] évaluation : {v['verdict'] or '-'}, {v['uses']} utilisation(s)"
                      + (" (contenu externe)" if v["untrusted"] else "") + (f" — {skills.shown(v['reason'])}" if v["ended"] and v["reason"] else ""))
            return
        if not a.id:
            raise SystemExit("Identifiant ou nom attendu.")
        if a.action == "show":
            v = skills.load(conn, a.id)
            print(f"{v['name']} v{v['number']} — {skills.shown(v['description'])}\nBesoin : {skills.shown(v['need'])}\nEntrée : {skills.shown(json.dumps(v['input_schema'], ensure_ascii=False))}\n"
                  f"Sortie : {skills.shown(json.dumps(v['output_schema'], ensure_ascii=False))}")
            for c in v["cases"]:
                print(skills.shown(f"  {json.dumps(c['input'], ensure_ascii=False)} -> {json.dumps(c['expected'], ensure_ascii=False)}"))
            print(f"Code ({_short(v['code_hash'])}) :\n{skills.margin(v['code'] or '(aucun code accepté)')}")
            for f in skills.static_checks(v["code"] or ""):
                print(f"  [écarté] {f}")
        elif a.action == "evaluate":
            r = skills.judge(conn, s, a.id)
            print(f"Verdict : {r['verdict']} ({r['version']['name']} v{r['version']['number']}, isolement {r['isolation']})")
            for reason in r["reasons"]:
                print(f"  - {reason}")
            if r["suspended"]:
                print("Elle était en service : je l'ai suspendue."
                      + ("" if r["verdict"] == "rejected" else " Un rejet précédent l'avait déjà écartée ; `skill activate` la remet en service."))
            elif r["pending"]:
                print(f"Fred ne peut déjà plus l'employer, mais sa suspension n'a pas pu être inscrite : {r['pending']}. "
                      "La surveillance (`watch`) la reprendra.")
        elif a.action == "activate":
            v = skills.activate(conn, a.id, accept_review=a.accept_review)
            print(f"{v['name']} v{v['number']} est en service. Elle tourne toujours en sandbox.")
        elif a.action == "restore":
            v = skills.restore(conn, a.id)
            print(f"{v['name']} v{v['number']} est de nouveau en service."
                  + (f" Sautée(s), car suspendue(s) ou retirée(s) : {', '.join(v['skipped'])}." if v["skipped"] else ""))
        else:
            skills.end(conn, a.id, {"suspend": "suspended", "retire": "retired"}[a.action], a.reason or "décision du propriétaire")
            print(f"{a.id} : {'suspendue' if a.action == 'suspend' else 'retirée'}.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fred-admin", description="Superviseur de Fred (V2.5) — commandes du propriétaire")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="schéma supervisor, copie de base, première ancre").set_defaults(func=cmd_init)
    sub.add_parser("status", help="vue de confiance : mode, processus, versions, registre").set_defaults(func=cmd_status)
    st = sub.add_parser("start", help="lance Fred (version active, ou --release)")
    st.add_argument("--release")
    st.set_defaults(func=cmd_start)
    sp = sub.add_parser("stop", help="arrête Fred")
    sp.add_argument("--reason")
    sp.set_defaults(func=cmd_stop)
    pa = sub.add_parser("pause", help="pause prioritaire : suspend les processus de Fred")
    pa.add_argument("--reason")
    pa.set_defaults(func=cmd_pause)
    sub.add_parser("resume", help="lève la pause").set_defaults(func=cmd_resume)
    gw = sub.add_parser("gateway", help="passerelle LLM et de sortie : serve, calls")
    gw.add_argument("action", choices=["serve", "calls"])
    gw.set_defaults(func=cmd_gateway)
    eg = sub.add_parser("egress", help="sorties : list, allow HÔTE, revoke HÔTE, dismiss HÔTE")
    eg.add_argument("action", choices=["list", "allow", "revoke", "dismiss"])
    eg.add_argument("destination", nargs="?")
    eg.add_argument("--kind", choices=["http_read", "external_effect"], default="http_read")
    eg.add_argument("--max-bytes", type=int)
    eg.add_argument("--note")
    eg.set_defaults(func=cmd_egress)
    sub.add_parser("autodeploy", help="déploiement automatique : calibration, isolement, attente").set_defaults(
        func=cmd_autodeploy)
    sk = sub.add_parser("skill", help="compétences : list, show, evaluate, activate, suspend, retire, restore")
    sk.add_argument("action", choices=["list", "show", "evaluate", "activate", "suspend", "retire", "restore"])
    sk.add_argument("id", nargs="?", help="identifiant, « nom vN », ou nom pour suspend, retire et restore")
    sk.add_argument("--accept-review", action="store_true", help="mettre en service malgré un verdict needs_review")
    sk.add_argument("--reason")
    sk.set_defaults(func=cmd_skill)
    pf = sub.add_parser("performance", help="issues vérifiées, taux avec intervalle, calibration, paliers")
    pf.add_argument("--round", action="store_true", help="faire d'abord une ronde (instantanés, vérifications)")
    pf.add_argument("--json", action="store_true")
    pf.set_defaults(func=cmd_performance)
    w = sub.add_parser("watch", help="surveillance : santé, canary, incidents")
    w.add_argument("--once", action="store_true")
    w.add_argument("--interval", type=float, default=15)
    w.add_argument("--performance-every", type=int, default=20,
                   help="une ronde d'évaluation de la performance toutes les N rondes (défaut 20, ~5 min)")
    w.set_defaults(func=cmd_watch)
    r = sub.add_parser("release", help="versions : list, snapshot, activate EMPREINTE")
    r.add_argument("action", choices=["list", "snapshot", "activate"])
    r.add_argument("hash", nargs="?")
    r.add_argument("--note")
    r.set_defaults(func=cmd_release)
    sub.add_parser("backup", help="sauvegarde de la base et export d'intégrité").set_defaults(func=cmd_backup)
    rd = sub.add_parser("restore-drill", help="exercice de restauration dans une base jetable")
    rd.add_argument("--ref")
    rd.add_argument("--no-health", action="store_true")
    rd.set_defaults(func=cmd_restore_drill)
    rg = sub.add_parser("registry", help="registre : tail, verify, anchor, audit")
    rg.add_argument("action", choices=["tail", "verify", "anchor", "audit"])
    rg.add_argument("--to")
    rg.add_argument("-n", type=int, default=30)
    rg.set_defaults(func=cmd_registry)
    sub.add_parser("reference", help="fige la suite de référence (copie des tests de Fred)").set_defaults(
        func=cmd_reference)
    c = sub.add_parser("change", help="propositions de Fred : list, show ID, evaluate ID [--run], deploy EVAL")
    c.add_argument("action", choices=["list", "show", "evaluate", "deploy"])
    c.add_argument("id", nargs="?")
    c.add_argument("--run", action="store_true", help="exécute la suite de référence (code candidat sur l'hôte)")
    c.add_argument("--accept-review", action="store_true")
    c.set_defaults(func=cmd_change)
    return p


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    from .control import ControlError
    from .deploy import DeployError
    from .evaluate import EvaluationError
    from .releases import ReleaseError
    from .skills import SkillError
    try:
        args.func(load(), args)
    except (ControlError, DeployError, EvaluationError, ReleaseError, SkillError, backups.BackupError) as exc:
        raise SystemExit(str(exc)) from None
