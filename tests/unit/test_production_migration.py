from contextlib import closing
from pathlib import Path
import runpy
import sqlite3

import pytest

from control_plane.storage import SQLiteStore

ROOT = Path(__file__).resolve().parents[2]


def test_merge_preserves_both_independent_audit_chains(tmp_path):
    module = runpy.run_path(str(ROOT / "deployment/backup/merge-control-plane.py"))
    oracle = tmp_path / "oracle.db"
    pi = tmp_path / "pi.db"
    for path, name in ((oracle, "oracle"), (pi, "pi")):
        store = SQLiteStore(str(path))
        store.issue_token(name, "external-brain", "owner", {"nodes:read"})
        store.append_audit({"operation": "fixture", "target_resource": name})
    candidate = tmp_path / "candidate.db"
    counts = module["merge"](oracle, pi, candidate)
    assert counts["clients"] == counts["tokens"] == counts["imported_pi_audit"] == 1
    with (
        closing(sqlite3.connect(candidate)) as result,
        closing(sqlite3.connect(pi)) as original,
    ):
        assert result.execute("SELECT * FROM imported_pi_audit").fetchall() == (
            original.execute("SELECT * FROM audit_events").fetchall()
        )
        assert module["snapshot"]["verify_audit_chain"](result)
    with pytest.raises(ValueError, match="refusing|Refusing"):
        module["merge"](oracle, pi, candidate)


def test_merge_stops_on_conflicting_client_identity(tmp_path):
    module = runpy.run_path(str(ROOT / "deployment/backup/merge-control-plane.py"))
    oracle = tmp_path / "oracle.db"
    pi = tmp_path / "pi.db"
    for path, identity in ((oracle, "owner"), (pi, "other")):
        SQLiteStore(str(path)).issue_token("same", "external-brain", identity, {"nodes:read"})
    output = tmp_path / "candidate.db"
    with pytest.raises(ValueError, match="clients=1"):
        module["merge"](oracle, pi, output)
    assert not output.exists()
    plan = module["plan"](oracle, pi)
    assert plan["conflicts"] == {"clients": 1}
    assert plan["additions"]["tokens"] == 1
