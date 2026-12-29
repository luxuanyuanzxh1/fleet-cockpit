#!/usr/bin/env python3
"""Audit the Book Codex failover policy without making model requests."""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import model_benchmarks as bench
import model_evaluation as evaluation
import model_failover as failover


def book_audit():
    snapshot = bench.snapshot()
    state = failover.public_state(snapshot["cohorts"], snapshot["public"], snapshot["models"],
                                  evaluation.snapshot(snapshot["models"]))
    client = state["client"]
    key = client.get("provider"), client.get("model"), client.get("effort")
    members = failover.active_stack_members(failover.codex_proxy_state())
    eligible = [target for row in state["mappings"] if (row["provider"], row["model"], row["effort"]) == key
                for target in row["targets"] if target["provider"] in members]
    groups = state["public_peers"]
    declared = bench.read_document(failover.POLICY).get("mappings") or []
    desktop = state["desktop"]
    scene = next((s for s in desktop["scenarios"] if s["id"] == desktop["default_scenario"]), {})
    current_wire = failover.continuity.wire_name(client.get("model", ""))
    desktop_targets = [t for r in scene.get("rows", []) if (r["wire_model"], r["effort"]) == (current_wire, client.get("effort"))
                       for t in r["targets"]]
    return {
        "book_client": client, "local_adapter": state["adapter"],
        "policy_mappings_declared": len(declared), "effective_mapping_groups": len(state["mappings"]),
        "current_eligible_targets": desktop_targets if desktop["active"] else eligible,
        "desktop_active": desktop["active"], "desktop_default_scenario": desktop["default_scenario"],
        "desktop_coverage": {s["id"]: sum(bool(r["targets"]) for r in s["rows"]) for s in desktop["scenarios"]},
        "public_candidate_groups": len(groups),
        "public_candidate_groups_by_domain": dict(sorted(Counter(row["domain"] for row in groups).items())),
        "public_candidate_groups_for_current_model": [
            row for row in groups if (row["model"], row["effort"]) == key[1:]
        ],
        "current_model_review": state["review"],
        "prior_synthetic_receipt": state["synthetic_check"],
        "current_ready": bool(desktop_targets if desktop["active"] else client.get("active") and eligible and state["adapter"]["single_attempt"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-ready", action="store_true", help="Exit 2 when the current model has no executable backup")
    parser.add_argument("--self-test", action="store_true", help="Exercise the local HTTP replay regression suite")
    args = parser.parse_args()
    if args.self_test:
        for suite in ("test_model_failover.py", "test_codex_continuity.py"):
            test = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", str(ROOT / "tests"),
                                   "-p", suite], cwd=ROOT, check=False)
            if test.returncode:
                return test.returncode
    result = book_audit()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if args.require_ready and not result["current_ready"] else 0


if __name__ == "__main__":
    sys.exit(main())
