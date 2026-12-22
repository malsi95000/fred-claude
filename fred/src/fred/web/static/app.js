"use strict";
/* Interface du propriétaire de Fred.
   Règle de sécurité : tout texte venant de la base (et donc de Fred) est inséré comme TEXTE
   (textContent), jamais comme HTML. Aucune bibliothèque externe. */

const TOKEN = document.querySelector('meta[name="fred-token"]').content;
const main = document.getElementById("main");
const state = { tab: location.hash.slice(1) || "dashboard", overview: null, task: null, file: null,
                memoryQuery: "", memoryProfile: "planning", outboxAll: false, journalTail: 100 };

/* ---------- utilitaires ---------- */

function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style") el.style.cssText = v;            /* CSSOM : permis par la CSP, contrairement à l'attribut */
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c === undefined || c === null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, body) {
  const opts = { headers: { "X-Fred-Token": TOKEN } };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try { res = await fetch(path, opts); }
  catch (e) { throw new Error("Interface injoignable : le serveur « fred web » est-il lancé ?"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Erreur ${res.status}`);
  return data;
}

function toast(msg, kind) {
  const t = h("div", { class: "toast" + (kind === "error" ? " error" : ""), text: msg });
  document.getElementById("toasts").append(t);
  setTimeout(() => t.remove(), kind === "error" ? 8000 : 4000);
}

async function act(path, body, okMsg) {
  try {
    const r = await api(path, body || {});
    if (okMsg) toast(typeof okMsg === "function" ? okMsg(r) : okMsg);
    await refresh(true);
    return r;
  } catch (e) { toast(e.message, "error"); return null; }
}

const fmtDateTime = new Intl.DateTimeFormat("fr-FR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const fmtFull = new Intl.DateTimeFormat("fr-FR", { dateStyle: "medium", timeStyle: "medium" });
function dt(iso) { return iso ? fmtDateTime.format(new Date(iso)) : "—"; }
function full(iso) { return iso ? fmtFull.format(new Date(iso)) : ""; }
function rel(iso) {
  if (!iso) return "—";
  const s = (new Date(iso) - Date.now()) / 1000, a = Math.abs(s);
  const txt = a < 60 ? `${Math.round(a)} s` : a < 3600 ? `${Math.round(a / 60)} min`
            : a < 86400 ? `${Math.round(a / 3600)} h` : `${Math.round(a / 86400)} j`;
  return s >= 0 ? `dans ${txt}` : `il y a ${txt}`;
}
function eur(m) {
  if (m === null || m === undefined) return "—";
  const micros = typeof m === "object" ? m.micros : m;
  return (micros / 1e6).toLocaleString("fr-FR", { style: "currency", currency: "EUR", minimumFractionDigits: 2, maximumFractionDigits: 4 });
}
function short(id) { return id ? String(id).slice(0, 8) : ""; }
function json(v) { return typeof v === "string" ? v : JSON.stringify(v, null, 2); }

const LABELS = {
  created: "créée", ready: "prête", running: "en cours", waiting_approval: "attend une approbation",
  retry_wait: "nouvel essai", succeeded: "réussie", failed: "échouée", cancelled: "annulée",
  proposed: "proposé", active: "actif", blocked: "bloqué", waiting_owner: "attend le propriétaire",
  done: "terminé", abandoned: "abandonné", denied: "refusée", unknown: "issue inconnue",
  candidate: "candidat", validated: "validé", refuted: "réfuté", obsolete: "obsolète",
  success: "réussite", failure: "échec", partial: "partiel",
  approved: "approuvée", refused: "refusée", granted: "accordée",
  project: "Projets", improvement: "Amélioration", continuity: "Pérennité",
  first_start: "premier démarrage", review: "revue", step: "étape", owner_message: "message", mandate: "mandat",
  fact: "fait", hypothesis: "hypothèse", lesson: "leçon", procedure: "procédure", experience: "expérience",
  idea: "piste", goal: "objectif",
  approval_request: "demande", blocker: "bloquant", alert: "alerte", result: "résultat", anchor: "ancre",
  passed: "réussi", timeout: "délai dépassé", error: "erreur", search: "recherche", fetch: "lecture",
  developing: "en préparation", submitted: "soumise", withdrawn: "retirée",
  conclusive: "concluante", inconclusive: "non concluante", aborted: "abandonnée",
  needs_review: "à revoir", rejected: "rejetée", budget_exhausted: "budget épuisé",
};
const TONE = {
  succeeded: "ok", success: "ok", validated: "ok", active: "ok", approved: "ok", granted: "ok", ok: "ok",
  running: "info", ready: "info", proposed: "info", candidate: "info", created: "info", review: "info",
  waiting_approval: "warn", waiting_owner: "warn", retry_wait: "warn", blocked: "warn", partial: "warn",
  approval_request: "warn", avertissement: "warn", hypothesis: "warn",
  failed: "bad", denied: "bad", unknown: "bad", failure: "bad", abandoned: "bad", refused: "bad",
  blocker: "bad", alert: "warn", "échec": "bad", refuted: "bad",
  passed: "ok", timeout: "bad", error: "bad", submitted: "info", developing: "info", needs_review: "warn",
  rejected: "bad", bad: "bad", warn: "warn", withdrawn: "", budget_exhausted: "bad", conclusive: "ok", undecided: "warn", inconclusive: "warn",
};
function badge(value, label) {
  return h("span", { class: "badge " + (TONE[value] || ""), text: label || LABELS[value] || value });
}

/* Bouton à double clic : le premier arme, le second (dans les 5 s) exécute. */
function confirmButton(label, confirmLabel, onConfirm, cls) {
  const b = h("button", { class: "btn " + (cls || ""), type: "button", text: label });
  let timer = null;
  b.addEventListener("click", async () => {
    if (!b.classList.contains("armed")) {
      b.classList.add("armed");
      b.textContent = confirmLabel;
      timer = setTimeout(() => { b.classList.remove("armed"); b.textContent = label; }, 5000);
      return;
    }
    clearTimeout(timer);
    b.disabled = true;
    b.textContent = "…";
    try { await onConfirm(); }
    finally { if (b.isConnected) { b.disabled = false; b.classList.remove("armed"); b.textContent = label; } }
  });
  return b;
}
function button(label, onClick, cls) {
  return h("button", { class: "btn " + (cls || ""), type: "button", text: label, onclick: onClick });
}
function input(placeholder, value, attrs) {
  return h("input", { type: "text", placeholder, value: value || "", ...(attrs || {}) });
}
function card(title, body, cls) {
  return h("section", { class: "card " + (cls || "") }, title ? h("h2", { text: title }) : null, body);
}
function empty(text) { return h("div", { class: "empty", text }); }
function kv(pairs) {
  return h("dl", { class: "kv" }, pairs.filter(Boolean).map(([k, v]) => [h("dt", { text: k }), h("dd", {}, v)]));
}
function table(headers, rows, rowProps) {
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, headers.map(x => h("th", { text: x })))),
    h("tbody", {}, rows.map((cells, i) => h("tr", rowProps ? rowProps(i) : {}, cells.map(c => h("td", {}, c)))))));
}
function bar(ratio, tone) {
  const pct = Math.max(0, Math.min(100, Math.round((ratio || 0) * 100)));
  return h("div", { class: "bar " + (tone || "") }, h("span", { style: `width:${pct}%` }));
}
function fredText(label, text) {
  return h("div", {}, h("div", { class: "fred-text-label", text: label }), h("div", { class: "fred-text", text: text || "—" }));
}
function argsTable(args) {
  const entries = Object.entries(args || {});
  if (!entries.length) return h("span", { class: "muted", text: "aucun argument" });
  return h("table", { class: "args" }, h("tbody", {}, entries.map(([k, v]) =>
    h("tr", {}, h("td", { text: k }), h("td", {}, h("pre", { text: json(v) }))))));
}

/* ---------- barre du haut et navigation ---------- */

const TABS = [
  ["dashboard", "Tableau de bord"], ["decide", "À décider"], ["goals", "Objectifs"], ["tasks", "Tâches"],
  ["autonomy", "Autonomie"], ["learning", "Apprentissage"], ["delegation", "Délégation"], ["causes", "Causes"], ["skills", "Compétences"],
  ["memory", "Mémoire"], ["experiences", "Expériences"], ["files", "Fichiers"], ["outbox", "Messages"],
  ["journal", "Journal"], ["permissions", "Permissions"], ["health", "Santé"],
];

function renderNav() {
  const c = state.overview ? state.overview.counters : {};
  const counts = { decide: (c.approvals || 0) + (c.permissions || 0) + (c.unknown || 0), outbox: c.unread || 0 };
  document.getElementById("nav").replaceChildren(...TABS.map(([id, label]) =>
    h("button", { class: state.tab === id ? "active" : "", type: "button",
                  onclick: () => { location.hash = id; } },
      h("span", { text: label }), counts[id] ? h("span", { class: "count", text: counts[id] }) : null)));
}

function renderTop() {
  const o = state.overview;
  const pills = document.getElementById("pills");
  const actions = document.getElementById("top-actions");
  if (actions.querySelector("button.armed")) return;      /* ne pas effacer une confirmation en cours */
  if (!o) { pills.replaceChildren(); actions.replaceChildren(); return; }
  const w = o.worker, paused = o.mode.mode !== "running";
  pills.replaceChildren(
    h("span", { class: "pill", title: o.mode.reason || "" },
      h("span", { class: "dot " + (paused ? "warn" : "ok") }), paused ? "En pause" : "Actif"),
    h("span", { class: "pill" },
      h("span", { class: "dot " + (w.running ? "ok pulse" : "") }),
      w.running ? `Worker en cours · ${w.cycles} cycle(s)` + (w.stopping ? " · arrêt demandé" : "")
                : "Worker arrêté"),
    ...(o.counters.trips ? [h("span", { class: "pill" }, h("span", { class: "dot bad" }), `${o.counters.trips} disjoncteur(s)`)] : []));
  const btns = [];
  if (w.running) {
    btns.push(button(w.stopping ? "Arrêt en cours…" : "Arrêter le worker",
      () => act("/api/worker/stop", {}, "Arrêt demandé : le worker termine le cycle en cours."), "danger"));
  } else {
    btns.push(button("Lancer jusqu'au repos", () => act("/api/worker/start", { mode: "until_idle" }, "Worker lancé."), "primary"));
    btns.push(button("Lancer en continu", () => act("/api/worker/start", { mode: "continuous" }, "Worker lancé en continu.")));
  }
  if (paused) btns.push(button("Reprendre", () => act("/api/resume", {}, "Fred reprend."), "ok"));
  else btns.push(confirmButton("Mettre en pause", "Confirmer la pause", () => act("/api/pause", {}, "Fred est en pause."), "danger"));
  btns.push(button("Rafraîchir", () => refresh(true)));
  if (w.running && w.stopping) btns[0].disabled = true;
  actions.replaceChildren(...btns);
}

/* ---------- vues ---------- */

const views = {};

views.dashboard = async () => {
  const o = state.overview || await api("/api/overview");
  const f = o.finances, c = o.counters;
  const llmUsed = f.llm_month_committed.micros + f.llm_month_open_exposure.micros;
  const totalUsed = f.total_month_ceiling.micros - f.total_month_available.micros;
  const toDecide = c.approvals + c.permissions + c.unknown;
  const kpi = (label, value, sub, tab, tone) => h("div", {
      class: "card kpi" + (tab ? " link" : "") + (tone ? " " + tone : ""), onclick: tab ? () => { location.hash = tab; } : null },
    h("div", { class: "kpi-label", text: label }), h("div", { class: "kpi-value", text: value }),
    sub ? h("div", { class: "kpi-sub", text: sub }) : null);
  const tasks = {};
  for (const r of o.tasks_by_state) (tasks[r.kind] = tasks[r.kind] || []).push(r);

  const bal = o.balance;
  const balRows = ["project", "improvement", "continuity"].map(d => h("div", { class: "bar-row" },
    h("div", { class: "bar-head" }, h("span", { text: LABELS[d] }),
      h("span", { class: "muted", text: `${bal.spend[d]} · ${Math.round(bal.shares[d] * 100)} %` +
                                         (bal.allocations[d] ? ` · prévu ${bal.allocations[d]}` : "") })),
    bar(bal.shares[d], bal.shares[d] > 0.7 ? "warn" : "")));

  const w = o.worker;
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Tableau de bord" }),
      h("span", { class: "muted small", text: "Observé " + full(f.observed_at) })),
    o.mode.mode !== "running" ? h("div", { class: "notice", text: `Fred est en pause : ${o.mode.reason || "sans raison donnée"}. Aucune nouvelle tâche n'est réclamée.` }) : null,
    h("div", { class: "kpis" },
      kpi("À décider", String(toDecide), `${c.approvals} approbation(s), ${c.permissions} permission(s), ${c.unknown} issue(s) inconnue(s)`, "decide", toDecide ? "warn" : ""),
      kpi("Messages non lus", String(c.unread), "de Fred au propriétaire", "outbox"),
      kpi("LLM ce mois", eur(llmUsed), `sur ${eur(f.llm_month_ceiling)}`),
      kpi("Aujourd'hui", eur(f.spent_today), `autorisé à cette heure : ${eur(f.pacing_allowed_now)}`),
      kpi("Prochaine revue", o.next_review ? rel(o.next_review.run_after) : "aucune", o.next_review ? dt(o.next_review.run_after) : ""),
      kpi("Journal", o.journal.head ? `${o.journal.head.seq} év.` : "vide",
          o.journal.chain_ok && !o.journal.anchors_bad.length ? "chaîne cohérente" : "CHAÎNE INCOHÉRENTE", "journal",
          o.journal.chain_ok && !o.journal.anchors_bad.length ? "" : "bad")),
    o.trips.length ? card("Disjoncteurs ouverts", h("div", { class: "stack" },
        table(["Déclenché", "Raison"], o.trips.map(t => [dt(t.tripped_at), t.reason])),
        h("div", { class: "row" }, confirmButton("Réarmer les disjoncteurs", "Confirmer le réarmement",
          () => act("/api/trips/clear", {}, r => `${r.cleared} disjoncteur(s) réarmé(s).`), "danger"))), "bad") : null,
    h("div", { class: "grid" },
      card("Finances du mois", h("div", {},
        h("div", { class: "bar-head" }, h("span", { text: "Budget LLM" }), h("span", { class: "muted", text: `${eur(llmUsed)} / ${eur(f.llm_month_ceiling)}` })),
        bar(llmUsed / Math.max(f.llm_month_ceiling.micros, 1), llmUsed / f.llm_month_ceiling.micros > 0.8 ? "warn" : ""),
        h("div", { class: "bar-head" }, h("span", { text: "Enveloppe totale" }), h("span", { class: "muted", text: `${eur(totalUsed)} / ${eur(f.total_month_ceiling)}` })),
        bar(totalUsed / Math.max(f.total_month_ceiling.micros, 1)),
        kv([["LLM engagé", eur(f.llm_month_committed)], ["Réservé en cours", eur(f.llm_month_open_exposure)],
            ["LLM disponible", eur(f.llm_month_available)], ["Réserve de fonctionnement", eur(f.operating_reserve)],
            ["Jours d'autonomie", f.runway_days === null ? "—" : String(Math.round(f.runway_days))],
            ["Revenus vérifiés", eur(f.verified_income_month)],
            ...Object.entries(f.by_objective || {}).map(([k, v]) => [`Dépense · ${LABELS[k] || k}`, eur(v)])]))),
      card(`Répartition des objectifs (${bal.window_days} jours)`, h("div", {}, balRows,
        bal.flags.length ? h("div", { class: "notice bad", text: "À justifier en revue : " + bal.flags.join(" ; ") })
                         : h("p", { class: "muted small", text: "Aucune justification requise." }))),
      card("Tâches", h("div", {}, Object.keys(tasks).length ? table(["Type", "État", "Nombre"],
        o.tasks_by_state.map(r => [LABELS[r.kind] || r.kind, badge(r.state), String(r.n)])) : empty("Aucune tâche."))),
      card("Worker", h("div", { class: "stack" },
        kv([["État", w.running ? (w.stopping ? "arrêt demandé" : "en cours") : "arrêté"],
            ["Mode", w.mode === "continuous" ? "en continu" : w.mode === "until_idle" ? "jusqu'au repos" : "—"],
            ["Cycles", String(w.cycles)], ["Démarré", w.started_at ? dt(w.started_at) : "—"],
            w.error ? ["Erreur", h("span", { class: "badge bad", text: w.error })] : null]),
        w.log.length ? h("div", { class: "log" }, w.log.map(l => h("div", { text: `${dt(l.ts)} — ${l.text}` })))
                     : h("p", { class: "muted small", text: "Aucune activité depuis l'ouverture de l'interface." }))),
      o.blocked_goals.length ? card("Objectifs bloqués", table(["Objectif", "Tranche"],
        o.blocked_goals.map(g => [g.title, g.stage ? `v${g.stage.version} : ${g.stage.spent} sur ${g.stage.stage_max}` : "—"])), "warn") : null,
      o.signals.length ? card("Signaux de pérennité", table(["Quand", "Signal"],
        o.signals.map(s => [dt(s.ts), `${s.payload.signal || ""} : ${s.payload.description || ""}`]))) : null,
      card("Journal chaîné", h("div", { class: "stack" },
        kv([["Événements", o.journal.head ? String(o.journal.head.seq) : "0"],
            ["Tête", o.journal.head ? h("span", { class: "mono", text: o.journal.head.hash.slice(0, 24) + "…" }) : "—"],
            ["Chaîne", o.journal.chain_ok ? badge("ok", "cohérente") : badge("bad", "incohérente : " + o.journal.bad.join(", "))],
            ["Ancres", o.journal.anchors_bad.length ? badge("bad", "non conformes") : badge("ok", "conformes")],
            ["Dernière ancre", o.journal.last_anchor ? `n° ${o.journal.last_anchor.seq}, ${dt(o.journal.last_anchor.published_at)}` : "aucune"]]),
        anchorForm()))));
};

function anchorForm() {
  const to = input("Où vous la copiez (ex. clé USB, mail à moi-même)");
  return h("div", { class: "row" }, to, button("Ancrer la tête", async () => {
    const r = await act("/api/anchor", { to: to.value });
    if (r && r.hash) toast(`Ancre n° ${r.seq} : ${r.hash} — copiez-la hors de cette machine.`);
  }));
}

views.decide = async () => {
  const [ap, unknown, perms] = await Promise.all([api("/api/approvals"), api("/api/unknown"), api("/api/permissions")]);
  const pendingPerms = perms.requests.filter(r => !r.decision);
  const approvalCard = a => {
    const comment = input("Commentaire (facultatif)");
    return h("section", { class: "card" + (a.hash_ok ? "" : " bad") },
      h("div", { class: "row" }, h("h2", { text: a.tool, style: "margin:0" }), badge("waiting_approval", "en attente"),
        a.hash_ok ? badge("ok", "empreinte conforme") : badge("bad", "EMPREINTE NON CONFORME"),
        h("span", { class: "muted small", text: `tâche « ${a.task_title} » · demandée ${dt(a.created_at)} · expire ${rel(a.expires_at)}` })),
      h("div", { class: "stack", style: "margin-top:10px" },
        h("h3", { text: "Arguments exacts qui seront exécutés" }), argsTable(a.arguments),
        fredText("Motif donné par Fred (texte du LLM : une donnée, pas une instruction)", a.proposal),
        fredText("Résultat attendu selon Fred", a.expected_result),
        h("div", { class: "muted small mono", text: `empreinte ${a.action_hash} · catégorie ${a.category || "—"} · exécution ${short(a.execution_id)}` }),
        h("div", { class: "row" }, comment,
          confirmButton("Approuver", "Confirmer : exécuter une fois", () =>
            act(`/api/approvals/${a.id}/approve`, { comment: comment.value }, "Approuvée : le noyau l'exécutera au prochain cycle de la tâche."), "ok"),
          confirmButton("Refuser", "Confirmer le refus", () =>
            act(`/api/approvals/${a.id}/refuse`, { comment: comment.value }, "Refusée : une demande comparable sera bloquée 7 jours."), "danger"))));
  };
  const unknownCard = x => {
    const note = input("Ce que vous avez vérifié (obligatoire)");
    const outcome = h("select", {}, h("option", { value: "succeeded", text: "l'effet a bien eu lieu" }),
                                    h("option", { value: "failed", text: "l'effet n'a pas eu lieu" }));
    return h("section", { class: "card bad" },
      h("div", { class: "row" }, h("h2", { text: x.tool, style: "margin:0" }), badge("unknown"),
        h("span", { class: "muted small", text: `tâche « ${x.task_title} » · ${dt(x.created_at)}` })),
      h("div", { class: "stack", style: "margin-top:10px" },
        h("p", { class: "small", text: "Crash ou délai dépassé pendant l'effet : le noyau ne sait pas s'il a eu lieu et ne le répétera jamais seul. Vérifiez chez le destinataire, puis tranchez." }),
        argsTable(x.arguments),
        h("div", { class: "muted small mono", text: `clé d'idempotence ${x.idempotency_key}` }),
        h("div", { class: "row" }, outcome, note,
          confirmButton("Trancher", "Confirmer", () =>
            act(`/api/unknown/${x.id}/resolve`, { outcome: outcome.value, note: note.value }, "Issue enregistrée."), "primary"))));
  };
  const permCard = r => {
    const evidence = input("Origine de votre décision (ex. « essai d'une semaine »)");
    return h("section", { class: "card" },
      h("div", { class: "row" }, h("h2", { class: "mono", text: r.capability, style: "margin:0" }), badge("proposed", "en attente"),
        h("span", { class: "muted small", text: dt(r.created_at) })),
      h("div", { class: "stack", style: "margin-top:10px" },
        fredText("Justification de Fred", r.justification),
        r.source_refs.length ? h("div", { class: "small muted mono", text: "sources : " + r.source_refs.join(", ") }) : null,
        h("div", { class: "row" }, evidence,
          confirmButton("Accorder", "Confirmer l'accord", () =>
            act("/api/permissions/grant", { capability: r.capability, evidence: evidence.value, request_id: r.id }, "Permission accordée."), "ok"),
          confirmButton("Refuser", "Confirmer le refus", () =>
            act(`/api/permissions/${r.id}/refuse`, { comment: evidence.value }, "Demande refusée (carence de 14 jours)."), "danger"))));
  };
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "À décider" }),
      h("span", { class: "muted small", text: "Le noyau n'agit qu'après votre décision ; une approbation sert une seule fois." })),
    h("div", { class: "section-title" }, "Actions en attente d'approbation", h("span", { class: "count soft", text: ap.pending.length })),
    ap.pending.length ? ap.pending.map(approvalCard) : empty("Aucune action n'attend votre approbation."),
    h("div", { class: "section-title" }, "Issues inconnues à trancher", h("span", { class: "count soft", text: unknown.length })),
    unknown.length ? unknown.map(unknownCard) : empty("Aucune issue inconnue."),
    h("div", { class: "section-title" }, "Demandes de permission", h("span", { class: "count soft", text: pendingPerms.length })),
    pendingPerms.length ? pendingPerms.map(permCard) : empty("Aucune demande de permission en attente."),
    h("div", { class: "section-title" }, "Historique des approbations"),
    ap.history.length ? card(null, table(["Décidée", "Outil", "Tâche", "Décision", "Exécution", "Commentaire"],
      ap.history.map(x => [dt(x.decided_at), x.tool, x.task_title, badge(x.decision),
                           h("span", {}, badge(x.execution_state), x.used_at ? h("span", { class: "muted small", text: " utilisée " + dt(x.used_at) }) : null),
                           x.comment || ""]))) : empty("Aucune décision pour l'instant."));
};

views.goals = async () => {
  const goals = await api("/api/goals");
  const perm = goals.filter(g => g.permanent), others = goals.filter(g => !g.permanent);
  const goalCard = g => h("section", { class: "card" + (g.status === "blocked" ? " warn" : "") },
    h("div", { class: "row" }, h("h2", { text: g.title, style: "margin:0" }), badge(g.status),
      badge("", LABELS[g.goal_domain]), badge("", LABELS[g.kind] || g.kind),
      h("span", { class: "muted small", text: `${g.tasks_done}/${g.tasks} tâche(s) réussie(s) · créé ${dt(g.created_at)}` })),
    h("div", { class: "stack", style: "margin-top:10px" },
      fredText("Raison", g.rationale),
      g.success_criteria || g.stop_criteria ? kv([["Réussite", g.success_criteria || "—"], ["Arrêt", g.stop_criteria || "—"]]) : null,
      g.stage ? h("div", {},
        h("div", { class: "bar-head" }, h("span", { text: `Tranche v${g.stage.version} (${g.stage.decision})` }),
          h("span", { class: "muted", text: `${eur(g.stage.spent)} dépensés sur ${eur(g.stage.stage_max)}` })),
        bar(g.stage.spent / Math.max(g.stage.stage_max, 1), g.stage.remaining < 20000 ? "bad" : "")) : null,
      g.source_refs.length ? h("div", { class: "small muted mono", text: "sources : " + g.source_refs.join(", ") }) : null));
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Objectifs" })),
    h("div", { class: "section-title", text: "Objectifs permanents" }),
    h("div", { class: "grid" }, perm.map(g => card(LABELS[g.goal_domain], h("div", {},
      h("p", { text: g.title }), h("span", { class: "muted small", text: `${g.tasks_done}/${g.tasks} tâche(s) réussie(s)` }))))),
    h("div", { class: "section-title", text: "Objectifs et pistes de Fred" }),
    others.length ? others.map(goalCard) : empty("Fred n'a encore créé aucun objectif."));
};

views.autonomy = async () => {
  const d = await api("/api/autonomy");
  const field = (label, el) => h("label", { class: "field" }, label, el);
  const dateInput = () => h("input", { type: "date" });

  /* objectifs déposés par le propriétaire (variante A du démonstrateur) */
  const g = { title: input("Ce que Fred doit obtenir"), check: input("ex. tests-calc (facultatif)"),
              artifact: input("ex. rapport/etude.md (facultatif)"), rationale: input("Pourquoi (facultatif)"),
              priority: h("input", { type: "number", min: "0", max: "100", placeholder: "70" }) };
  const crit = c => c.type === "check_passed" ? `contrôle « ${c.check} » réussi` : `fichier ${c.path} présent`;
  const goalRows = d.goals.map(x => {
    const reason = input("Raison de l'arrêt");
    const open = ["proposed", "active", "blocked", "waiting_owner"].includes(x.status);
    return [h("span", {}, h("div", { text: x.title }), h("div", { class: "muted small", text: "créé " + dt(x.created_at) })),
      badge(x.status),
      x.criteria.length ? h("div", { class: "small" }, x.criteria.map(c => h("div", { text: crit(c) })))
                        : h("span", { class: "muted small", text: "jugé par vous" }),
      x.evidence.length ? h("div", { class: "small" }, x.evidence.map(e => h("div", {}, badge("passed", LABELS[e.kind] || e.kind), " ", dt(e.at))))
                        : h("span", { class: "muted small", text: "aucune" }),
      String(x.open_tasks),
      open ? h("div", { class: "row" }, reason, confirmButton("Arrêter", "Confirmer l'arrêt", () =>
        act(`/api/goals/${x.id}/stop`, { reason: reason.value }, "Objectif arrêté ; ses tâches ouvertes sont annulées."), "danger small")) : ""];
  });

  /* sandbox */
  const sb = d.sandbox;
  const runRows = sb.runs.map(r => [h("span", { class: "small", text: dt(r.created_at) }),
    h("span", { class: "small", text: r.task_title }), r.check_name ? h("span", { class: "mono", text: r.check_name }) : "—",
    h("details", {}, h("summary", { class: "mono", text: r.argv.join(" ") }),
      h("div", { class: "small muted", text: `dans ${r.cwd} · ${r.files.length} fichier(s) modifié(s)` }),
      r.stdout ? h("pre", { text: r.stdout }) : null, r.stderr ? h("pre", { text: r.stderr }) : null),
    badge(r.status), r.exit_code === null ? "—" : String(r.exit_code), `${r.duration_ms} ms`]);

  /* web */
  const url = input("https://…"), note = input("Pourquoi Fred peut la lire (facultatif)");
  const urlRows = d.web.urls.map(u => [h("span", { class: "mono", text: u.url }), u.note || "—", dt(u.added_at),
    confirmButton("Retirer", "Confirmer", () => act("/api/urls/remove", { url: u.url }, "Adresse retirée."), "danger small")]);
  const readRows = d.web.reads.map(r => [h("span", { class: "small", text: dt(r.created_at) }), LABELS[r.kind] || r.kind,
    h("span", { class: "mono small", text: r.target }), badge(r.status === "ok" ? "ok" : r.status === "refused" ? "refused" : "error", r.status === "ok" ? "ok" : LABELS[r.status] || r.status),
    h("span", { class: "small", text: r.detail || "" }), h("span", { class: "small muted", text: r.task_title })]);

  /* factures */
  const inv = { provider: input("ex. openai"), start: dateInput(), end: dateInput(), amount: input("12,34"),
                currency: input("EUR"), reference: input("Numéro de facture"), evidence: input("Fichier, courriel ou portail d'où elle vient") };
  const invRows = d.invoices.map(r => [r.provider, h("span", { class: "mono small", text: r.reference }),
    h("span", { class: "small", text: `${r.period_start} → ${r.period_end}` }),
    `${(r.invoiced_micros / 1e6).toFixed(2)} ${r.currency}`, eur(r.recorded_micros),
    h("span", { text: (r.gap_micros >= 0 ? "+" : "") + (r.gap_micros / 1e6).toFixed(2) }),
    r.flagged ? badge("blocker", "ÉCART") : badge("ok", "ok")]);

  /* propositions de modification */
  const propRows = d.proposals.map(p => [h("span", { class: "small", text: dt(p.created_at) }),
    h("span", { class: "mono", text: short(p.id) }),
    h("details", {}, h("summary", { text: p.component }),
      kv([["Hypothèse", p.hypothesis], ["Mesure de succès", p.success_metric], ["Coût maximal", eur(p.max_cost_eur_micros)],
          ["Retour arrière si", p.rollback_condition]])),
    badge(p.status), p.tainted ? badge("alert", "contenu externe") : h("span", { class: "muted", text: "non" }),
    p.artifact ? `${p.artifact.files} fichier(s)` : "—",
    p.evaluation ? h("div", {}, badge(p.evaluation.verdict),
      p.evaluation.reasons.length ? h("details", {}, h("summary", { text: `${p.evaluation.reasons.length} motif(s)` }),
        p.evaluation.reasons.map(x => h("div", { class: "small", text: x }))) : null)
      : h("span", { class: "muted small", text: p.status === "submitted" ? "à évaluer" : "—" })]);

  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Autonomie productive" }),
      h("span", { class: "muted small", text: "Phase 3 : sandbox, web, objectifs vérifiés par le noyau, factures, propositions de modification" })),

    card("Déposer un objectif", h("div", { class: "stack" },
      h("div", { class: "form-grid" }, field("Titre", g.title), field("Contrôle sandbox à réussir", g.check),
        field("Fichier à produire", g.artifact)),
      h("div", { class: "form-grid" }, field("Raison", g.rationale), field("Priorité (0-100)", g.priority),
        confirmButton("Déposer", "Confirmer le dépôt", () => act("/api/goals/add", {
          title: g.title.value, check: g.check.value.trim(), artifact: g.artifact.value.trim(),
          rationale: g.rationale.value, priority: g.priority.value },
          r => `Objectif ${short(r.goal_id)} actif ; tâche de planification prête.`), "primary")),
      h("p", { class: "muted small", text: "Les critères (contrôle ou fichier) sont vérifiés par le noyau, sans LLM : " +
        "un contrôle ne compte que s'il passe d'un échec à une réussite dans la sandbox." }))),
    card(`Objectifs de projet (${d.goals.length})`, d.goals.length
      ? table(["Objectif", "État", "Critères", "Preuves", "Tâches ouvertes", ""], goalRows) : empty("Aucun objectif de projet.")),

    card("Sandbox", h("div", { class: "stack" },
      h("div", { class: "row" }, badge(sb.available ? "ok" : "failed", sb.available ? "disponible" : "indisponible"),
        h("span", { class: "small", text: sb.reason }), h("span", { class: "muted small mono", text: sb.image || "" })),
      h("p", { class: "muted small", text: "Conteneur sans réseau, non root, lecture seule hors de /work, ressources bornées." }),
      sb.runs.length ? table(["Quand", "Tâche", "Contrôle", "Commande", "Statut", "Code", "Durée"], runRows)
                     : empty("Aucune exécution."))),

    card("Lectures web", h("div", { class: "stack" },
      h("p", { class: "muted small", text: `Fournisseur : ${d.web.provider === "simulated" ? "simulé (pages de test locales)" : d.web.provider}. ` +
        "Tout contenu lu contamine le cycle : plus d'effet externe, de délégation ni de dépense jusqu'à la fin du cycle." }),
      readRows.length ? table(["Quand", "Type", "Cible", "Statut", "Détail", "Tâche"], readRows) : empty("Aucune lecture."))),
    card("Adresses que Fred peut lire sans les avoir trouvées", h("div", { class: "stack" },
      h("div", { class: "form-grid" }, field("Adresse", url), field("Note", note),
        confirmButton("Autoriser", "Confirmer", () => act("/api/urls/add", { url: url.value, note: note.value },
          r => `Adresse autorisée : ${r.url}`), "primary")),
      urlRows.length ? table(["Adresse", "Note", "Ajoutée", ""], urlRows) : empty("Aucune adresse."))),

    card("Factures des fournisseurs", h("div", { class: "stack" },
      h("div", { class: "form-grid" }, field("Fournisseur", inv.provider), field("Début", inv.start), field("Fin", inv.end),
        field("Montant", inv.amount), field("Devise", inv.currency)),
      h("div", { class: "form-grid" }, field("Référence", inv.reference), field("Justificatif", inv.evidence),
        confirmButton("Enregistrer", "Confirmer", () => act("/api/invoices/add", {
          provider: inv.provider.value, start: inv.start.value, end: inv.end.value, amount: inv.amount.value,
          currency: inv.currency.value, reference: inv.reference.value, evidence: inv.evidence.value }, "Facture enregistrée."), "primary")),
      h("p", { class: "muted small", text: "Rapprochement avec les coûts enregistrés par le noyau ; un écart au-delà de la tolérance devient un signal de pérennité et une alerte." }),
      invRows.length ? table(["Fournisseur", "Référence", "Période", "Facturé", "Enregistré", "Écart", ""], invRows) : empty("Aucune facture."))),

    card("Propositions de modification de Fred", h("div", { class: "stack" },
      h("p", { class: "muted small", text: "Lecture seule ici. L'évaluation et le déploiement passent par le superviseur " +
        "(fred-admin change evaluate / deploy), hors de portée de Fred et de cette interface." }),
      propRows.length ? table(["Quand", "Id", "Composant", "État", "Web", "Fichiers", "Verdict du superviseur"], propRows)
                      : empty("Aucune proposition."))));
};

views.tasks = async () => {
  const tasks = await api("/api/tasks");
  const detail = state.task ? await api(`/api/tasks/${state.task}`).catch(() => null) : null;
  const rows = tasks.map(t => [badge(t.state), LABELS[t.kind] || t.kind, t.title,
    t.goal_title ? h("span", { class: "small", text: t.goal_title }) : h("span", { class: "muted", text: "—" }),
    String(t.priority), h("span", { class: "small", text: ["ready", "retry_wait"].includes(t.state) ? rel(t.run_after) : dt(t.updated_at) })]);
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Tâches" }), h("span", { class: "muted small", text: "Cliquez une ligne pour le détail." })),
    detail ? taskDetail(detail) : null,
    card(null, tasks.length ? table(["État", "Type", "Titre", "Objectif", "Priorité", "Quand"], rows, i => ({
      class: "clickable" + (state.task === tasks[i].id ? " selected" : ""),
      onclick: () => { state.task = state.task === tasks[i].id ? null : tasks[i].id; render(); window.scrollTo(0, 0); } }))
      : empty("Aucune tâche.")));
};

function taskDetail(d) {
  const t = d.task;
  return h("section", { class: "card" },
    h("div", { class: "row" }, h("h2", { text: t.title, style: "margin:0" }), badge(t.state), badge("", LABELS[t.kind] || t.kind),
      h("span", { class: "row", style: "margin-left:auto" }, button("Fermer", () => { state.task = null; render(); }, "small"))),
    h("div", { class: "stack", style: "margin-top:10px" },
      kv([["Objectif", t.goal_title || "—"], ["Profil", t.profile], ["Priorité", String(t.priority)],
          ["Tentatives", String(t.attempt)], ["Créée", full(t.created_at)], ["Prochain passage", full(t.run_after)],
          t.last_error ? ["Dernière erreur", h("span", { class: "badge bad", text: t.last_error })] : null,
          ["Identifiant", h("span", { class: "mono", text: t.id })]]),
      t.payload && t.payload.instructions ? fredText("Instructions", t.payload.instructions) : null,
      t.payload && t.payload.acceptance_artifact ? kv([["Contrôle d'acceptation", h("span", { class: "mono", text: t.payload.acceptance_artifact })]]) : null,
      h("h3", { text: `Cycles (${d.cycles.length})` }),
      d.cycles.length ? table(["Début", "Issue", "Appels LLM", "Outils", "Coût", "Résumé"], d.cycles.map(c =>
        [dt(c.started_at), c.outcome ? badge(c.outcome === "progress" ? "ok" : c.outcome === "error" ? "failed" : "", c.outcome) : badge("running"),
         String(c.llm_calls), String(c.tool_calls), eur(c.cost_eur_micros), h("span", { class: "small", text: c.summary || "" })])) : empty("Aucun cycle."),
      h("h3", { text: `Actions (${d.executions.length})` }),
      d.executions.length ? table(["Quand", "Outil", "État", "Arguments", "Résultat ou motif"], d.executions.map(x =>
        [dt(x.created_at), h("span", { class: "mono", text: x.tool }), badge(x.state),
         h("details", {}, h("summary", { text: "voir" }), h("pre", { text: json(x.arguments) })),
         h("span", { class: "small", text: x.resolution || x.policy_reason || (x.result_ref || "").slice(0, 300) })])) : empty("Aucune action."),
      d.artifacts.length ? [h("h3", { text: "Documents produits" }), table(["Nom", "Empreinte", "Créé"],
        d.artifacts.map(a => [h("span", { class: "mono", text: a.name }), h("span", { class: "mono small", text: a.content_hash.slice(0, 16) + "…" }), dt(a.created_at)]))] : null,
      d.experience ? [h("h3", { text: "Expérience" }), h("div", {}, badge(d.experience.outcome), " ", d.experience.summary)] : null));
}

views.memory = async () => {
  const q = state.memoryQuery;
  const data = await api(`/api/memory?q=${encodeURIComponent(q)}&profile=${encodeURIComponent(state.memoryProfile)}`);
  const query = input("Rechercher dans la mémoire (ex. relecture note)", q);
  const profile = h("select", {}, ["planning", "reflection", "development", "research"].map(p =>
    h("option", { value: p, text: p, selected: p === state.memoryProfile })));
  const go = () => { state.memoryQuery = query.value.trim(); state.memoryProfile = profile.value; render(); };
  query.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
  const item = m => {
    const status = m.status, isCandidate = status === "candidate" && m.id;
    const evidence = isCandidate ? input("Pourquoi vous le validez") : null;
    const refs = m.sources || m.source_refs || [];
    return h("section", { class: "card" + ((m.conflict_with && m.conflict_with.length) || (m.contradicts && m.contradicts.length) ? " warn" : "") },
      h("div", { class: "row" }, badge(m.kind), badge(status), m.provenance === "external" ? badge("warn", "contenu externe") : null,
        m.score !== undefined ? h("span", { class: "muted small", text: `score ${m.score}` }) : null,
        m.created_at ? h("span", { class: "muted small", text: dt(m.created_at) }) : null,
        h("span", { class: "muted small mono", text: m.ref || short(m.id) })),
      h("p", { style: "margin-top:8px", text: m.content }),
      refs.length ? h("div", { class: "small muted mono", text: "sources : " + refs.join(", ") }) : null,
      m.conflict_with && m.conflict_with.length ? h("div", { class: "small", text: "⚠ Contredit : " + m.conflict_with.join(", ") + " — les deux sont présentés, aucun n'est retenu d'office." }) : null,
      m.contradicts && m.contradicts.length ? h("div", { class: "small", text: "⚠ Contredit " + m.contradicts.map(short).join(", ") }) : null,
      m.duplicates && m.duplicates.length ? h("div", { class: "small muted", text: "Même contenu aussi en " + m.duplicates.join(", ") }) : null,
      isCandidate ? h("div", { class: "row", style: "margin-top:8px" }, evidence,
        confirmButton("Valider", "Confirmer la validation", () =>
          act(`/api/memory/${m.id}/validate`, { evidence: evidence.value }, "Souvenir validé."), "ok")) : null);
  };
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Mémoire" }),
      h("span", { class: "muted small", text: "Faits, leçons et procédures citent leurs sources ; les contradictions restent visibles." })),
    card(null, h("div", { class: "row" }, query, profile, button("Rechercher", go, "primary"),
      q ? button("Tout afficher", () => { state.memoryQuery = ""; render(); }) : null)),
    data.mode === "recall" ? h("p", { class: "muted small", text: `Rappel (profil ${data.profile}) : ${data.items.length} élément(s), ${data.tokens}/${data.budget} tokens` + (data.dropped ? `, ${data.dropped} écarté(s) faute de place` : "") }) : null,
    data.items.length ? data.items.map(item) : empty(q ? "Aucun souvenir ne correspond." : "Mémoire vide."));
};

views.learning = async () => {
  const d = await api("/api/learning");
  const EV = { llm_escalated: "escalade", escalation_breaker: "disjoncteur d'escalade", memory_promoted: "promue",
               memory_refuted: "réfutée", memory_status_refused: "promotion refusée" };
  const procRows = d.procedures.map(p => [badge(p.kind), h("span", { class: "small", text: p.content }),
    `${p.successes} / ${p.failures}`, String(p.success_roots), String(p.recent_failures),
    p.eligible ? badge("ok", "promouvable") : h("span", { class: "muted small", text: "à l'essai" })]);
  const factRows = d.to_validate.map(m => [badge(m.kind), h("span", { class: "small", text: m.content }),
    m.provenance === "external" ? badge("warn", "contenu externe") : h("span", { class: "muted small", text: m.provenance }),
    h("span", { class: "small", text: dt(m.created_at) }), h("span", { class: "mono small", text: short(m.id) })]);
  const evRows = d.events.map(e => [h("span", { class: "small", text: dt(e.ts) }),
    badge(e.kind === "llm_escalated" || e.kind === "memory_promoted" ? "info" : "warn", EV[e.kind] || e.kind),
    h("span", { class: "mono small", text: e.kind === "llm_escalated" ? `${e.payload.from} → ${e.payload.to} (${e.payload.trigger || ""})`
      : e.kind === "escalation_breaker" ? `${e.payload.profile} : ${e.payload.last_24h}/${e.payload.cap} sur 24 h`
      : short(e.payload.memory_id) + (e.payload.reason ? " — " + e.payload.reason : "") })]);
  const r = d.memory_eval;
  const arm = a => a ? `${a.verified_successes}/${a.cases} réussites vérifiées · ${a.llm_calls} appels · ` +
    `${eur(a.cost_eur_micros)} · ${a.cost_per_success_eur_micros === null ? "—" : eur(a.cost_per_success_eur_micros)} par réussite` : "—";
  const sv = d.supervisor;
  const capRows = sv ? sv.caps.map(c => [LABELS[c.goal_domain] || c.goal_domain, `${c.tier} (${c.label})`,
    eur(c.max_stage_eur_micros), `${c.successes}/${c.outcomes}`]) : [];
  const egRows = sv ? sv.egress_requests.map(x => [h("span", { class: "mono", text: x.destination }), x.kind, String(x.attempts),
    h("span", { class: "small", text: dt(x.last_seen) }), h("span", { class: "small", text: x.last_reason })]) : [];

  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Apprentissage et évaluation" }),
      h("span", { class: "muted small", text: "Phase 4 : procédures promues sur preuves, escalade bornée, mesures faites hors de Fred" })),
    card(`Procédures et leçons à l'essai (${d.procedures.length})`, h("div", { class: "stack" },
      h("p", { class: "muted small", text: "Promues seules après 2 applications réussies dans 2 tâches racines différentes, " +
        "et deux fois plus de réussites que d'échecs ; une réussite exige une preuve du noyau postérieure à l'application." }),
      procRows.length ? table(["Type", "Contenu", "Réussites / échecs", "Tâches racines", "Échecs récents (3)", ""], procRows)
                      : empty("Aucune procédure à l'essai."))),
    card(`Faits et hypothèses à valider par vous (${d.to_validate.length})`, h("div", { class: "stack" },
      h("p", { class: "muted small", text: "Fred ne peut pas les promouvoir lui-même. Validation dans l'onglet Mémoire." }),
      factRows.length ? table(["Type", "Contenu", "Provenance", "Créé", "Id"], factRows) : empty("Rien à valider."))),
    card("Mesure de la mémoire (avec / sans)", r ? (r.error ? empty(r.error) : h("div", { class: "stack" },
      kv([["Rapport", h("span", { class: "mono small", text: `${r.file} (${dt(r.at)})` })], ["LLM", r.llm],
          ["Règle (écrite avant)", r.rule], ["Avec la mémoire", arm(r.with_memory)], ["Sans la mémoire", arm(r.without_memory)],
          ["Verdict", r.gain ? badge("ok", "gain mesuré") : badge("warn", "pas de gain mesuré")]]),
      r.warning ? h("p", { class: "small", text: "⚠ " + r.warning }) : null))
      : empty("Aucune mesure : lancez `python -m fred eval memory`.")),
    card("Escalades et promotions récentes", evRows.length ? table(["Quand", "Événement", "Détail"], evRows)
      : empty("Aucun événement.")),
    card("Établi par le superviseur", sv ? h("div", { class: "stack" },
      h("p", { class: "muted small", text: "Copie de lecture. La vue de confiance reste `fred-admin performance` et " +
        "`fred-admin autodeploy`, hors de portée de Fred." }),
      table(["Domaine", "Palier", "Tranche max", "Réussites vérifiées"], capRows),
      kv([["Passerelle, 24 h", `${sv.gateway_24h.ok} appel(s), ${sv.gateway_24h.refused} refus, ${eur(sv.gateway_24h.cost)}`],
          ["Déploiement automatique", sv.auto_deploy ? (sv.auto_deploy.isolation === "verified" ? badge("ok", "isolement vérifié")
            : h("span", {}, badge("warn", "verrouillé"), " ", h("span", { class: "small", text: sv.auto_deploy.isolation_evidence || "isolement non vérifié" }))) : "—"]]),
      egRows.length ? table(["Destination", "Type", "Tentatives", "Dernière", "Motif"], egRows)
                    : h("p", { class: "muted small", text: "Aucune sortie demandée sans règle." }))
      : empty("Schéma du superviseur de phase 4 absent (fred-admin init).")));
};

views.delegation = async () => {
  const d = await api("/api/delegation");
  const l = d.limits;
  const profiles = { research: "recherche", development: "développement", reflection: "réflexion", memory: "mémoire" };
  const names = list => list.length ? list.join(", ") : "aucune";
  const mandate = m => h("section", { class: "card" },
    h("div", { class: "row" }, badge(m.status), m.untrusted_content ? badge("waiting_owner", "a lu du contenu externe") : null,
      m.status !== "active" && !m.collected_at ? badge("info", "pas encore remis") : null,
      h("span", { class: "muted small", text: dt(m.created_at) })),
    h("div", { class: "stack", style: "margin-top:8px" },
      fredText("Objectif confié", m.objective),
      kv([["Pour la tâche", m.parent_title], ["Critères", m.acceptance_criteria], ["Profil", profiles[m.profile] || m.profile],
          ["Outils accordés", names(m.capabilities)],
          m.refused_capabilities.length ? ["Outils refusés", names(m.refused_capabilities)] : null,
          ["Coût", `${eur(m.cost_eur_micros)} sur ${eur(m.budget_eur_micros)}`],
          ["Appels au modèle", `${m.llm_calls} sur ${m.max_llm_calls}`], ["Échéance", full(m.deadline)],
          m.reason && m.status !== "succeeded" ? ["Motif", m.reason] : null]),
      m.output ? h("details", {}, h("summary", { text: "Résultat affirmé par le sous-agent" }), h("pre", { text: json(m.output) })) : null));
  const roots = d.roots_today.map(r => [r.title, eur(r.spent), String(r.mandates),
    bar(d.per_day_eur_micros ? r.spent / d.per_day_eur_micros : 0, d.per_day_eur_micros && r.spent > l.root_alert_share * d.per_day_eur_micros ? "warn" : "")]);
  const refusals = d.refusals.map(e => [h("span", { class: "small", text: dt(e.ts) }), profiles[e.payload.profile] || "—",
    h("span", { class: "small", text: e.payload.reason })]);
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Délégation" }),
      h("span", { class: "muted small", text: `Sous-agents : ${l.max_active_per_task} mandats actifs au plus par tâche, ` +
        `${l.max_active_total} en tout, aucun effet externe, aucune délégation en cascade.` })),
    d.mandates.length ? d.mandates.map(mandate) : card("Mandats", empty("Aucun mandat : Fred n'a encore rien délégué.")),
    card("Coût du jour par tâche racine, mandats compris", roots.length
      ? table(["Tâche", "Engagé ou réservé", "Mandats", "Part du budget LLM du jour"], roots) : empty("Aucune dépense aujourd'hui.")),
    card("Délégations refusées", refusals.length ? table(["Quand", "Profil", "Motif"], refusals) : empty("Aucun refus.")));
};

views.causes = async () => {
  const d = await api("/api/causes");
  const OUT = { gone: "disparaît", persists: "persiste", invalid: "mesure inutilisable", unstable: "instable", missing: "non exécuté" };
  const STATUS = { open: ["waiting_owner", "pas encore départagé"], established: ["ok", "cause établie par une expérience"],
                   replaced: ["warn", "remplacé par un problème plus récent"] };
  const TRIAL = { running: "en cours", conclusive: "concluante", undecided: "rien de départagé",
                  inconclusive: "mesure inutilisable", aborted: "abandonnée" };
  const VERDICT = { supported: ["ok", "établie"], refuted: ["refuted", "écartée"] };
  const trial = e => h("details", {},
    h("summary", {}, `Expérience du ${dt(e.created_at)} `, badge(e.status, TRIAL[e.status]),
      e.untrusted ? badge("waiting_owner", "après une lecture externe") : null, e.reason ? ` ${e.reason}` : ""),
    h("div", { class: "stack", style: "margin-top:8px" },
      kv([["Mesure", h("span", { class: "mono small", text: `${e.argv.join(" ")}  (dans ${e.cwd})` })],
          ["Répétitions", `${e.replays} par bras`],
          ["Symptôme présent si affiché", e.symptom_text], ["Mesure complète si affiché", e.done_text]]),
      table(["Bras", "Seul changement", "Prédit", "Observé"], e.arms.map(a => [a.arm ? `variante ${a.arm}` : "témoin",
        a.arm ? h("div", {}, h("div", { class: "small", text: `${a.factor} (${a.path})` }),
          h("pre", { class: "small", text: `- ${a.old_text}\n+ ${a.new_text}` })) : "rien",
        a.predictions ? Object.entries(a.predictions).sort().map(([k, v]) => `${k} : ${OUT[v]}`).join(", ") : "persiste",
        (OUT[a.observed] || a.observed) + (a.seen ? " (état déjà vu avant la panne)" : "")]))));
  const tried = p => Object.values(p.tried).reduce((n, x) => n + x, 0);
  const problem = p => h("section", { class: "card" },
    h("div", { class: "row" }, badge(...STATUS[p.status]), p.untrusted ? badge("waiting_owner", "écrit après une lecture externe") : null,
      h("span", { class: "muted small", text: dt(p.created_at) })),
    h("div", { class: "stack", style: "margin-top:8px" },
      fredText("Problème constaté", p.statement), kv([["Pour la tâche", p.task]]),
      table(["", "Cause proposée", "Verdict", "Motif"], p.hypotheses.map(x => [x.label, x.cause,
        x.verdict ? badge(...VERDICT[x.verdict]) : badge("hypothesis"), h("span", { class: "small", text: x.reason || "" })])),
      p.experiments.length ? p.experiments.map(trial) : h("p", { class: "muted small", text: "Aucune expérience : ces causes restent des hypothèses." }),
      tried(p) > p.experiments.length ? h("p", { class: "muted small", text: `et ${tried(p) - p.experiments.length} autre(s) expérience(s) plus ancienne(s)` }) : null));
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Causes" }),
      h("span", { class: "muted small", text: "Fred propose des causes et leurs prédictions ; la base mesure et rend le verdict. Sans expérience, une cause reste une hypothèse." })),
    d.problems.length ? d.problems.map(problem) : card("Problèmes", empty("Aucune cause recherchée pour l'instant.")));
};

views.skills = async () => {
  const d = await api("/api/skills");
  const STATE = { draft: ["running", "en cours d'écriture"], submitted: ["waiting_owner", "soumise au superviseur"], abandoned: ["abandoned", "abandonnée"],
                  withdrawn: ["withdrawn", "retirée avant service"], replaced: ["withdrawn", "remplacée"], suspended: ["bad", "suspendue"], retired: ["withdrawn", "retirée"] };
  const BUILD = { testing: "essais en cours", refused: "refusé au contrôle statique", failed: "essais en échec", passed: "essais réussis", error: "essais interrompus" };
  const VERDICT = { passed: ["ok", "acceptée"], needs_review: ["warn", "à relire par vous"], rejected: ["rejected", "rejetée"] };
  const BY = { owner: "vous", supervisor_policy: "le superviseur", fred: "Fred", database: "la base, après trop d'échecs" };
  const LEVEL = { none: ["bad", "non prouvé"], container: ["warn", "conteneur"], gvisor: ["ok", "gVisor"] };
  const skill = v => {
    const reason = input("Raison");
    const stop = (how, label, done) => confirmButton(label, "Confirmer", () => act("/api/skills/end", { name: v.name, how, reason: reason.value }, done), "danger small");
    return h("section", { class: "card" },
      h("div", { class: "row" }, h("strong", { class: "mono", text: `${v.name} v${v.number}` }),
        v.active ? badge("ok", "en service") : badge(...STATE[v.ended || v.state]), v.verdict ? badge(...VERDICT[v.verdict]) : null,
        v.untrusted ? badge("waiting_owner", "écrite après une lecture externe") : null, h("span", { class: "muted small", text: dt(v.created_at) })),
      h("div", { class: "stack", style: "margin-top:8px" },
        fredText("Ce qu'elle fait", v.description), fredText("Pourquoi", v.need),
        kv([["Pour la tâche", v.task], ["Essais", v.builds ? `${v.builds}, dernier : ${BUILD[v.build_status]}` : "aucun"],
            v.build_reason ? ["Motif de l'échec", v.build_reason] : null,
            v.reasons && v.reasons.length ? ["Superviseur", v.reasons.join(" ; ")] : null,
            v.active_from ? ["Mise en service", `${full(v.active_from)}, par ${BY[v.decided_by]}`] : null,
            v.ended ? ["Fin de service", `${full(v.active_to)}, par ${BY[v.ended_by]}${v.end_reason ? " : " + v.end_reason : ""}`] : null,
            ["Utilisations", v.uses ? `${v.uses}, dont ${v.failures} en échec` : "aucune"]]),
        h("details", {}, h("summary", { text: "Schémas, cas d'essai et code" }),
          h("pre", { text: `entrée : ${json(v.input_schema)}\nsortie : ${json(v.output_schema)}` }),
          table(["Entrée", "Résultat attendu"], v.cases.map(c => [h("span", { class: "mono small", text: JSON.stringify(c.input) }), h("span", { class: "mono small", text: JSON.stringify(c.expected) })])),
          v.code ? h("pre", { text: v.code }) : null),
        v.active ? h("div", { class: "row" }, reason, stop("suspended", "Suspendre", "Compétence suspendue."), stop("retired", "Retirer", "Compétence retirée.")) : null,
        !v.active && v.state === "submitted" && !v.ended ? h("p", { class: "muted small", text: `Évaluer puis mettre en service : fred-admin skill evaluate ${v.id.slice(0, 8)}, fred-admin skill activate ${v.id.slice(0, 8)}` }) : null));
  };
  const i = d.isolation;
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Compétences" }),
      h("span", { class: "muted small", text: "Calculs écrits par Fred : cahier des charges figé avant le code, essais jugés par la base, mise en service par le superviseur ou par vous, exécution toujours en sandbox." })),
    card("Isolement de la sandbox", i ? h("div", { class: "stack" },
      h("div", { class: "row" }, badge(...LEVEL[i.level]), h("span", { class: "muted small", text: `éprouvé le ${full(i.created_at)} (${i.runner}${i.runtime ? ", " + i.runtime : ""})` })),
      i.escaped.length ? h("div", { class: "notice bad", text: `Tentatives d'évasion réussies : ${i.escaped.join(", ")}. Aucune compétence n'est exécutée.` })
        : h("p", { class: "small", text: `${Object.keys(i.attempts).length} tentatives d'évasion, toutes bloquées.` })) : empty("Pas encore éprouvé : il le sera avant la première exécution.")),
    d.versions.length ? d.versions.map(skill) : card("Compétences", empty("Fred n'a encore écrit aucune compétence.")));
};

views.experiences = async () => {
  const items = await api("/api/experiences");
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Expériences" }),
      h("span", { class: "muted small", text: "Construites par le noyau à la fin de chaque tâche, sans LLM ; Fred en tire des leçons en revue." })),
    items.length ? items.map(e => h("section", { class: "card" },
      h("div", { class: "row" }, badge(e.outcome), e.learned ? badge("ok", "leçon tirée") : badge("", "pas encore de leçon"),
        h("span", { class: "muted small", text: dt(e.created_at) })),
      h("p", { style: "margin-top:8px", text: e.summary }),
      kv([["Attendu", e.expected], ["Observé", e.observed]]))) : empty("Aucune expérience pour l'instant."));
};

views.files = async () => {
  const data = await api("/api/files");
  const content = state.file ? await api(`/api/files/content?path=${encodeURIComponent(state.file)}`).catch(e => ({ error: e.message })) : null;
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Fichiers" }),
      h("span", { class: "muted small", text: "Espace de travail de Fred (var/workspace) et messages envoyés par le canal simulé (var/outgoing)." })),
    h("div", { class: "split" },
      card(`Espace de travail (${data.workspace.length})`, data.workspace.length ? h("div", { class: "file-list" },
        data.workspace.map(f => h("button", { type: "button", class: state.file === f.path ? "active" : "",
          onclick: () => { state.file = f.path; render(); } }, `${f.path}  ·  ${f.bytes} o  ·  ${dt(f.modified)}`))) : empty("Aucun fichier.")),
      card(state.file ? state.file : "Contenu", content ? (content.error ? h("div", { class: "notice bad", text: content.error }) : h("pre", { text: content.content }))
                                                       : h("p", { class: "muted", text: "Choisissez un fichier." }))),
    card(`Messages envoyés (${data.outgoing.length})`, data.outgoing.length ? table(["Envoyé", "À", "Objet", "Texte", "Clé"],
      data.outgoing.map(m => [dt(m.sent_at), m.to, m.subject, h("span", { class: "small", text: m.body }), h("span", { class: "mono small", text: m.idempotency_key })]))
      : empty("Aucun message envoyé.")));
};

views.outbox = async () => {
  const items = await api("/api/outbox" + (state.outboxAll ? "?all=1" : ""));
  const unread = items.filter(m => !m.read_at).length;
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Messages de Fred" }),
      h("div", { class: "row" },
        button(state.outboxAll ? "Masquer les lus" : "Afficher aussi les lus", () => { state.outboxAll = !state.outboxAll; render(); }),
        unread ? button(`Tout marquer comme lu (${unread})`, () => act("/api/outbox/read", {}, r => `${r.marked} message(s) marqué(s) comme lu(s).`), "primary") : null)),
    items.length ? items.map(m => h("section", { class: "card" + (m.read_at ? "" : (m.kind === "blocker" ? " bad" : m.kind === "approval_request" ? " warn" : "")) },
      h("div", { class: "row" }, badge(m.kind), h("span", { class: "muted small", text: full(m.created_at) }),
        m.read_at ? h("span", { class: "muted small", text: "lu " + dt(m.read_at) }) : badge("info", "non lu"),
        h("span", { class: "row", style: "margin-left:auto" },
          m.kind === "approval_request" ? button("Ouvrir « À décider »", () => { location.hash = "decide"; }, "small") : null,
          m.read_at ? null : button("Marquer lu", () => act("/api/outbox/read", { id: m.id }), "small"))),
      h("p", { style: "margin-top:8px", text: m.body }))) : empty(state.outboxAll ? "Aucun message." : "Aucun message non lu."));
};

views.journal = async () => {
  const items = await api(`/api/journal?tail=${state.journalTail}`);
  const o = state.overview;
  const tail = h("select", { onchange: e => { state.journalTail = Number(e.target.value); render(); } },
    [50, 100, 200, 500].map(n => h("option", { value: n, text: `${n} derniers`, selected: n === state.journalTail })));
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Journal chaîné" }),
      h("div", { class: "row" }, o ? (o.journal.chain_ok ? badge("ok", "chaîne cohérente") : badge("bad", "chaîne incohérente")) : null, tail)),
    card(null, anchorForm()),
    card(null, table(["N°", "Quand", "Acteur", "Événement", "Détail"], items.map(e => [
      h("span", { class: "mono", text: e.seq }), h("span", { class: "small", text: dt(e.ts) }), badge(e.actor === "owner" ? "ok" : e.actor === "llm" ? "info" : "", e.actor),
      h("span", { class: "mono small", text: e.kind }),
      h("details", {}, h("summary", { text: JSON.stringify(e.payload).slice(0, 90) }), h("pre", { text: json(e.payload) }))]))));
};

views.permissions = async () => {
  const data = await api("/api/permissions");
  const capability = input("effect:network_read ou tool:web_search");
  const evidence = input("Origine de la décision");
  const active = data.grants.filter(g => g.active), inactive = data.grants.filter(g => !g.active);
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Permissions" }),
      h("span", { class: "muted small", text: "Interdits quoi qu'il arrive : " + (data.forbidden.join(", ") || "—") })),
    card("Accorder une capacité", h("div", { class: "stack" },
      h("div", { class: "form-grid" }, h("label", { class: "field" }, "Capacité", capability), h("label", { class: "field" }, "Origine", evidence),
        confirmButton("Accorder", "Confirmer l'accord", () =>
          act("/api/permissions/grant", { capability: capability.value.trim(), evidence: evidence.value }, "Permission accordée."), "primary")),
      h("p", { class: "muted small", text: "Un effet externe (external_write) reste soumis à votre approbation à chaque fois, même accordé." }))),
    card(`Permissions actives (${active.length})`, active.length ? table(["Capacité", "Origine", "Accordée", ""], active.map(g => {
      const reason = input("Raison du retrait");
      return [h("span", { class: "mono", text: g.capability }), g.evidence, dt(g.granted_at),
        h("div", { class: "row" }, reason, confirmButton("Révoquer", "Confirmer", () =>
          act(`/api/grants/${g.id}/revoke`, { reason: reason.value }, "Permission révoquée."), "danger small"))];
    })) : empty("Aucune permission active.")),
    inactive.length ? card(`Permissions retirées (${inactive.length})`, table(["Capacité", "Retirée", "Raison"],
      inactive.map(g => [h("span", { class: "mono", text: g.capability }), dt(g.revoked_at || g.expires_at), g.revoke_reason || "expirée"]))) : null,
    card("Demandes de Fred", data.requests.length ? table(["Quand", "Capacité", "Justification", "Décision"], data.requests.map(r =>
      [dt(r.created_at), h("span", { class: "mono", text: r.capability }), h("span", { class: "small", text: r.justification }),
       r.decision ? badge(r.decision) : button("Décider", () => { location.hash = "decide"; }, "small")])) : empty("Aucune demande.")));
};

views.health = async () => {
  const checks = await api("/api/health");
  const failed = checks.filter(c => c.level === "échec"), warn = checks.filter(c => c.level === "avertissement");
  return h("div", {},
    h("div", { class: "page-head" }, h("h1", { text: "Santé" }),
      failed.length ? badge("bad", `${failed.length} invariant(s) violé(s)`) : warn.length ? badge("warn", `${warn.length} point(s) d'attention`) : badge("ok", "conforme")),
    card(null, table(["", "Contrôle", "Détail"], checks.map(c => [
      badge(c.level === "ok" ? "ok" : c.level, c.level === "ok" ? "OK" : c.level), c.name, h("span", { class: "small muted", text: c.ok ? "" : c.detail })]))),
    h("p", { class: "muted small", text: "À consulter après un test de longue durée : il vérifie baux, revue unique, enveloppes, budgets, journal et ancres." }));
};

/* ---------- rendu et rafraîchissement ---------- */

let rendering = false, again = false;
async function render() {
  if (rendering) { again = true; return; }
  rendering = true;
  try {
    do {
      again = false;
      renderNav();
      const tab = state.tab;
      let node;
      try { node = await (views[tab] || views.dashboard)(); }
      catch (e) { node = h("div", { class: "notice bad", text: e.message }); }
      if (tab === state.tab) main.replaceChildren(node);
      else again = true;                                     /* onglet changé pendant le chargement */
    } while (again);
  } finally { rendering = false; }
}

function userBusy() {
  const a = document.activeElement;
  if (a && main.contains(a) && ["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName)) return true;
  if ([...main.querySelectorAll("input[type=text], input[type=date], input[type=number], textarea")]
        .some(i => i.value.trim())) return true;
  if (main.querySelector("button.armed, details[open]")) return true;
  const sel = window.getSelection();
  return !!(sel && sel.toString() && main.contains(sel.anchorNode));
}

async function refresh(force) {
  try {
    state.overview = await api("/api/overview");
  } catch (e) {
    state.overview = null;
    renderTop();
    renderNav();
    main.replaceChildren(h("div", { class: "notice bad", text: e.message }));
    return;
  }
  renderTop();
  renderNav();
  if (force || !userBusy()) await render();
}

window.addEventListener("hashchange", () => {
  state.tab = location.hash.slice(1) || "dashboard";
  render();
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
});

/* onglet du navigateur redevenu visible : données fraîches tout de suite, sans attendre 5 s */
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(false); });

refresh(true);
setInterval(() => { if (!document.hidden) refresh(false); }, 5000);
