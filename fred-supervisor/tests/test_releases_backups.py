"""Versions (copie de base immuable), sauvegardes et exercice de restauration (SV-11), migrations (AM-08)."""

from __future__ import annotations

import os
import stat

import pytest

from fred_supervisor import backups, releases

from conftest import FRED_REPO, one


def test_snapshot_of_fred_matches_freds_own_tree_hash(conn, s):
    from fred.tools import selfmod
    h = releases.snapshot(conn, s.with_(fred_repo=FRED_REPO))
    assert h == selfmod.tree_hash(selfmod.files_of(FRED_REPO))          # même contrat des deux côtés
    assert {n: releases.get_pointer(conn, n) for n in ("base", "active", "last_healthy")} == \
        {"base": h, "active": h, "last_healthy": h}
    sample = releases.path_of(s, h) / "src" / "fred" / "cli.py"
    assert not os.stat(sample).st_mode & stat.S_IWRITE                   # version en lecture seule


class _Res:
    def __init__(self, code, out=""):
        self.returncode, self.stdout, self.stderr = code, out, ""


def test_owner_activation_needs_a_healthy_release_and_keeps_the_fallback(conn, s, fake_repo):
    from fred_supervisor import deploy
    base = releases.snapshot(conn, s.with_(fred_repo=fake_repo))
    (fake_repo / "src" / "fred" / "calc.py").write_text("def add(a, b):\n    return a + b  # v2\n", encoding="utf-8")
    new = releases.snapshot(conn, s.with_(fred_repo=fake_repo), note="v2")
    seen = []
    with pytest.raises(deploy.DeployError, match="santé"):
        deploy.activate_release(conn, s, new[:8], check=lambda cmd, env: _Res(1, "1 invariant(s) violé(s)."))
    assert releases.get_pointer(conn, "active") == base                  # échec : rien ne change
    res = deploy.activate_release(conn, s, new[:8], check=lambda cmd, env: seen.append((cmd, env)) or _Res(0))
    assert res["changed"] and releases.get_pointer(conn, "active") == new
    assert releases.get_pointer(conn, "last_healthy") == base            # repli inchangé
    cmd, env = seen[0]
    assert str(releases.path_of(s, new) / "src") in cmd and env["FRED_DB_NAME"] == s.db_name
    assert one(conn, "SELECT actor FROM supervisor.registry WHERE kind = 'release_activated'") == "owner"
    with pytest.raises(releases.ReleaseError):
        deploy.activate_release(conn, s, "abc", check=lambda cmd, env: _Res(0))   # préfixe trop court


def test_base_copy_is_immutable_and_tampering_is_detected(conn, s, fake_repo):
    base = releases.snapshot(conn, s.with_(fred_repo=fake_repo))
    (fake_repo / "src" / "fred" / "calc.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
    other = releases.snapshot(conn, s.with_(fred_repo=fake_repo), note="modifiée")
    assert other != base and releases.get_pointer(conn, "base") == base
    with pytest.raises(releases.ReleaseError):
        releases.set_pointer(conn, "base", other)
    victim = releases.path_of(s, base) / "src" / "fred" / "calc.py"
    os.chmod(victim, stat.S_IWRITE)
    victim.write_text("# falsifié\n", encoding="utf-8")
    with pytest.raises(releases.ReleaseError):
        releases.load(s, base)


def test_sv11_backup_then_restore_drill(conn, s):
    conn.execute("""INSERT INTO memory_records (kind, status, provenance, content)
                    VALUES ('fact', 'validated', 'external', 'souvenir à préserver')""")
    from fred.core import tasks
    tasks.ensure_open_review(conn)                                 # une base de Fred déjà démarrée
    base = releases.snapshot(conn, s.with_(fred_repo=FRED_REPO))
    m = backups.backup(conn, s, reason="test")
    assert m["integrity"]["tables"]["memory_records"]["count"] == 1
    res = backups.restore_drill(conn, s, health_cmd=backups.release_health_cmd(s, releases.path_of(s, base)))
    assert res["integrity_diffs"] == [], res
    assert res["health"]["returncode"] == 0, res["health"]["output"]
    assert res["ok"]
    assert one(conn, "SELECT count(*) FROM pg_database WHERE datname LIKE 'fred_drill_%%'") == 0   # base jetable
    assert one(conn, "SELECT payload->>'ok' FROM supervisor.registry WHERE kind = 'restore_drill'") == "true"


def test_am08_additive_migration_keeps_integrity_destructive_change_is_seen(conn, s):
    before = backups.integrity_export(conn)
    conn.execute("ALTER TABLE tasks ADD COLUMN note_future text")                 # migration additive
    assert backups.compare(before, backups.integrity_export(conn)) == []          # pas de faux retour arrière
    conn.execute("""INSERT INTO memory_records (kind, status, provenance, content)
                    VALUES ('fact', 'candidate', 'fred', 'nouveau')""")
    diffs = backups.compare(before, backups.integrity_export(conn))
    assert diffs and diffs[0].startswith("memory_records")


def test_restore_drill_reports_a_corrupted_backup(conn, s):
    m = backups.backup(conn, s)
    (s.backups / m["ref"]).write_bytes(b"pas une sauvegarde")
    res = backups.restore_drill(conn, s)
    assert res["ok"] is False and "pg_restore" in res["error"]
