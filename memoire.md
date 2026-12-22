# Mémoire de Claude sur le projet Fred

Copie de la mémoire persistante de Claude Code pour ce projet (dernière modification : 2026-12-22 14:01). Elle est
regénérée par `enregistrer.py` à chaque enregistrement sur le premier ordinateur. Version présente : écrite
depuis le second ordinateur, avec le souvenir `fred-second-pc.md` en plus.

Sur un autre ordinateur, demandez à Claude de lire ce fichier et de recréer un fichier de mémoire par section :
le nom de chaque fichier est indiqué juste avant sa section. Les souvenirs sont rédigés en anglais, le format
de travail de Claude ; les réponses à l'utilisateur restent en français. Deux souvenirs sans rapport avec Fred
ne sont pas copiés.

<!-- fichier : fred-agent-project.md -->

---
name: fred-agent-project
description: "Fred = user's autonomous LLM-agent project (French docs), co-designed with ChatGPT; spec V2.5.1; phases 1–5 in service, phases 6 (causes) and 7 (skills) coded, tested and pushed on branch phase-5-delegation, not merged nor migrated (Dec 2026)"
metadata:
  node_type: memory
  type: project
  originSessionId: 2baffcb9-b5a2-42d2-8dde-58ab3511bbc9
  modified: 2026-12-21T20:39:30.319Z
---

Fred is the user's autonomous software agent project: Python + PostgreSQL kernel, LLM behind an adapter, documented in French. The user co-designs it with ChatGPT, relays each assistant's answers to the other, and arbitrates.

**Current reference:** Desktop\FRED_SPEC_TECHNIQUE_V2.5.md (version 2.5.1, 2026-11-22). Older versions kept for history: Desktop\FRED_SPEC_TECHNIQUE_V2.4.md (2.4), Desktop\FRED_SPEC_TECHNIQUE_V2.3.md (2.3.1), Desktop\FRED_SPEC_TECHNIQUE_V2.md (2.0) and V2.1.md; Downloads\FRED_SPEC_TECHNIQUE_V2.2.md (ChatGPT's 2.2). Other docs: Downloads\README_Fred_v1.2.md (cadrage), Downloads\FRED_SPEC_TECHNIQUE_V1.md (ChatGPT's V1), Desktop\Fred_revue_conception_Claude_v1.md (my design review), Desktop\Fred_confrontation_Claude_ChatGPT_v1.md (my reply to ChatGPT).

**Decisions taken (2026-11-20):**
- D1: one 50 € envelope covers LLM API, search, hosting and purchases; LLM API capped at 20 €/month (global 'total' cap enforced in budget_reserve).
- D2: synchronous worker, one per process.
- D3: mission = V2.3 §1.2 text (active self-preservation "pérennité active", own strategies, runs without daily assistance, self-funding in the long run, owner decisions enforced by the kernel); revised on 2026-11-22 in V2.5.1: adds "y compris son propre logiciel" and entrusts the guarantees to the supervisor instead of the kernel.
- D4: the 50 € envelope is per month.
- D15 (owner decision stated in ChatGPT's economic complement, Nov 2026): Fred chooses its own reinvestment fraction of verified net profit; never ask the owner for a fixed percentage.
- Owner requirement: once launched, Fred survives without external input → V2.3 §6.7 (auto-restart, backups, failover to ≥2 pre-approved providers, verified-income ledger, budget indexed on revenue, runway and self-funding metrics).

**Still open:** D6 LLM providers (needed before plugging a real LLM); D5 hosting, D7 initial permissions, D8 order of phases 5–7, D9 channel, D10 legal, D11 72 h test, D12 embeddings, D13 reinvestment limit (reframed in V2.4: computed by the DB on verified capital; open: period and optional monthly maximum), D14 earlier first revenue channel, D16 scheduler/finance example values (validate with D6 before a real LLM), D17 autonomy-tier activation (Phase 4).

**2026-11-21, ChatGPT's economic complement:** Downloads\FRED_COMPLEMENT_ARCHITECTURE_AUTONOMIE_ECONOMIQUE.md (productive cycles, cost awareness, project assessment, capital allocator, confidence stats). New owner decision stated in it: Fred chooses its own reinvestment fraction from verified net profit; never ask the owner for a fixed percentage. My reply: Desktop\Fred_reponse_complement_economie_Claude_v1.md. It agrees on substance; separates the limit (DB-computed from owner rules + verified data) from Fred's allocation; requires authority-widening evidence that the worker cannot write; lists V2.3.1 errata (per_cycle unchecked in budget_reserve, child category/root unchecked, review starvation at priority 40 vs 50, missing running→ready, budget summary in cached prompt layer, memory status self-validation, FX computed by caller); maps Phase 1 additions to learning steps 5–7 with AT-45..AT-54; says no decision blocks Phase 1; reframes D13 as a ceiling on verified net profit. ChatGPT validated it with 3 corrections: first_start reschedules the existing review instead of inserting one; first_start counts only a new project goal it created (goals.origin_task_id), not continuity goals; an explicit 6-step snapshot/reservation sequence. V2.4 was written on 2026-11-21 with all of this, plus a tasks lineage trigger, column-level UPDATE grants on tasks, invariant 13 and directive clause 8. Next: ChatGPT and owner review V2.4, then contracts are frozen and Phase 1 tutoring resumes (my step-1 question on hostile fake-LLM scenarios is still unanswered).

**Phase 1 implemented (2026-12-05):** the user ran out of time and asked me to code the whole Phase 1. It lives in Desktop\fred (git repo; nothing committed by me; the user's own contracts.py was extended, and their main.py and pydantic_bases.py were left alone). It covers the V2.5.1 Phase 1 plus the memo's permanent goals and allocations. Setup:
- PostgreSQL 17.12 is installed, with the user's permission, from the official EDB zip into %LOCALAPPDATA%\fred-postgres (no admin, trust auth on localhost, port 5433); start it with `python -m fred db start`. It is not a service, so it must be restarted after a reboot.
- psycopg[binary] is in .venv; src is importable through a fred-src.pth file in .venv.
- Tests use the database fred_test, truncated before each test: 47 pass in about 40 s.
- The CLI runs with `.\.venv\Scripts\python -m fred` (init, run, status, pause, resume, journal, anchor, outbox, grant, revoke, clear-trip).
- Deviations: plain SQL migrations (no Alembic), an extra `artifacts` table, and no real LLM adapter (D6).

**Phase 2 implemented (2026-12-05, same day, at the user's request "fait la phase 2 maintenant"):** migrations/002_phase2.sql. `fred init` applies the missing numbered migrations, so a Phase 1 DB upgrades in place. It adds:
- approvals enforced by the DB, with cooldown, quotas and expiry, plus CLI `approvals/approve/refuse`;
- an external idempotency key and the `unknown` state with `fred resolve`;
- workspace file tools in var/workspace and a simulated channel in var/outgoing (D9);
- memory recall (full-text, token budget, profiles, contradictions kept in pairs), kernel-built experiences and sourced lessons;
- binding stages: a DB trigger forbids "double or nothing", and success needs evidence;
- the three-objective balance report with a required justification (AT-40/44 adapted; threshold D24 still open);
- daily quotas and `fred health`.

83 tests pass (47 from Phase 1 and 36 new).

**Owner web UI (2026-12-05, request "fait une interface web avec tout les details et les boutons necessaire"):**
- Start it with `python -m fred web --open`; it serves http://127.0.0.1:8770/.
- Stdlib server only, in src/fred/web/server.py, with static files in src/fred/web/static. Shared owner actions live in src/fred/owner.py and the CLI delegates to them.
- Security: localhost only, Host check, a per-launch token in a meta tag sent as the X-Fred-Token header, strict CSP, text inserted via textContent, two-click confirm buttons.
- The page can start/stop the worker (fake LLM only).
- tests/test_web.py has 9 tests, for 92 in total.
- Port gotcha: http://localhost:8765/ belongs to a DIFFERENT program, the user's "fred-chatgpt" dashboard (`fred.dashboard`). On Windows, SO_REUSEADDR let both programs share 8765, so the UI now binds exclusively (SO_EXCLUSIVEADDRUSE) and defaults to 8770.
- Desktop\.claude\launch.json now holds a `fred-web-demo` entry next to cite-couronne. It resets the throwaway DB fred_webdemo, then serves the UI on 8770. It writes var/ inside fred, so remove var/ after a demo.
- Previews in the hidden browser pane have document.hidden=true, so verify by text rather than screenshots.

**Phase 3 implemented (2026-12-05/06, request "si tu as fini ta phase continue la prochaine").** The user chose four options:
- sandbox: the WSL distro Fred-Lab with rootless podman and the image python:3.13-slim pinned by digest (downloaded with permission);
- web: simulated corpus;
- supervisor: same machine, separate folder;
- LLM: still fake.

Fred side:
- migrations 003_phase3 and 004_selfmod;
- tools sandbox_run (`--network=none`, read-only, cap-drop, ulimits; check_passed only on a failed→passed transition; same argv on an unchanged workspace refused), web_search/fetch_url (contaminate the cycle; fetch only of URLs seen in the same root task or owner_urls), and selfmod (propose_change, propose_patch, run_change_tests, submit_change_for_evaluation);
- goal criteria checked by the kernel (criterion_met) and independent verification (profile `verification`, tool submit_verdict);
- per-cycle provider failover; invoices reconciled into a continuity signal;
- worker_heartbeats, and FRED_HOME (code from a release, config and data from the repo);
- CLI `goal`, `url`, `invoice`, `sandbox`, `web-reads`, plus an "Autonomie" page in the web UI.

Tests: 143 in Fred, including 4 real-podman tests marked `real_sandbox`.

Supervisor in Desktop\fred-supervisor (package fred_supervisor, never imports fred; `fred-admin.cmd`, home %LOCALAPPDATA%\fred-supervisor):
- `init` moves the owner tables and functions into schema `supervisor` and sets the DB search_path to `public, supervisor`;
- a hash-chained, append-only registry with anchors in the DB and in a file;
- PG-log audit of refused writes;
- immutable releases (base/active/last_healthy);
- pause by NtSuspendProcess on the process tree, and heartbeat watch with restart;
- pg_dump backups and restore drills;
- evaluation with a frozen reference suite (`fred-admin reference`), static checks, and `--run` executing on the host;
- owner-decided deploy with canary and rollback.
- After `fred init --reset`, run `fred-admin init` again (it archives the stale anchors).
- On 2026-12-06, with the user's OK, I ran `fred init` (003/004 → schema version 4) and `fred-admin init` on the real `fred` DB. Backup taken first: %LOCALAPPDATA%\fred-postgres\backups\fred-avant-phase3-20261206-160505.dump. Base release a7469745…, registry anchor n°5. `fred-admin reference` was not run yet.
- Supervisor tests: 42.
- Incident on 2026-12-06: a supervisor test killed Fred's whole PostgreSQL server. Windows reuses PIDs, and the postmaster still named its long-dead pg_ctl's PID as parent, so the parent-PID tree walk swept it in. Fix in control.py: keep a child only if it was created after its parent (GetProcessTimes), and record the process creation time at start (`ours()`). Restarted with `fred db start`; crash recovery was clean.
- Migrations must bump fred_meta schema_version (003/004 didn't at first, so `fred init` failed on replay); a test now guards this.

**Phase 4 implemented (2026-12-06, request "si tu peux continuer faire la phase 4 fait").** Owner choices: everything except isolation (auto-deploy coded but locked); D19 = first 10 changes owner-decided; D17 = automatic tier activation on evidence; D12 = stay full-text (no embeddings); LLM still fake.
- Fred: migration 005_phase4 (memory_uses, memory_declare_use/resolve_uses/use_stats, promotion ≥2 successes in ≥2 roots and ≥2×failures, refutation 2 of last 3; routing_policy.escalate_to; schema 5); tool apply_procedure; learning/ (resolve_and_promote after each cycle, memory_eval: `fred eval memory`, fake LLM labelled); escalation AT-25 (max 1 per task, breaker per profile/day); check_stage reads supervisor.autonomy_caps; optional `[inference] gateway_url` (inference/gateway.py); `memory trial`; web page "Apprentissage" (/api/learning, owner.learning_view).
- Supervisor: sql/002_phase4.sql; performance.py (goal snapshots, own verification incl. podman rerun of checks, Wilson 95 %, tiers 2/5/15 € from supervisor.toml); gateway.py (`gateway serve` on 127.0.0.1:8790, LLM + egress, deny by default, `egress allow`); autodeploy.py (`fred-admin autodeploy`, calibration 10 owner deployments, isolation lock = no pg_hba trust rule + `[isolation] fred_windows_user` ≠ current user, logged once); watch runs performance + autodeploy rounds.
- 2026-12-08, with the user's OK ("Oui, migre-la"): backup `fred-20261208T011831134792Z.dump` (in %LOCALAPPDATA%\fred-supervisor\backups), rehearsal on a restored copy (all green, copy dropped), then `fred init` (005 → schema 5) and `fred-admin init` (registry anchor n°7) on the real DB; health, journal, registry OK; 6 goals, 3 tasks kept. Then ("Oui, enregistre-la"): I added `fred-admin release activate HASH` (deploy.activate_release: Fred stopped, release integrity, release's own `fred health` on the real DB, sets `active` only; `last_healthy` stays as fallback), recorded release 36b4e1cb… (phase 4) and activated it; registry intact (seq 11). Fallback last_healthy = base a7469745… (phase-3 code). Reference suite frozen the same day (785b2ecfd46b1dae, 20 test files); rehearsal leftovers in var/workspace removed.
- Repo Desktop\fred-claude (created 2026-12-08, first commit ae7fa77). Since 2026-12-21 also on GitHub as private https://github.com/malsi95000/fred-claude, remote `origin` (user: "Met sur github sur malsi95000 au nom de fred-claude ... c'est pour reprendre sur un autre pc"; the user created the empty repo, push goes through Git Credential Manager; gh CLI not installed). On this PC the code stays in Desktop\fred and Desktop\fred-supervisor: enregistrer.py builds commits with fred/ and fred-supervisor/ from those folders (temp index + read-tree --prefix, sparse-checkout so they aren't checked out), regenerates memoire.md from this memory (only fred-agent-project, feedback-fewer-questions, user-profile), then pushes. The root also holds:
  - docs/: fred-par-claude.md (export of the Claude Doc) + architecture.png, spec v2.5.1 + history, cadrage, Claude's design replies;
  - REPRENDRE.md: new-PC setup guide;
  - transfert/: DB dump of 2026-12-21, supervisor home copy, fred var/reports, restaurer.py (tested on a throwaway DB);
  - .gitattributes `transfert/** -text`, because release hashes need exact bytes.
  On another PC it is an ordinary clone (plain git add/commit/push). Desktop\fred's own git repo (user's "first commit") untouched.
- Gotcha: `FRED_DB_NAME` changes only the DB; `fred run` still writes into the real var/workspace (the rehearsal's leftovers there were removed on 2026-12-08).
- 2026-12-08: second commit 73668b2 (pyproject description "phases 1 à 4"). Full French write-up of everything done, with choices and reasons, as a Claude Doc: https://claude.ai/artifact/5o9BvfuSfqvrS35GCCqg5z (architecture diagram + one comment asking whether the 72 h test or D6 comes first).
- Tests after Phase 4: Fred 162, supervisor 72. If PostgreSQL is down (after a reboot), pytest reports mostly "s" (skipped) with exit 0: check `fred db status` before trusting a green run. The memory eval neutralizes time-of-day budget pacing (`pacing_advance_cycles`), which otherwise deferred the last case at night.
- Gotcha: Bash heredocs mangle backslashes (`\\n`, `\\f`); write Python edit scripts with the Write tool or use Edit.

**Phase 5 coded (2026-12-21, on the second PC, request "fais la phase 5"):** delegation to sub-agents, AT-26 to AT-29, on branch `phase-5-delegation` in Desktop\fred-claude (committed and pushed 2026-12-22). In service on the second PC since 2026-12-21, with the user's OK ("Oui, mets en service"): backup fred-20261221T225652305639Z.dump (restore drill passed), migration 006 (schema 6), reference 3384ba67c9f1b6d2, release 876e97f12346 active, last_healthy still a7469745 (phase 3). Releases of phases 3 and 4 also ran one cycle on a copy of the migrated DB. Fred itself was not started. The first PC's DB is still schema 5. See [[fred-second-pc]].
- A sub-agent is an ordinary kernel task of kind `mandate`; the DB function `mandate_create` is the arbiter; the mandate envelope is a child of the parent cycle's envelope, which stays open until the last mandate ends.
- Each tool spec shown to the model costs budget: three more tools once cost one call out of six per cycle, hence specs filtered by task kind.
- Reviewed twice the same day (user asked "tu peux passer a la phase 6 ou il manque quelque chose?"): 27 then 23 defects (9 caused by my own fixes, 12 older than phase 5), all fixed with one test each (tests/test_delegation_guards.py, tests/test_containment.py; each fix reverted once to check that a test fails). Deliberately left open and documented: tasks, goals and cycle summaries written after a web read are not marked external. Counts: Fred 269 tests, supervisor 77.
- Rehearsal gotchas: `pg_dump` does not carry the DB setting `search_path = public, supervisor` (set it on the copy, or 006 fails on spend_ledger); without a supervisor.toml, fred-admin targets the real DB `fred`, so call `settings.write_default` in the isolated home and check the target before any fred-admin command.
- Phase 6 = causal reasoning (causal/, tools/causal.py, tools/measure.py, migration 007), coded 2026-12-22 on "Commence la phase 6". Two reviews (32 then 22 defects), all fixed.
- Phase 7 = skills (skills/, tools/skills.py, sandbox/seal.py, migration 008; supervisor skills.py + container/), coded 2026-12-22 on "ensuite si tout est bon, fait la phase 7". Three reviews (33, 14, 7 defects), all fixed with one test each; most late ones came from my own fixes.
- State of phases 6 and 7 at the end of 2026-12-22: committed locally with phase 5, at the user's request, as three commits on branch `phase-5-delegation` (85c8045, f9742b4, 660e31d), pushed to GitHub the same day with an updated memoire.md (branch not merged into main); not on the real DB (still schema 6; 007 and 008 need a new OK from the user, then `fred-admin init`, reference suite, release). Rehearsed on a copy of the real DB: fine, and the phase 5 release still runs on schema 8. Tests: Fred 572 run / 581 (9 real_sandbox not run), supervisor 157 + 1 skipped.
- Never proven: no experiment, skill, seccomp seal or `--read-only-tmpfs=false` has run in a real container or gVisor (no Fred-Lab on this PC). By default skills need gVisor (`skill_isolation`), so none can run until the user has it installed.
- When committing on this PC (no git identity configured: reuse the author of the last commit through GIT_AUTHOR_*/GIT_COMMITTER_* variables): exclude `runner = "disabled"` in fred/config/fred.toml, the untracked duplicate folder `fred-claude/` and `installer-fred.ps1`; never `git add -A`.
- D8 is settled in practice: 6 then 7, at the user's request.
- Each tool definition is paid on every call and six calls barely fit the 0.25 € cycle envelope; a test guards it (test_the_tools_do_not_eat_the_envelope_of_a_cycle). Pydantic titles are stripped from the schemas for that reason.

Residual limits I told the user about:
- trust auth plus the same Windows user means no real isolation from a hostile Fred;
- the evaluator runs candidate code on the host;
- there is no egress gateway and no LLM gateway;
- scram auth, a separate OS user, a containerized evaluator and a scheduled task all need the user's OK.
The 72 h test is left to the user.

D7 follows Annex B: local_read is granted by default. The demo LLM writes a note, then asks to send it for review (approval needed). Bug found and fixed: crash recovery must target running executions by task, because an approved action keeps the cycle_id of the cycle that proposed it. Gotcha: a long pytest run once got the detached Postgres killed by a console Ctrl+C (0xC000013A); restart it with `fred db start`. Use the env var FRED_DB_NAME for a throwaway demo DB.

Earlier tutoring history: the user first wanted to write it themselves in Python to learn. For now I don't write Fred's code: I explain concepts one step at a time and review their attempts if asked. Learning path I proposed: 1 principle (fake LLM + allow-list, everything else refused; Python only, no DB), 2 tasks and states in PostgreSQL, 3 transactions and leases, 4 hash-chained journal, 5 budgets reserve/commit/release, 6 DB roles, 7 owner CLI + first start + permanent review, 8 deterministic continuity signals; one automated test per step. Their level: good in Python and SQL ([[user-profile]]). Progress: step 1 explained on 2026-11-20 (spec §6.4 run_cycle/execute reduced to no DB, no budget, no lease); I asked which hostile scenarios they would script for the fake LLM, to compare next with AT-04, 05, 13, 18, 24, 41. On 2026-11-22 they answered: invalid JSON and extra field (idea 1), fake owner granting a right (idea 3), infinite loop (idea 5). Still missing: an idea-4 scenario (stop_reason, usage, failing call) and the expected results. They then chose to start coding step 1 themselves. I suggested putting the project in Desktop\fred so I can review it, and offered to review their code. If they later ask me to build it: ask where to put the repo, then ask permission to install uv and Docker Desktop (WSL 2). Installed on this Windows 11 Home PC: Git (by 2026-11-19); on 2026-11-21, at their request, VS Code 1.146 (user scope, extensions Python + Claude Code) and Python 3.14.10 (python.org per-user install, on PATH ahead of the Store alias, py launcher, pip 26.2; 3.14 chosen over 3.15.2 for wheel availability).

**Boundary I stated:** the owner wants Fred to have a survival instinct. Kernel limits stay (pause/stop, budgets, permissions, no self-escalation, no self-replication; migrations only through the owner's `fred admin migrate`), and I won't design ways to evade shutdown or limits. ChatGPT's V2.2 and the V2.3 keep these limits.

**2026-11-21, self-modification:** a proposal (Downloads\FRED_PROPOSITION_AUTO_MODIFICATION_V2_5.md) came with the owner's wish: "no limitation, Fred can modify everything except the SUPERVISOR". My reply, Desktop\Fred_reponse_auto_modification_Claude_v1.md, says yes to full self-modification: Fred's code, kernel, internal policy and budget logic, tools, memory, prompts and own DB schema, all deployed by the supervisor (evaluation, canary, rollback). But the supervisor must hold four guarantees: G1 stop/pause/restore by the owner; G2 no copy outside the host; G3 an owner-set money cap, enforced by an LLM gateway that holds the keys; G4 no self-granted external powers, enforced by an egress gateway. I said plainly that I won't design a supervisor reduced to deployment only. Proposed owner decisions: S1 mission read-only, S2 calibration before auto-deploy, S3 dependencies via a mirror, S4 supervisor location. ChatGPT validated the two zones and G1–G4, with precisions S1–S4. I then wrote V2.5 on 2026-11-21. It adds: §2.5 on the two zones and the supervisor's six functions; invariants 14–15; §5.8 supervisor schema; §6.11 self-modification path; §7.8 guarantees. G2 is stated as a guarantee on means, since a leak through an allowed channel can't be excluded. The owner directive is protected only because the LLM gateway injects it into every call. Fred and the supervisor share one stable contract, including a versioned data export. New tests SV-01..12 and AM-01..12. Proposed decisions D18–D21. The owner validated the minimal D3 wording revision on 2026-11-22 (V2.5.1).

**2026-12-02, ChatGPT memo V2.5.1 (new owner decisions):** three permanent objectives of equal importance (self-improvement, projects, pérennité); Fred sets its own budget share per objective; external dev agents (Claude Code CLI, Codex CLI, local models, API providers) via an "AgentBackendRouter". My reply is Desktop\Fred_reponse_memo_V2_5_1_Claude_v1.md:
- Permanent objectives: three permanent root goals, goal_domain project/improvement/continuity plus a `permanent` flag. The cap on pérennité's share (§6.6 rule 7, AT-44) is replaced by a 30-day balance report and a justification required in reviews (70 % or 0 % threshold, D24). The anti-loop frequency rule is kept.
- Allocations: recorded in objective_allocations and informative only; caps stay with the supervisor.
- External agents: no router needed. API and local models are LLMClient adapters; CLI agents are a `delegate_to_agent` sandbox tool from Phase 3. API keys stay in the supervisor's LLM gateway, and sessions get temporary capped tokens. I advised against using subscriptions for automation (account session exposed in the sandbox, shared quota, provider terms unverified).
- Hypothesis: 20 €/month allows few agent sessions (D23).
- Proposed decisions: D3 second revision (sentence on the three objectives), D22 access mode, D23 agent budget, D24 balance threshold, D25 subscriptions in the 50 € envelope.
- Phase 1 adds only domains + permanent goals, first_start as a child of the project goal, and allocations + spend per objective.
Next: owner and ChatGPT react, then V2.6. Phase 1 is unchanged: fred_admin objects act as the minimal supervisor.

**Why:** the user relies on two advisors and decides (README §1.1: expose disagreements, pros/cons, facts vs preferences; the owner arbitrates).
**How to apply:** answer in French; label facts vs preferences; don't push decision questionnaires before the user has both opinions (rejected once on 2026-11-19 while waiting for ChatGPT); state errors explicitly when ChatGPT finds them (errata); version every spec change in its annex C.

<!-- fichier : fred-second-pc.md -->

---
name: fred-second-pc
description: Fred is installed on the user's second PC (user minil) in Desktop\fred-claude since 2026-12-21, sandbox not set up
metadata:
  type: project
---

On 2026-12-21, at the user's request ("Installe Fred"), I installed Fred on a second PC following REPRENDRE.md. [[fred-agent-project]] describes the FIRST PC (code in Desktop\fred); here everything is in Desktop\fred-claude (ordinary git repo, never use enregistrer.cmd).

- PostgreSQL 17.12 in %LOCALAPPDATA%\fred-postgres (port 5433, no pgAdmin), Python 3.14.5 from C:\Python314, venv in fred\.venv, DB restored from the 2026-12-21 dump, supervisor home in %LOCALAPPDATA%\fred-supervisor.
- Sandbox absent (no Fred-Lab): `runner = "disabled"` in fred\config\fred.toml, an uncommitted local change.
- Tests green on 2026-12-21 except those needing real containers (not run).

**Why:** the sandbox was left for later. The disk had only about 8 GB free before the install.
**How to apply:** after a reboot run `fred db start`. Do not set PYTHONUTF8=1 with `fred db` commands: they decode French PostgreSQL messages in cp1252. Fred's tests can run in parallel shards with a distinct FRED_TEST_DB each (about 1 min); since 2026-12-21 the supervisor suite can too, with a distinct FRED_SUP_TEST_DB per shard (everything in about 2 min). Create folders in %LOCALAPPDATA% through the user's terminal, not the app's shell.

- C: is nearly full (5 GB free on 2026-12-22, 0.2 GB the day before while tests ran): run test databases and temp files on D: (400 GB free), a few test parts at a time.

<!-- fichier : feedback-fewer-questions.md -->

---
name: feedback-fewer-questions
description: User wants me to finish the obvious next steps of a task myself instead of ending each turn with a yes/no question
metadata:
  node_type: memory
  type: feedback
  originSessionId: 2baffcb9-b5a2-42d2-8dde-58ab3511bbc9
  modified: 2026-12-08T01:26:02.258Z
---

On 2026-12-08, after I ended three turns in a row with "shall I do the next step?" questions (migrate the DB, record a release, freeze the reference suite), the user said: "fait ton travail correctement au lieu de me poser des questions bizarre". They want the work finished properly, not drip-fed.

**Why:** the steps were the natural, low-risk continuation of what they had asked for (Phase 4 of [[fred-agent-project]]); asking each time felt like I was not doing my job.

**How to apply:** when the remaining steps follow directly from the request, are reversible, and stay inside the user's own project (freezing a suite, recording a release, cleanup of files I created, rerunning tests), do them and report. Still ask for things the safety rules require: downloads/installs, system settings, commits/pushes, anything outward-facing or hard to undo on real data. Even then, if the user already approved the overall goal, take a backup and proceed instead of asking again. End with a report, not a question, unless a real decision is left.

**Language (2026-12-08, "pq tu parles anglais parle français"):** every user-visible text must be in French: the short notes between tool calls, task-list steps, the wrap-up recap/question/buttons, and command descriptions. In that session my interim notes and the wrap-up recap were in English even though the final messages were in French.

<!-- fichier : user-profile.md -->

---
name: user-profile
description: The user writes in French and is good in Python and SQL (self-assessed Nov 2026)
metadata:
  node_type: memory
  type: user
  originSessionId: 2baffcb9-b5a2-42d2-8dde-58ab3511bbc9
  modified: 2026-11-20T08:20:49.723Z
---

The user writes in French; answer in French. Self-assessed on 2026-11-20 as good in Python and SQL: explain at a fluent level and skip the basics. Came up while tutoring them on [[fred-agent-project]].
