#!/usr/bin/env python3
"""Unit tests for resource-watch using temp HOME and fake samples only."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "resource-watch" / "resource_watch.py"
DOC_PATH = ROOT / "docs" / "resource-watch.md"

_SPEC = importlib.util.spec_from_file_location("resource_watch", MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
rw = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = rw
_SPEC.loader.exec_module(rw)

GIB = 1024 * 1024 * 1024


def make_sample(
    *,
    ts: str = "2026-11-06T12:00:00Z",
    cpus: int = 10,
    mem_total_gib: int = 32,
    swap_total_gib: int = 8,
    avail_gib: float = 16.0,
    swap_used_gib: float = 0.5,
    pressure: str = "normal",
    processes: list[dict] | None = None,
    git_locks: list[dict] | None = None,
    disk_paths: list[dict] | None = None,
    os_name: str = "macos",
) -> dict:
    return {
        "timestamp": ts,
        "machine": {
            "cpus": cpus,
            "memory_total_bytes": int(mem_total_gib * GIB),
            "swap_total_bytes": int(swap_total_gib * GIB),
            "os": os_name,
        },
        "memory": {
            "available_bytes": int(avail_gib * GIB),
            "swap_used_bytes": int(swap_used_gib * GIB),
            "pressure": pressure,
        },
        "processes": processes or [],
        "git_locks": git_locks or [],
        "disk_paths": disk_paths or [],
    }


class ResourceWatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.state_dir = self.home / ".local" / "state" / "groundwork" / "resource-watch"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
        }

    def run_cli(self, *args: str, stdin_text: str | None = None, env: dict | None = None):
        return subprocess.run(
            [sys.executable, "-I", str(MODULE_PATH), *args],
            input=stdin_text,
            env=env or self.env,
            capture_output=True,
            text=True,
        )

    def test_finding_contract_validation(self):
        valid = {
            "finding": "High CPU on indexer",
            "evidence": "35% of 10 CPUs vs 2% baseline",
            "severity": "high",
            "next_step": "Inspect PID 42 with ps.",
        }
        self.assertEqual(rw.validate_finding(valid), [])
        r = self.run_cli("check-finding", "-", stdin_text=json.dumps(valid))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        bad = {"finding": "Missing fields", "severity": "critical"}
        errors = rw.validate_finding(bad)
        self.assertGreaterEqual(len(errors), 3)
        r_bad = self.run_cli("check-finding", "-", stdin_text=json.dumps(bad))
        self.assertEqual(r_bad.returncode, 1)

    def test_cpu_baseline_and_drift_relative_to_machine(self):
        # Record 4 calm baseline samples where mds_stores uses 0.2 cores on a 10-CPU machine (2%).
        for i in range(4):
            sample = make_sample(
                ts=f"2026-11-06T12:{i * 5:02d}:00Z",
                cpus=10,
                processes=[
                    {
                        "pid": 100,
                        "name": "mds_stores",
                        "cpu_seconds": 200.0 + i * 60.0,
                        "elapsed_seconds": 1000.0 + i * 300.0,
                        "rss_bytes": int(0.5 * GIB),
                        "category": "os_daemon",
                    }
                ],
            )
            rep = rw.record_and_report(sample, state_dir=self.state_dir)
            self.assertEqual(rep["findings"], [])

        # Spike to 3.5 cores on 10 CPUs (35% of machine CPU) -> high severity drift.
        spike = make_sample(
            ts="2026-11-06T12:25:00Z",
            cpus=10,
            processes=[
                {
                    "pid": 100,
                    "name": "mds_stores",
                    "cpu_seconds": 7000.0,
                    "elapsed_seconds": 2000.0,
                    "rss_bytes": int(0.5 * GIB),
                    "category": "os_daemon",
                }
            ],
        )
        rep = rw.record_and_report(spike, state_dir=self.state_dir)
        cpu_findings = [f for f in rep["findings"] if f["category"] == "process_cpu_drift"]
        self.assertEqual(len(cpu_findings), 1)
        self.assertEqual(cpu_findings[0]["severity"], "high")
        self.assertEqual(rw.validate_finding(cpu_findings[0]), [])
        self.assertIn("10 CPUs", cpu_findings[0]["evidence"])

        # Same 2 cores on a 32-CPU machine (6.25%) vs 4-CPU machine (50%) differs in severity.
        small_dir = self.home / "small-machine"
        large_dir = self.home / "large-machine"
        for i in range(3):
            base_proc = [{"pid": 50, "name": "worker", "cpu_seconds": 50.0, "elapsed_seconds": 1000.0, "rss_bytes": int(0.2 * GIB)}]
            rw.record_and_report(make_sample(ts=f"2026-11-06T12:{i * 5:02d}:00Z", cpus=4, processes=base_proc), state_dir=small_dir)
            rw.record_and_report(make_sample(ts=f"2026-11-06T12:{i * 5:02d}:00Z", cpus=32, processes=base_proc), state_dir=large_dir)

        two_cores = [{"pid": 50, "name": "worker", "cpu_seconds": 2000.0, "elapsed_seconds": 1000.0, "rss_bytes": int(0.2 * GIB)}]
        rep_small = rw.record_and_report(make_sample(ts="2026-11-06T12:20:00Z", cpus=4, processes=two_cores), state_dir=small_dir)
        rep_large = rw.record_and_report(make_sample(ts="2026-11-06T12:20:00Z", cpus=32, processes=two_cores), state_dir=large_dir)
        self.assertEqual(rep_small["findings"][0]["severity"], "high")
        self.assertEqual(rep_large["findings"][0]["severity"], "warn")

    def test_rss_growth_drift(self):
        for i in range(3):
            sample = make_sample(
                ts=f"2026-11-06T12:{i * 5:02d}:00Z",
                mem_total_gib=32,
                processes=[
                    {
                        "pid": 200,
                        "name": "helper-app",
                        "cpu_seconds": 10.0,
                        "elapsed_seconds": 1000.0,
                        "rss_bytes": int(1.0 * GIB),
                    }
                ],
            )
            rw.record_and_report(sample, state_dir=self.state_dir)

        # RSS grows from 1 GiB (3.1%) to 8 GiB (25% of 32 GiB RAM) -> high.
        grown = make_sample(
            ts="2026-11-06T12:20:00Z",
            mem_total_gib=32,
            processes=[
                {
                    "pid": 200,
                    "name": "helper-app",
                    "cpu_seconds": 12.0,
                    "elapsed_seconds": 1300.0,
                    "rss_bytes": int(8.0 * GIB),
                }
            ],
        )
        rep = rw.record_and_report(grown, state_dir=self.state_dir)
        rss_findings = [f for f in rep["findings"] if f["category"] == "process_rss_drift"]
        self.assertEqual(len(rss_findings), 1)
        self.assertEqual(rss_findings[0]["severity"], "high")
        self.assertEqual(rw.validate_finding(rss_findings[0]), [])

    def test_leftover_processes_and_stale_git_locks(self):
        sample = make_sample(
            processes=[
                {
                    "pid": 301,
                    "name": "vitest",
                    "cpu_seconds": 40.0,
                    "elapsed_seconds": 600.0,
                    "rss_bytes": int(0.8 * GIB),
                    "category": "test_runner",
                    "lane_state": "finished",
                },
                {
                    "pid": 302,
                    "name": "chromium",
                    "cpu_seconds": 120.0,
                    "elapsed_seconds": 9000.0,
                    "rss_bytes": int(4.0 * GIB),
                    "category": "headless_browser",
                    "lane_state": "orphaned",
                },
            ],
            git_locks=[
                {"path": "/tmp/fake-repo/.git/index.lock", "age_seconds": 2400, "has_live_holder": False},
                {"path": "/tmp/fake-repo/.git/refs.lock", "age_seconds": 300, "has_live_holder": False},
                {"path": "/tmp/fake-repo/.git/live.lock", "age_seconds": 2400, "has_live_holder": True},
            ],
        )
        rep = rw.record_and_report(sample, state_dir=self.state_dir)
        cats = {(f["category"], f["severity"]) for f in rep["findings"]}
        self.assertIn(("leftover_process", "warn"), cats)
        self.assertIn(("leftover_process", "high"), cats)
        self.assertIn(("stale_git_lock", "high"), cats)
        self.assertIn(("stale_git_lock", "warn"), cats)
        # Live holder lock must not be flagged.
        self.assertFalse(any("live.lock" in f["finding"] for f in rep["findings"]))

    def test_disk_usage_and_swap_trends(self):
        for i in range(3):
            sample = make_sample(
                ts=f"2026-11-06T12:{i * 5:02d}:00Z",
                mem_total_gib=32,
                swap_total_gib=8,
                avail_gib=14.0,
                swap_used_gib=0.5,
                disk_paths=[
                    {
                        "path": "/tmp/worktrees",
                        "kind": "worktree_root",
                        "used_bytes": int(20 * GIB),
                        "fs_total_bytes": int(500 * GIB),
                        "fs_used_bytes": int(250 * GIB),
                    }
                ],
            )
            rep = rw.record_and_report(sample, state_dir=self.state_dir)
            self.assertEqual(rep["findings"], [])

        # Disk jumps by 20 GiB (+4% of 500 GiB fs) and swap jumps by 2.5 GiB (+31% of swap).
        drift = make_sample(
            ts="2026-11-06T12:30:00Z",
            mem_total_gib=32,
            swap_total_gib=8,
            avail_gib=10.0,
            swap_used_gib=3.0,
            disk_paths=[
                {
                    "path": "/tmp/worktrees",
                    "kind": "worktree_root",
                    "used_bytes": int(40 * GIB),
                    "fs_total_bytes": int(500 * GIB),
                    "fs_used_bytes": int(270 * GIB),
                }
            ],
        )
        rep = rw.record_and_report(drift, state_dir=self.state_dir)
        by_cat = {f["category"]: f for f in rep["findings"]}
        self.assertIn("disk_usage", by_cat)
        self.assertIn("swap_memory_pressure", by_cat)
        self.assertEqual(by_cat["disk_usage"]["severity"], "warn")
        self.assertEqual(by_cat["swap_memory_pressure"]["severity"], "warn")

    def test_excluded_roots_skip_work_repo_items(self):
        work_root = str(self.home / "work-repo-worktrees")
        sample = make_sample(
            processes=[
                {
                    "pid": 401,
                    "name": "pytest",
                    "cpu_seconds": 30.0,
                    "elapsed_seconds": 300.0,
                    "rss_bytes": int(1.0 * GIB),
                    "category": "test_runner",
                    "lane_state": "finished",
                    "cwd": f"{work_root}/lane-1",
                },
                {
                    "pid": 402,
                    "name": "pytest",
                    "cpu_seconds": 30.0,
                    "elapsed_seconds": 300.0,
                    "rss_bytes": int(1.0 * GIB),
                    "category": "test_runner",
                    "lane_state": "finished",
                    "cwd": str(self.home / "other-project"),
                },
            ],
            git_locks=[
                {"path": f"{work_root}/lane-1/.git/index.lock", "age_seconds": 900, "has_live_holder": False},
                {"path": str(self.home / "other-project/.git/index.lock"), "age_seconds": 900, "has_live_holder": False},
            ],
            disk_paths=[
                {
                    "path": work_root,
                    "kind": "worktree_root",
                    "used_bytes": int(100 * GIB),
                    "fs_total_bytes": int(200 * GIB),
                    "fs_used_bytes": int(190 * GIB),
                }
            ],
        )
        rep = rw.record_and_report(sample, state_dir=self.state_dir, excluded_roots=[work_root])
        self.assertEqual(len(rep["findings"]), 2)
        for f in rep["findings"]:
            self.assertNotIn(work_root, f["finding"])
            self.assertNotIn("PID 401", f["finding"])

    def test_work_repo_doctor_hook_degrades_cleanly_without_assuming_schema(self):
        # 1. Missing command.
        res_missing = rw.run_work_repo_doctor_hook([str(self.home / "no-such-tool")])
        self.assertEqual(res_missing.status, "missing")
        self.assertIsNotNone(res_missing.note)

        # 2. Failing command.
        res_fail = rw.run_work_repo_doctor_hook([sys.executable, "-c", "import sys; sys.exit(2)"])
        self.assertEqual(res_fail.status, "failed")
        self.assertIn("2", res_fail.note or "")

        # 3. Timed-out command.
        res_to = rw.run_work_repo_doctor_hook(
            [sys.executable, "-c", "import time; time.sleep(2)"],
            timeout_seconds=0.1,
        )
        self.assertEqual(res_to.status, "timeout")

        # 4. Invalid JSON.
        res_bad = rw.run_work_repo_doctor_hook([sys.executable, "-c", "print('not-json')"])
        self.assertEqual(res_bad.status, "invalid_json")

        # 5. Valid JSON, but schema not yet published -> degrades cleanly without inventing fields.
        res_unpub = rw.run_work_repo_doctor_hook([sys.executable, "-c", "print('{\"anything\": 1}')"])
        self.assertEqual(res_unpub.status, "schema_unpublished")
        self.assertEqual(res_unpub.findings, [])
        self.assertEqual(res_unpub.excluded_roots, [])

        # End-to-end: core still runs its own collectors and notes the degradation once.
        sample = make_sample(
            git_locks=[{"path": "/tmp/other/.git/index.lock", "age_seconds": 600, "has_live_holder": False}]
        )
        rep = rw.record_and_report(
            sample,
            state_dir=self.state_dir,
            work_repo_doctor_cmd=[str(self.home / "no-such-tool")],
        )
        self.assertEqual(rep["work_repo_doctor"]["status"], "missing")
        self.assertEqual(len(rep["notes"]), 1)
        doctor_findings = [f for f in rep["findings"] if f["category"] == "work_repo_doctor"]
        lock_findings = [f for f in rep["findings"] if f["category"] == "stale_git_lock"]
        self.assertEqual(len(doctor_findings), 1)
        self.assertEqual(doctor_findings[0]["severity"], "info")
        self.assertEqual(len(lock_findings), 1)

    def test_bounded_history_and_sample_caps(self):
        # History stays capped at MAX_HISTORY_SAMPLES.
        history = []
        for i in range(rw.MAX_HISTORY_SAMPLES + 10):
            _, history, _ = rw.evaluate_sample(make_sample(ts=f"2026-11-06T12:00:{i % 60:02d}Z"), history)
        self.assertEqual(len(history), rw.MAX_HISTORY_SAMPLES)

        # Oversized process list is capped and noted.
        many_procs = [
            {"pid": i, "name": f"p{i}", "cpu_seconds": 1.0, "elapsed_seconds": 100.0, "rss_bytes": 1024}
            for i in range(rw.MAX_PROCESSES_PER_SAMPLE + 25)
        ]
        _, updated, notes = rw.evaluate_sample(make_sample(processes=many_procs), [])
        self.assertEqual(len(updated[0]["processes"]), rw.MAX_PROCESSES_PER_SAMPLE)
        self.assertTrue(any("exceeded cap" in n for n in notes))

    def test_notification_cooldown_escalation_and_hook(self):
        capture_file = self.home / "notified.json"
        hook_script = self.home / "notify_hook.py"
        hook_script.write_text(
            "import sys, pathlib\n"
            f"pathlib.Path({str(capture_file)!r}).write_text(sys.stdin.read(), encoding='utf-8')\n",
            encoding="utf-8",
        )

        # First warn finding notifies.
        s1 = make_sample(
            ts="2026-11-06T12:00:00Z",
            git_locks=[{"path": "/tmp/a/.git/index.lock", "age_seconds": 300, "has_live_holder": False}],
        )
        rep1 = rw.record_and_report(
            s1,
            state_dir=self.state_dir,
            notify_cmd=[sys.executable, str(hook_script)],
            cooldown_seconds=1800,
        )
        self.assertEqual(rep1["notified_count"], 1)
        payload = json.loads(capture_file.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["findings"]), 1)

        # Same warn 5 minutes later is suppressed by cooldown.
        s2 = make_sample(
            ts="2026-11-06T12:05:00Z",
            git_locks=[{"path": "/tmp/a/.git/index.lock", "age_seconds": 600, "has_live_holder": False}],
        )
        rep2 = rw.record_and_report(
            s2,
            state_dir=self.state_dir,
            notify_cmd=[sys.executable, str(hook_script)],
            cooldown_seconds=1800,
        )
        self.assertEqual(rep2["notified_count"], 0)

        # Escalating to high notifies even inside cooldown.
        s3 = make_sample(
            ts="2026-11-06T12:10:00Z",
            git_locks=[{"path": "/tmp/a/.git/index.lock", "age_seconds": 2400, "has_live_holder": False}],
        )
        rep3 = rw.record_and_report(
            s3,
            state_dir=self.state_dir,
            notify_cmd=[sys.executable, str(hook_script)],
            cooldown_seconds=1800,
        )
        self.assertEqual(rep3["notified_count"], 1)

    def test_cli_record_and_report_roundtrip_and_observe_only(self):
        sample = make_sample(
            git_locks=[{"path": "/tmp/r/.git/index.lock", "age_seconds": 600, "has_live_holder": False}]
        )
        r_rec = self.run_cli("record", "--sample", "-", "--format", "json", stdin_text=json.dumps(sample))
        self.assertEqual(r_rec.returncode, 0, r_rec.stdout + r_rec.stderr)
        data = json.loads(r_rec.stdout)
        self.assertTrue(data["observe_only"])
        self.assertTrue(Path(data["report_path"]).exists())

        r_rep = self.run_cli("report", "--format", "text")
        self.assertEqual(r_rep.returncode, 0, r_rep.stdout + r_rep.stderr)
        self.assertIn("observe and advise only", r_rep.stdout)
        self.assertIn("Next step:", r_rep.stdout)

    def test_docs_and_index_links(self):
        doc = DOC_PATH.read_text(encoding="utf-8")
        for phrase in (
            "never kills processes",
            "never changes OS settings",
            "`finding`",
            "`evidence`",
            "`severity`",
            "`next_step`",
            "pending publication",
        ):
            self.assertIn(phrase, doc)
        self.assertIn("resource-watch.md", (ROOT / "docs" / "README.md").read_text(encoding="utf-8"))
        self.assertIn("docs/resource-watch.md", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn("docs/resource-watch.md", (ROOT / "AGENTS.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
