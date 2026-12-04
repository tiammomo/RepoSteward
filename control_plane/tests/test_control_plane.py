"""End-to-end tests covering all 8 RepoSteward Control Plane invariants."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.main import create_app
from fastapi.testclient import TestClient


class TestRepoStewardControlPlane(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rs-test-"))
        self.app = create_app(
            db_path=self.tmp / "ledger.sqlite3",
            demo_dir=self.tmp / "demo_repo",
            auto_seed=True,
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_spa_and_overview_bootstrapped(self) -> None:
        r_index = self.client.get("/")
        self.assertEqual(r_index.status_code, 200)
        self.assertIn("RepoSteward", r_index.text)

        ov = self.client.get("/api/v1/overview").json()
        self.assertEqual(ov["stats"]["workspaces"], 1)
        self.assertEqual(ov["stats"]["tasks"], 1)
        self.assertEqual(ov["stats"]["stale_workspaces"], 0)

    def test_ast_evidence_and_stale_on_diff_flow(self) -> None:
        ws = self.client.get("/api/v1/workspaces").json()["items"][0]
        detail = self.client.get(f"/api/v1/workspaces/{ws['id']}").json()
        self.assertGreater(detail["total_symbols"], 3)
        ev_id = detail["symbols"][0]["evidence_id"]
        self.assertTrue(ev_id.startswith("code:"))

        ev = self.client.get(f"/api/v1/workspaces/{ws['id']}/evidence/{ev_id}").json()
        self.assertEqual(ev["status"], "current_source")
        self.assertTrue(len(ev["lines"]) > 0)

        # Mutate demo repo -> immediately becomes stale
        mut = self.client.post(
            f"/api/v1/workspaces/{ws['id']}/demo-mutate", json={"mode": "drift"}
        )
        self.assertEqual(mut.status_code, 200)
        self.assertEqual(mut.json()["freshness"]["status"], "stale")

        # Re-scan restores current
        scan = self.client.post(f"/api/v1/workspaces/{ws['id']}/scan")
        self.assertEqual(scan.status_code, 200)
        self.assertEqual(scan.json()["freshness"], "current")

    def test_context_pack_fail_loud_and_trimming(self) -> None:
        task_id = self.client.get("/api/v1/tasks").json()["items"][0]["id"]

        # Required items overflow -> 422 Fail-Loud
        r_over = self.client.get(
            f"/api/v1/tasks/{task_id}/context-preview?token_budget=100"
        )
        self.assertEqual(r_over.status_code, 422)
        self.assertEqual(r_over.json()["error"]["code"], "context_budget_overflow")

        # Tight budget -> optional items omitted with retrieval_clues
        r_tight = self.client.get(
            f"/api/v1/tasks/{task_id}/context-preview?token_budget=750"
        )
        self.assertEqual(r_tight.status_code, 200)
        pack = r_tight.json()
        self.assertLessEqual(pack["tokens_used"], 750)
        self.assertGreater(pack["omitted_count"], 0)
        self.assertEqual(pack["retrieval_clues"][0]["reason"], "budget_exhausted")

        # Export immutable handoff
        r_ho = self.client.post(
            f"/api/v1/tasks/{task_id}/handoffs",
            json={"client_name": "codex", "token_budget": 2400},
        )
        self.assertEqual(r_ho.status_code, 201)
        self.assertEqual(len(r_ho.json()["pack"]["pack_digest"]), 64)

    def test_checkpoint_optimistic_lock_and_idempotency(self) -> None:
        task = self.client.get("/api/v1/tasks").json()["items"][0]
        task_id = task["id"]
        rev = task["revision"]
        snap = task["gate"]["live_snapshot_digest"]

        payload = {
            "expected_revision": rev,
            "expected_snapshot": snap,
            "idempotency_key": "test-cp-1",
            "client_name": "codex",
            "completed": ["step 1"],
            "remaining": ["step 2"],
            "next_action": "verify",
        }
        r1 = self.client.post(f"/api/v1/tasks/{task_id}/checkpoints", json=payload)
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["revision"], rev + 1)
        self.assertFalse(d1["replayed"])
        self.assertFalse(d1["verified"])
        self.assertFalse(d1["grants_publication_authority"])

        # Exact replay -> same revision, replayed=True
        r2 = self.client.post(f"/api/v1/tasks/{task_id}/checkpoints", json=payload)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["replayed"])
        self.assertEqual(r2.json()["revision"], rev + 1)

        # Stale revision -> 409 conflict
        r_stale = self.client.post(
            f"/api/v1/tasks/{task_id}/checkpoints",
            json={**payload, "idempotency_key": "test-cp-2"},
        )
        self.assertEqual(r_stale.status_code, 409)
        self.assertEqual(r_stale.json()["error"]["code"], "stale_revision")

        # Wrong snapshot -> 409 conflict
        r_snap = self.client.post(
            f"/api/v1/tasks/{task_id}/checkpoints",
            json={
                **payload,
                "expected_revision": rev + 1,
                "expected_snapshot": "0" * 64,
                "idempotency_key": "test-cp-3",
            },
        )
        self.assertEqual(r_snap.status_code, 409)
        self.assertEqual(r_snap.json()["error"]["code"], "snapshot_drifted")

    def test_four_state_delivery_gate_and_isolated_sandbox_verification(self) -> None:
        task = self.client.get("/api/v1/tasks").json()["items"][0]
        task_id = task["id"]
        ws_id = task["workspace_id"]

        # Even though agent_claimed_done=True, PR publish must be blocked without independent verification!
        r_block = self.client.post(f"/api/v1/tasks/{task_id}/gate/publish-pr", json={})
        self.assertEqual(r_block.status_code, 403)

        # Run real isolated sandbox unittest verification
        r_ver = self.client.post(
            f"/api/v1/tasks/{task_id}/verify", json={"profile_name": "unittest-suite"}
        )
        self.assertEqual(r_ver.status_code, 201)
        self.assertEqual(r_ver.json()["run"]["status"], "passed")
        self.assertEqual(r_ver.json()["run"]["exit_code"], 0)
        self.assertTrue(r_ver.json()["gate"]["can_publish_pr"])

        # Publish PR
        r_pub = self.client.post(
            f"/api/v1/tasks/{task_id}/gate/publish-pr",
            json={"pr_url": "https://github.com/demo/repo/pull/104"},
        )
        self.assertEqual(r_pub.status_code, 200)
        self.assertTrue(r_pub.json()["stages"]["published"])

        # Merge before owner review -> blocked!
        r_merge_block = self.client.post(f"/api/v1/tasks/{task_id}/gate/merge", json={})
        self.assertEqual(r_merge_block.status_code, 403)

        # Owner review attestation
        r_rev = self.client.post(
            f"/api/v1/tasks/{task_id}/gate/owner-review",
            json={"reviewer": "tiammomo", "note": "LGTM"},
        )
        self.assertEqual(r_rev.status_code, 200)
        self.assertTrue(r_rev.json()["can_merge"])

        # Mutate source 1 byte -> Stale-on-Diff immediately blocks merge!
        self.client.post(
            f"/api/v1/workspaces/{ws_id}/demo-mutate", json={"mode": "drift"}
        )
        r_merge_stale = self.client.post(f"/api/v1/tasks/{task_id}/gate/merge", json={})
        self.assertEqual(r_merge_stale.status_code, 403)

        # Re-verify against drifted snapshot -> unlocks merge cleanly!
        r_ver2 = self.client.post(
            f"/api/v1/tasks/{task_id}/verify", json={"profile_name": "unittest-suite"}
        )
        self.assertEqual(r_ver2.status_code, 201)
        r_merge_ok = self.client.post(f"/api/v1/tasks/{task_id}/gate/merge", json={})
        self.assertEqual(r_merge_ok.status_code, 200)
        self.assertEqual(r_merge_ok.json()["current_stage"], "merged")

    def test_mcp_scoped_bridge_boundaries(self) -> None:
        ws = self.client.get("/api/v1/workspaces").json()["items"][0]
        task_id = self.client.get("/api/v1/tasks").json()["items"][0]["id"]

        # Valid project + understanding read
        r_proj = self.client.post(
            "/api/v1/mcp/invoke",
            json={
                "workspace_id": ws["id"],
                "expected_scope_digest": ws["scope_digest"],
                "tool": "project",
                "args": {},
            },
        )
        self.assertEqual(r_proj.status_code, 200)

        r_und = self.client.post(
            "/api/v1/mcp/invoke",
            json={
                "workspace_id": ws["id"],
                "tool": "understanding",
                "args": {"query": "paginate"},
            },
        )
        self.assertEqual(r_und.status_code, 200)
        self.assertGreater(r_und.json()["total_matched"], 0)

        # Arbitrary shell command blocked (403)
        r_shell = self.client.post(
            "/api/v1/mcp/invoke",
            json={
                "workspace_id": ws["id"],
                "tool": "verification",
                "args": {"command": "whoami"},
            },
        )
        self.assertEqual(r_shell.status_code, 403)
        self.assertEqual(r_shell.json()["error"]["code"], "arbitrary_command_blocked")

        # Read-only boundary violation on understanding blocked (403)
        r_ro = self.client.post(
            "/api/v1/mcp/invoke",
            json={
                "workspace_id": ws["id"],
                "tool": "understanding",
                "args": {"trigger_scan": True},
            },
        )
        self.assertEqual(r_ro.status_code, 403)
        self.assertEqual(r_ro.json()["error"]["code"], "read_only_boundary")

        # Scope digest mismatch blocked (409)
        r_scope = self.client.post(
            "/api/v1/mcp/invoke",
            json={
                "workspace_id": ws["id"],
                "expected_scope_digest": "bad-digest",
                "tool": "operation",
                "args": {"task_id": task_id},
            },
        )
        self.assertEqual(r_scope.status_code, 409)

    def test_end_to_end_issue_triage_auto_iteration_and_real_git_pr_merge(self) -> None:
        ws = self.client.get("/api/v1/workspaces").json()["items"][0]

        # 1. Auto-triage seeded issues & verify AST mapping + duplicate detection
        triage = self.client.post(
            f"/api/v1/workspaces/{ws['id']}/issues/auto-triage"
        ).json()
        self.assertGreaterEqual(triage["triaged"], 4)
        self.assertGreaterEqual(triage["duplicates_found"], 1)
        iss105 = next(i for i in triage["items"] if i["external_number"] == 105)
        self.assertIn("order_service/pricing.py", iss105["affected_files"])

        # 2. Promote human-reviewed Issue #105 into Task + real feature branch
        promo = self.client.post(
            f"/api/v1/issues/{iss105['id']}/promote",
            json={"reviewed_by": "tiammomo", "create_branch": True},
        )
        self.assertEqual(promo.status_code, 200)
        task_id = promo.json()["task_id"]
        self.assertTrue(promo.json()["branch"].startswith("rs/issue-105-"))

        # 3. Run automated iteration loop (patches pricing.py + test_order_service.py + runs isolated unittest)
        it_resp = self.client.post(
            f"/api/v1/tasks/{task_id}/iterate",
            json={
                "engine": "deterministic",
                "profile_name": "unittest-suite",
                "max_iterations": 2,
            },
        )
        self.assertEqual(it_resp.status_code, 201)
        it_data = it_resp.json()
        self.assertEqual(it_data["status"], "succeeded")
        self.assertIn("order_service/pricing.py", it_data["steps"][0]["edited_files"])
        self.assertTrue(it_data["gate"]["can_publish_pr"])

        # 4. Generate PR draft & submit real Git commit + Local Git PR
        draft = self.client.get(f"/api/v1/tasks/{task_id}/pr-draft").json()
        self.assertIn("verification:", draft["pr_body"])
        pr_resp = self.client.post(
            f"/api/v1/tasks/{task_id}/pr/submit",
            json={
                "commit_message": draft["commit_message"],
                "pr_title": draft["pr_title"],
                "pr_body": draft["pr_body"],
                "mode": "local_git",
            },
        )
        self.assertEqual(pr_resp.status_code, 201)
        self.assertTrue(len(pr_resp.json()["commit_sha"]) >= 7)
        self.assertTrue(pr_resp.json()["gate"]["stages"]["published"])

        # 5. Owner review attestation + real git merge --no-ff
        self.client.post(
            f"/api/v1/tasks/{task_id}/gate/owner-review",
            json={"reviewer": "tiammomo", "note": "Verified coupon floor"},
        )
        mg_resp = self.client.post(f"/api/v1/tasks/{task_id}/gate/merge", json={})
        self.assertEqual(mg_resp.status_code, 200)
        self.assertTrue(mg_resp.json()["merged"])
        self.assertTrue(len(mg_resp.json()["merge_sha"]) >= 7)
        self.assertEqual(mg_resp.json()["gate"]["current_stage"], "merged")

        # 6. Verify linked Issue #105 is automatically marked resolved
        issues_after = self.client.get(
            f"/api/v1/issues?workspace_id={ws['id']}"
        ).json()["items"]
        iss105_after = next(i for i in issues_after if i["external_number"] == 105)
        self.assertEqual(iss105_after["triage_status"], "resolved")
        self.assertEqual(iss105_after["state"], "closed")

        # 7. Verify settings persistence & secret masking
        s_put = self.client.put(
            "/api/v1/settings",
            json={
                "llm_base_url": "https://api.deepseek.com/v1",
                "llm_model": "deepseek-chat",
                "llm_api_key": "sk-test-secret-123456",
                "github_token": "__KEEP__",
                "default_reviewer": "tiammomo",
            },
        ).json()
        self.assertTrue(s_put["llm_api_key_set"])
        self.assertNotIn("secret", s_put["llm_api_key_masked"])

    def test_pr_readiness_secret_blocker_and_safe_task_rollback(self) -> None:
        ws = self.client.get("/api/v1/workspaces").json()["items"][0]
        task = self.client.get("/api/v1/tasks").json()["items"][0]
        repo = Path(ws["repo_path"])
        target = repo / "order_service" / "pricing.py"

        # Inject a high-confidence fake token into working diff
        original = target.read_text(encoding="utf-8")
        target.write_text(
            original + '\nLEAKED_TOKEN = "ghp_1234567890abcdefghij123456"\n',
            encoding="utf-8",
        )
        # Re-scan & verify so delivery gate passes, isolating PR readiness blocker
        self.client.post(f"/api/v1/workspaces/{ws['id']}/scan")
        self.client.post(
            f"/api/v1/tasks/{task['id']}/verify",
            json={"profile_name": "unittest-suite"},
        )

        rd = self.client.get(f"/api/v1/tasks/{task['id']}/pr-readiness").json()
        self.assertFalse(rd["ready_to_submit"])
        self.assertTrue(any("密钥" in b for b in rd["blockers"]))

        # Commit/PR submission MUST be hard-blocked with 403
        sub = self.client.post(
            f"/api/v1/tasks/{task['id']}/pr/submit", json={"mode": "local_git"}
        )
        self.assertEqual(sub.status_code, 403)

        # Safe rollback wipes uncommitted leak & restores clean readiness
        rb = self.client.post(f"/api/v1/tasks/{task['id']}/rollback")
        self.assertEqual(rb.status_code, 200)
        self.assertTrue(rb.json()["rolled_back"])
        rd_after = self.client.get(f"/api/v1/tasks/{task['id']}/pr-readiness").json()
        self.assertTrue(rd_after["ready_to_submit"])
        self.assertEqual(rd_after["blockers"], [])

    def test_sse_streaming_auto_iteration(self) -> None:
        ws = self.client.get("/api/v1/workspaces").json()["items"][0]
        self.client.post(f"/api/v1/workspaces/{ws['id']}/issues/auto-triage")
        issues = self.client.get(f"/api/v1/issues?workspace_id={ws['id']}").json()[
            "items"
        ]
        iss106 = next(i for i in issues if i["external_number"] == 106)
        promo = self.client.post(
            f"/api/v1/issues/{iss106['id']}/promote",
            json={"reviewed_by": "tiammomo", "create_branch": True},
        ).json()
        task_id = promo["task_id"]

        events: list[dict] = []
        with self.client.stream(
            "GET",
            f"/api/v1/tasks/{task_id}/iterate/stream?engine=deterministic&profile_name=unittest-suite&max_iterations=2",
        ) as resp:
            self.assertEqual(resp.status_code, 200)
            for line in resp.iter_lines():
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))

        names = [e["event"] for e in events]
        self.assertIn("init", names)
        self.assertIn("context_ready", names)
        self.assertIn("planned", names)
        self.assertIn("patched", names)
        self.assertIn("checkpoint_saved", names)
        self.assertIn("verifying", names)
        self.assertIn("round_complete", names)
        self.assertEqual(names[-1], "finished")
        self.assertEqual(events[-1]["result"]["status"], "succeeded")

    def test_batch_maintenance_planner_conflict_waves_and_batch_triage(self) -> None:
        ws = self.client.get("/api/v1/workspaces").json()["items"][0]
        res = self.client.post(f"/api/v1/workspaces/{ws['id']}/batch-triage")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertGreaterEqual(body["triaged_count"], 3)

        plan = self.client.get(
            f"/api/v1/workspaces/{ws['id']}/batch-plan?wip_limit=3&max_parallel=2"
        ).json()
        self.assertEqual(len(plan["batch_digest"]), 64)
        self.assertEqual(plan["wip"]["wip_limit"], 3)
        self.assertGreaterEqual(len(plan["waves"]), 1)
        # Ensure no wave schedules two issues sharing an affected file
        for wave in plan["waves"]:
            seen_files: set[str] = set()
            for item in wave["items"]:
                item_files = set(item["affected_files"])
                self.assertEqual(seen_files & item_files, set())
                seen_files |= item_files

    def test_repo_health_audit_agents_md_generation_and_connectivity_diag(self) -> None:
        ws = self.client.get("/api/v1/workspaces").json()["items"][0]
        h = self.client.get(f"/api/v1/workspaces/{ws['id']}/health").json()
        self.assertEqual(len(h["checks"]), 8)
        self.assertGreaterEqual(h["score"], 75)
        self.assertFalse(h["can_generate_agents_md"])

        # Link a fresh minimal repo lacking AGENTS.md and auto-generate it
        bare_repo = self.tmp / "bare_project"
        bare_repo.mkdir()
        (bare_repo / "app.py").write_text(
            "def hello() -> str:\n    return 'hi'\n", encoding="utf-8"
        )
        linked = self.client.post(
            "/api/v1/workspaces",
            json={"name": "bare-proj", "repo_path": str(bare_repo)},
        ).json()
        h_before = self.client.get(f"/api/v1/workspaces/{linked['id']}/health").json()
        self.assertTrue(h_before["can_generate_agents_md"])

        gen = self.client.post(
            f"/api/v1/workspaces/{linked['id']}/generate-agents-md"
        ).json()
        self.assertTrue(gen["created"])
        self.assertTrue((bare_repo / "AGENTS.md").is_file())
        self.assertGreaterEqual(gen["health"]["score"], h_before["score"] + 15)

        # Connectivity diagnostic & filtered audit query
        diag = self.client.post("/api/v1/settings/test").json()
        self.assertTrue(diag["llm"]["ok"])
        audit = self.client.get(
            "/api/v1/audit?entity_type=workspace&q=generate_agents_md"
        ).json()
        self.assertGreaterEqual(len(audit["items"]), 1)


if __name__ == "__main__":
    unittest.main()
