#!/usr/bin/env python3
"""Shared machine-layer resource watch logic for Groundwork.

Owns the finding contract, per-machine rolling baseline and drift detection,
bounded sample ingestion, report formatting, notification gating, and a
cleanly degrading hook for a work-repo machine doctor.

Observe and advise only: this module never kills processes, changes OS
settings, or deletes files outside its own state directory's atomic writes.
Platform repositories supply OS collectors, OS-specific fixes, and OS
notification wrappers.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CORE_SCHEMA_VERSION = "1.0"
SEVERITY_LEVELS = ("info", "warn", "high")
SEVERITY_RANK = {"info": 1, "warn": 2, "high": 3}

# Bounds to keep periodic sampling cheap in CPU, memory, and wall-clock time.
MAX_HISTORY_SAMPLES = 72
MAX_PROCESSES_PER_SAMPLE = 200
MAX_LOCKS_PER_SAMPLE = 100
MAX_DISK_PATHS_PER_SAMPLE = 64
DEFAULT_TIME_BUDGET_SECONDS = 5.0
DEFAULT_DOCTOR_TIMEOUT_SECONDS = 3.0
DEFAULT_NOTIFY_TIMEOUT_SECONDS = 3.0
DEFAULT_NOTIFY_COOLDOWN_SECONDS = 1800
MIN_BASELINE_SAMPLES = 3

LEFTOVER_PROCESS_CATEGORIES = frozenset(
    {"test_runner", "dev_server", "watcher", "headless_browser", "git"}
)

# The work-repo machine doctor JSON schema has not been published yet in
# groundwork-core#62. Keep this empty until a schema version is published and
# pinned with a fixture; never guess or assume field names.
WORK_REPO_DOCTOR_SUPPORTED_SCHEMAS: frozenset[str] = frozenset()

REQUIRED_FINDING_FIELDS = ("finding", "evidence", "severity", "next_step")


def default_state_dir(env: dict[str, str] | None = None) -> Path:
    """Resolve the per-user state directory for resource-watch."""
    environ = env if env is not None else os.environ
    override = environ.get("GROUNDWORK_RESOURCE_WATCH_STATE_DIR", "").strip()
    if override:
        return Path(override)
    xdg_state = environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state:
        base = Path(xdg_state)
    else:
        home = environ.get("HOME", "").strip()
        base = Path(home) / ".local" / "state" if home else Path.home() / ".local" / "state"
    return base / "groundwork" / "resource-watch"


def report_path_for(state_dir: Path) -> Path:
    return state_dir / "latest-report.json"


def baseline_path_for(state_dir: Path) -> Path:
    return state_dir / "baseline.json"


def notify_state_path_for(state_dir: Path) -> Path:
    return state_dir / "notify-state.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically inside path's parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_json_dict(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Load a JSON object from disk, degrading cleanly on missing/corrupt files."""
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"Could not read state file {path.name} ({exc}); starting fresh."
    if not isinstance(data, dict):
        return None, f"State file {path.name} was not a JSON object; starting fresh."
    return data, None


def _parse_timestamp_epoch(raw: Any) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)):
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            pass
    return time.time()


def _parse_nonneg_float(raw: Any, default: float = 0.0) -> tuple[float, bool]:
    if raw is None:
        return default, True
    if isinstance(raw, bool):
        return default, False
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default, False
    if not math.isfinite(val):
        return default, False
    return max(val, 0.0), True


def _parse_nonneg_int(raw: Any, default: int = 0) -> tuple[int, bool]:
    if raw is None:
        return default, True
    if isinstance(raw, bool):
        return default, False
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default, False
    if not math.isfinite(val):
        return default, False
    return max(int(val), 0), True


def _format_bytes(num_bytes: float) -> str:
    value = float(max(0.0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TiB"


def _format_duration(seconds: float) -> str:
    secs = int(max(0, round(seconds)))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m{rem:02d}s" if rem else f"{mins}m"
    hours, rem_mins = divmod(mins, 60)
    return f"{hours}h{rem_mins:02d}m" if rem_mins else f"{hours}h"


def _normalize_path(raw: str) -> str:
    return os.path.normpath(os.path.abspath(raw)) if os.path.isabs(raw) else os.path.normpath(raw)


def _is_under_any_root(candidate: str | None, roots: list[str]) -> bool:
    if not candidate or not roots:
        return False
    norm_cand = _normalize_path(candidate)
    for root in roots:
        if not root:
            continue
        norm_root = _normalize_path(root)
        if norm_cand == norm_root:
            return True
        prefix = norm_root if norm_root.endswith(os.sep) else norm_root + os.sep
        if norm_cand.startswith(prefix):
            return True
    return False


def validate_finding(item: Any) -> list[str]:
    """Validate one finding against the shared Groundwork finding contract."""
    errors: list[str] = []
    if not isinstance(item, dict):
        return ["finding must be a JSON object"]
    for field in REQUIRED_FINDING_FIELDS:
        val = item.get(field)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"missing or empty required field '{field}'")
    severity = item.get("severity")
    if isinstance(severity, str) and severity not in SEVERITY_LEVELS:
        errors.append(f"severity '{severity}' must be one of {', '.join(SEVERITY_LEVELS)}")
    return errors


def make_finding(
    *,
    finding: str,
    evidence: str,
    severity: str,
    next_step: str,
    category: str,
    key: str,
    source: str = "groundwork-core",
) -> dict[str, Any]:
    if severity not in SEVERITY_LEVELS:
        raise ValueError(f"Unsupported severity: {severity}")
    return {
        "finding": finding,
        "evidence": evidence,
        "severity": severity,
        "next_step": next_step,
        "category": category,
        "key": key,
        "source": source,
    }


@dataclass
class WorkRepoDoctorResult:
    status: str  # not_configured | missing | timeout | failed | invalid_json | schema_unpublished
    findings: list[dict[str, Any]]
    excluded_roots: list[str]
    note: str | None = None


def _kill_process_group(pid: int) -> None:
    """Freeze then force-kill a subprocess's entire process group (no PPID=1 orphans)."""
    if hasattr(os, "killpg"):
        for sig in (getattr(signal, "SIGSTOP", None), getattr(signal, "SIGKILL", None)):
            if sig is None:
                continue
            try:
                os.killpg(pid, sig)
            except (ProcessLookupError, PermissionError, OSError):
                pass


def _run_bounded_subprocess(
    command: list[str],
    *,
    cwd: str | None = None,
    input_text: str | None = None,
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    """Run COMMAND in its own process group and reap the whole group on timeout."""
    timeout = max(0.1, float(timeout_seconds))
    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdin": subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    with subprocess.Popen(command, **popen_kwargs) as proc:
        try:
            stdout, stderr = proc.communicate(input=input_text, timeout=timeout)
        except BaseException:
            _kill_process_group(proc.pid)
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.communicate(timeout=1.0)
            except Exception:
                pass
            raise
        return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def run_work_repo_doctor_hook(
    command: list[str] | None,
    *,
    cwd: str | None = None,
    timeout_seconds: float = DEFAULT_DOCTOR_TIMEOUT_SECONDS,
) -> WorkRepoDoctorResult:
    """Invoke a work-repo machine doctor command with bounded time and clean degradation.

    Because the work-repo doctor JSON schema is pending publication in
    groundwork-core#62, this hook never assumes any field names from the
    doctor's JSON output. Missing, failing, timed-out, malformed, or
    unpublished-schema responses degrade cleanly with a single note so core
    carries on with its own collectors.
    """
    if not command:
        return WorkRepoDoctorResult(status="not_configured", findings=[], excluded_roots=[], note=None)

    try:
        proc = _run_bounded_subprocess(
            command,
            cwd=cwd,
            timeout_seconds=timeout_seconds,
        )
    except (FileNotFoundError, PermissionError, OSError):
        return WorkRepoDoctorResult(
            status="missing",
            findings=[],
            excluded_roots=[],
            note="Work-repo doctor command was missing or not executable; continuing with groundwork-core collectors.",
        )
    except subprocess.TimeoutExpired:
        return WorkRepoDoctorResult(
            status="timeout",
            findings=[],
            excluded_roots=[],
            note=(
                f"Work-repo doctor timed out after {timeout_seconds:.1f}s; "
                "continuing with groundwork-core collectors."
            ),
        )
    except UnicodeDecodeError:
        return WorkRepoDoctorResult(
            status="invalid_json",
            findings=[],
            excluded_roots=[],
            note="Work-repo doctor output could not be decoded as UTF-8; continuing with groundwork-core collectors.",
        )

    if proc.returncode != 0:
        return WorkRepoDoctorResult(
            status="failed",
            findings=[],
            excluded_roots=[],
            note=(
                f"Work-repo doctor exited with status {proc.returncode}; "
                "continuing with groundwork-core collectors."
            ),
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return WorkRepoDoctorResult(
            status="invalid_json",
            findings=[],
            excluded_roots=[],
            note="Work-repo doctor output was not valid JSON; continuing with groundwork-core collectors.",
        )

    if not isinstance(payload, dict):
        return WorkRepoDoctorResult(
            status="invalid_json",
            findings=[],
            excluded_roots=[],
            note="Work-repo doctor output was not a JSON object; continuing with groundwork-core collectors.",
        )

    # No schema version is published yet; do not invent or assume any fields.
    if not WORK_REPO_DOCTOR_SUPPORTED_SCHEMAS:
        return WorkRepoDoctorResult(
            status="schema_unpublished",
            findings=[],
            excluded_roots=[],
            note=(
                "Work-repo doctor responded, but its JSON schema is not yet published "
                "or pinned (see groundwork-core#62); continuing with groundwork-core collectors."
            ),
        )

    return WorkRepoDoctorResult(
        status="schema_unpublished",
        findings=[],
        excluded_roots=[],
        note="Work-repo doctor schema version is not supported; continuing with groundwork-core collectors.",
    )


def _bound_sample(
    sample: dict[str, Any],
    *,
    excluded_roots: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Filter excluded roots and enforce per-sample caps for bounded CPU/memory."""
    notes: list[str] = []
    bounded = dict(sample)
    excluded = [r for r in (excluded_roots or []) if isinstance(r, str) and r.strip()]

    raw_processes = sample.get("processes") or []
    if not isinstance(raw_processes, list):
        raw_processes = []
    processes = [
        p
        for p in raw_processes
        if not (
            isinstance(p, dict)
            and isinstance(p.get("cwd") or p.get("worktree_root"), str)
            and _is_under_any_root(p.get("cwd") or p.get("worktree_root"), excluded)
        )
    ]
    if len(processes) > MAX_PROCESSES_PER_SAMPLE:
        def _cpu_key(idx: int) -> float:
            p = processes[idx]
            if not isinstance(p, dict):
                return 0.0
            elapsed_val, _ = _parse_nonneg_float(p.get("elapsed_seconds"), 1.0)
            cpu, _ = _parse_nonneg_float(p.get("cpu_seconds"), 0.0)
            return cpu / max(elapsed_val, 1.0)

        def _rss_key(idx: int) -> float:
            p = processes[idx]
            if not isinstance(p, dict):
                return 0.0
            rss, _ = _parse_nonneg_float(p.get("rss_bytes"), 0.0)
            return rss

        selected: list[int] = []
        seen: set[int] = set()

        # 1. Keep finished/orphaned lane processes first.
        for idx, p in enumerate(processes):
            if isinstance(p, dict) and p.get("lane_state") in ("finished", "orphaned"):
                selected.append(idx)
                seen.add(idx)
                if len(selected) >= MAX_PROCESSES_PER_SAMPLE:
                    break

        # 2. Fill remaining slots with interleaved top CPU-share and top RSS.
        if len(selected) < MAX_PROCESSES_PER_SAMPLE:
            by_cpu = sorted(range(len(processes)), key=_cpu_key, reverse=True)
            by_rss = sorted(range(len(processes)), key=_rss_key, reverse=True)
            i_cpu = 0
            i_rss = 0
            while len(selected) < MAX_PROCESSES_PER_SAMPLE and (i_cpu < len(by_cpu) or i_rss < len(by_rss)):
                while i_cpu < len(by_cpu) and by_cpu[i_cpu] in seen:
                    i_cpu += 1
                if i_cpu < len(by_cpu) and len(selected) < MAX_PROCESSES_PER_SAMPLE:
                    selected.append(by_cpu[i_cpu])
                    seen.add(by_cpu[i_cpu])
                    i_cpu += 1
                while i_rss < len(by_rss) and by_rss[i_rss] in seen:
                    i_rss += 1
                if i_rss < len(by_rss) and len(selected) < MAX_PROCESSES_PER_SAMPLE:
                    selected.append(by_rss[i_rss])
                    seen.add(by_rss[i_rss])
                    i_rss += 1

        processes = [processes[idx] for idx in selected]
        notes.append(
            f"Sample process list exceeded cap ({MAX_PROCESSES_PER_SAMPLE}); "
            "kept leftover lane processes plus top processes by CPU share and RSS."
        )
    bounded["processes"] = processes

    raw_locks = sample.get("git_locks") or []
    if not isinstance(raw_locks, list):
        raw_locks = []
    locks = [
        lk
        for lk in raw_locks
        if not (
            isinstance(lk, dict)
            and isinstance(lk.get("path"), str)
            and _is_under_any_root(lk.get("path"), excluded)
        )
    ]
    if len(locks) > MAX_LOCKS_PER_SAMPLE:
        locks = locks[:MAX_LOCKS_PER_SAMPLE]
        notes.append(f"Sample git lock list exceeded cap ({MAX_LOCKS_PER_SAMPLE}); truncated.")
    bounded["git_locks"] = locks

    raw_disks = sample.get("disk_paths") or []
    if not isinstance(raw_disks, list):
        raw_disks = []
    disks = [
        dk
        for dk in raw_disks
        if not (
            isinstance(dk, dict)
            and isinstance(dk.get("path"), str)
            and _is_under_any_root(dk.get("path"), excluded)
        )
    ]
    if len(disks) > MAX_DISK_PATHS_PER_SAMPLE:
        disks = disks[:MAX_DISK_PATHS_PER_SAMPLE]
        notes.append(f"Sample disk path list exceeded cap ({MAX_DISK_PATHS_PER_SAMPLE}); truncated.")
    bounded["disk_paths"] = disks

    return bounded, notes


def _compact_sample_for_history(
    sample: dict[str, Any],
    epoch: float,
    *,
    excluded_roots: list[str] | None = None,
) -> dict[str, Any]:
    """Keep only the fields needed for rolling baseline and trend calculations."""
    excluded = [r for r in (excluded_roots or []) if isinstance(r, str) and r.strip()]
    machine = sample.get("machine") if isinstance(sample.get("machine"), dict) else {}
    cpus_val, _ = _parse_nonneg_int(machine.get("cpus"), 1)
    cpus = max(cpus_val, 1)
    mem_total, _ = _parse_nonneg_int(machine.get("memory_total_bytes"), 0)
    swap_total, _ = _parse_nonneg_int(machine.get("swap_total_bytes"), 0)
    memory = sample.get("memory") if isinstance(sample.get("memory"), dict) else {}
    has_avail = "available_bytes" in memory and memory.get("available_bytes") is not None
    avail_val, avail_ok = _parse_nonneg_int(memory.get("available_bytes"), 0) if has_avail else (0, False)
    avail_b: int | None = avail_val if (has_avail and avail_ok) else None

    has_swap = "swap_used_bytes" in memory and memory.get("swap_used_bytes") is not None
    swap_val, swap_ok = _parse_nonneg_int(memory.get("swap_used_bytes"), 0) if has_swap else (0, False)
    swap_used_b: int | None = swap_val if (has_swap and swap_ok) else None

    proc_records: list[dict[str, Any]] = []
    for proc in sample.get("processes") or []:
        if not isinstance(proc, dict):
            continue
        cwd = proc.get("cwd") or proc.get("worktree_root")
        if isinstance(cwd, str) and _is_under_any_root(cwd, excluded):
            continue
        name = str(proc.get("name") or "").strip()
        if not name:
            continue
        pid, pid_ok = _parse_nonneg_int(proc.get("pid"), 0)
        cpu_s, cpu_ok = _parse_nonneg_float(proc.get("cpu_seconds"), 0.0)
        elapsed_raw, elapsed_ok = _parse_nonneg_float(proc.get("elapsed_seconds"), 1.0)
        rss, rss_ok = _parse_nonneg_int(proc.get("rss_bytes"), 0)
        if not (pid_ok and cpu_ok and elapsed_ok and rss_ok):
            continue
        elapsed_s = max(elapsed_raw, 1.0)
        proc_records.append(
            {
                "pid": pid,
                "name": name,
                "cpu_share_per_cpu": (cpu_s / elapsed_s) / cpus,
                "rss_bytes": rss,
            }
        )

    disk_records: list[dict[str, Any]] = []
    for item in sample.get("disk_paths") or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        if not path or _is_under_any_root(path, excluded):
            continue
        used_b, u_ok = _parse_nonneg_int(item.get("used_bytes"), 0)
        fs_total, t_ok = _parse_nonneg_int(item.get("fs_total_bytes"), 0)
        fs_used, f_ok = _parse_nonneg_int(item.get("fs_used_bytes"), 0)
        if not (u_ok and t_ok and f_ok):
            continue
        disk_records.append(
            {
                "path": path,
                "used_bytes": used_b,
                "fs_total_bytes": fs_total,
                "fs_used_bytes": fs_used,
            }
        )

    return {
        "epoch": epoch,
        "cpus": cpus,
        "memory_total_bytes": mem_total,
        "swap_total_bytes": swap_total,
        "available_bytes": avail_b,
        "swap_used_bytes": swap_used_b,
        "processes": proc_records,
        "disk_paths": disk_records,
    }


def evaluate_sample(
    sample: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    excluded_roots: list[str] | None = None,
    min_baseline_samples: int = MIN_BASELINE_SAMPLES,
    time_budget_seconds: float = DEFAULT_TIME_BUDGET_SECONDS,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Evaluate a bounded sample against rolling per-machine history.

    Returns (findings, updated_history, notes).
    """
    started = time.monotonic()
    deadline = started + max(0.05, float(time_budget_seconds))
    excluded = [r for r in (excluded_roots or []) if isinstance(r, str) and r.strip()]

    bounded_sample, notes = _bound_sample(sample, excluded_roots=excluded)
    epoch = _parse_timestamp_epoch(bounded_sample.get("timestamp"))

    raw_machine = bounded_sample.get("machine")
    if raw_machine is not None and not isinstance(raw_machine, dict):
        notes.append("Sample 'machine' field was not an object; using safe defaults.")
        machine: dict[str, Any] = {}
    else:
        machine = raw_machine or {}

    cpus_val, cpus_ok = _parse_nonneg_int(machine.get("cpus"), 1)
    if not cpus_ok or cpus_val < 1:
        notes.append("Sample 'machine.cpus' was invalid; defaulting to 1.")
        cpus = 1
    else:
        cpus = cpus_val

    mem_total, mem_ok = _parse_nonneg_int(machine.get("memory_total_bytes"), 0)
    if not mem_ok:
        notes.append("Sample 'machine.memory_total_bytes' was invalid; skipping RAM-relative checks.")
        mem_total = 0

    swap_total, swap_ok = _parse_nonneg_int(machine.get("swap_total_bytes"), 0)
    if not swap_ok:
        notes.append("Sample 'machine.swap_total_bytes' was invalid; ignoring swap total.")
        swap_total = 0

    raw_memory = bounded_sample.get("memory")
    if raw_memory is not None and not isinstance(raw_memory, dict):
        notes.append("Sample 'memory' field was not an object; skipping memory pressure checks.")
        memory: dict[str, Any] = {}
    else:
        memory = raw_memory or {}

    findings: list[dict[str, Any]] = []
    budget_exceeded = False

    # Build lookup indexes from prior rolling history.
    proc_cpu_history: dict[str, list[float]] = {}
    proc_rss_history: dict[str, list[int]] = {}
    disk_history: dict[str, list[tuple[float, int]]] = {}
    swap_history: list[tuple[float, int]] = []

    for past in history:
        if not isinstance(past, dict):
            continue
        past_epoch, pe_ok = _parse_nonneg_float(past.get("epoch"), 0.0)
        raw_past_swap = past.get("swap_used_bytes")
        if raw_past_swap is not None:
            past_swap, ps_ok = _parse_nonneg_int(raw_past_swap, 0)
            if pe_ok and ps_ok:
                swap_history.append((past_epoch, past_swap))
        past_procs = past.get("processes")
        if isinstance(past_procs, list):
            # Aggregate per distinct sample so multiple instances of the same
            # process name in one sample count as one baseline sample.
            sample_cpu_by_name: dict[str, float] = {}
            sample_rss_by_name: dict[str, int] = {}
            for p in past_procs:
                if not isinstance(p, dict):
                    continue
                pname = str(p.get("name") or "")
                if not pname:
                    continue
                pcpu, pcpu_ok = _parse_nonneg_float(p.get("cpu_share_per_cpu"), 0.0)
                prss, prss_ok = _parse_nonneg_int(p.get("rss_bytes"), 0)
                if pcpu_ok:
                    prev_cpu = sample_cpu_by_name.get(pname)
                    if prev_cpu is None or pcpu > prev_cpu:
                        sample_cpu_by_name[pname] = pcpu
                if prss_ok:
                    prev_rss = sample_rss_by_name.get(pname)
                    if prev_rss is None or prss > prev_rss:
                        sample_rss_by_name[pname] = prss
            for pname, pcpu in sample_cpu_by_name.items():
                proc_cpu_history.setdefault(pname, []).append(pcpu)
            for pname, prss in sample_rss_by_name.items():
                proc_rss_history.setdefault(pname, []).append(prss)
        past_disks = past.get("disk_paths")
        if isinstance(past_disks, list):
            for d in past_disks:
                if not isinstance(d, dict):
                    continue
                dpath = str(d.get("path") or "")
                if not dpath:
                    continue
                dused, dused_ok = _parse_nonneg_int(d.get("used_bytes"), 0)
                if pe_ok and dused_ok:
                    disk_history.setdefault(dpath, []).append((past_epoch, dused))

    skipped_procs = 0
    # 1. Process baseline drift (CPU over elapsed time, RSS growth) and leftover lane processes.
    for proc in bounded_sample.get("processes") or []:
        if time.monotonic() > deadline:
            budget_exceeded = True
            break
        if not isinstance(proc, dict):
            skipped_procs += 1
            continue
        cwd = proc.get("cwd") or proc.get("worktree_root")
        if isinstance(cwd, str) and _is_under_any_root(cwd, excluded):
            continue

        pid, pid_ok = _parse_nonneg_int(proc.get("pid"), 0)
        name = str(proc.get("name") or "unknown").strip() or "unknown"
        cpu_s, cpu_ok = _parse_nonneg_float(proc.get("cpu_seconds"), 0.0)
        elapsed_raw, elapsed_ok = _parse_nonneg_float(proc.get("elapsed_seconds"), 1.0)
        rss, rss_ok = _parse_nonneg_int(proc.get("rss_bytes"), 0)
        if not (pid_ok and cpu_ok and elapsed_ok and rss_ok):
            skipped_procs += 1
            continue
        elapsed_s = max(elapsed_raw, 1.0)
        category = str(proc.get("category") or "other").strip()
        lane_state = proc.get("lane_state")

        cores_used = cpu_s / elapsed_s
        cpu_share_per_cpu = cores_used / cpus
        cpu_pct_machine = cpu_share_per_cpu * 100.0
        rss_pct_ram = (rss / mem_total * 100.0) if mem_total > 0 else 0.0

        # 1a. Leftover processes from finished or orphaned lanes/threads.
        if lane_state in ("finished", "orphaned"):
            sev = (
                "high"
                if (rss_pct_ram >= 10.0 or cpu_share_per_cpu >= 0.15 or elapsed_s >= 7200.0)
                else "warn"
            )
            cat_label = category.replace("_", " ") if category in LEFTOVER_PROCESS_CATEGORIES else "lane process"
            findings.append(
                make_finding(
                    finding=f"Leftover {cat_label} '{name}' (PID {pid}) from {lane_state} lane",
                    evidence=(
                        f"Running for {_format_duration(elapsed_s)}, using {cores_used:.2f} cores "
                        f"({cpu_pct_machine:.1f}% of {cpus} CPUs) and {_format_bytes(rss)} "
                        f"({rss_pct_ram:.1f}% of RAM)."
                    ),
                    severity=sev,
                    next_step=(
                        f"Inspect PID {pid} (`ps -p {pid} -o pid,ppid,etime,rss,command`) "
                        "and stop it manually if its lane or thread is finished."
                    ),
                    category="leftover_process",
                    key=f"leftover_process:{name}:{pid}",
                )
            )

        # 1b. CPU share drift above per-machine baseline.
        prior_cpu = proc_cpu_history.get(name, [])
        if len(prior_cpu) >= min_baseline_samples:
            base_cpu = statistics.median(prior_cpu)
            if cpu_share_per_cpu >= max(base_cpu * 2.5, base_cpu + 0.05) and (
                cpu_share_per_cpu - base_cpu >= 0.05
            ):
                sev = (
                    "high"
                    if (
                        cpu_share_per_cpu >= 0.30
                        or (base_cpu > 0 and cpu_share_per_cpu >= base_cpu * 4.0 and cpu_share_per_cpu >= 0.15)
                    )
                    else "warn"
                )
                findings.append(
                    make_finding(
                        finding=f"Process '{name}' (PID {pid}) CPU share is above its machine baseline",
                        evidence=(
                            f"Lifetime average {cores_used:.2f} cores ({cpu_pct_machine:.1f}% of {cpus} CPUs "
                            f"over {_format_duration(elapsed_s)}) vs rolling baseline "
                            f"{base_cpu * 100.0:.1f}% across {len(prior_cpu)} samples."
                        ),
                        severity=sev,
                        next_step=(
                            f"Inspect PID {pid} (`ps -p {pid} -o pid,pcpu,etime,command`) to confirm "
                            "what it is doing; pause or restart the service manually if unexpected."
                        ),
                        category="process_cpu_drift",
                        key=f"process_cpu_drift:{name}",
                    )
                )
        elif cpu_share_per_cpu >= 0.50 and elapsed_s >= 300.0:
            findings.append(
                make_finding(
                    finding=f"Process '{name}' (PID {pid}) is using a large share of machine CPU",
                    evidence=(
                        f"Lifetime average {cores_used:.2f} cores ({cpu_pct_machine:.1f}% of {cpus} CPUs "
                        f"over {_format_duration(elapsed_s)}); fewer than {min_baseline_samples} baseline samples recorded."
                    ),
                    severity="high" if cpu_share_per_cpu >= 0.70 else "warn",
                    next_step=(
                        f"Inspect PID {pid} (`ps -p {pid} -o pid,pcpu,etime,command`) and check "
                        "whether this workload is expected."
                    ),
                    category="process_cpu_drift",
                    key=f"process_cpu_drift:{name}",
                )
            )

        # 1c. RSS growth drift above per-machine baseline.
        prior_rss = proc_rss_history.get(name, [])
        if mem_total > 0 and len(prior_rss) >= min_baseline_samples:
            base_rss = statistics.median(prior_rss)
            rss_delta = rss - base_rss
            rss_delta_pct = (rss_delta / mem_total) * 100.0
            if rss >= base_rss * 1.5 and rss_delta_pct >= 3.0 and rss_pct_ram >= 5.0:
                sev = "high" if (rss_pct_ram >= 20.0 or rss_delta_pct >= 10.0) else "warn"
                findings.append(
                    make_finding(
                        finding=f"Process '{name}' (PID {pid}) memory (RSS) grew above its machine baseline",
                        evidence=(
                            f"RSS is {_format_bytes(rss)} ({rss_pct_ram:.1f}% of {_format_bytes(mem_total)} RAM) "
                            f"vs rolling baseline {_format_bytes(base_rss)} (+{rss_delta_pct:.1f}% of RAM "
                            f"across {len(prior_rss)} samples)."
                        ),
                        severity=sev,
                        next_step=(
                            f"Inspect PID {pid} memory usage and restart the app or daemon manually "
                            "if memory keeps climbing."
                        ),
                        category="process_rss_drift",
                        key=f"process_rss_drift:{name}",
                    )
                )

    if skipped_procs:
        notes.append(f"Skipped {skipped_procs} malformed process record(s) in sample.")

    # 2. Stale git locks with no live holder.
    skipped_locks = 0
    if not budget_exceeded:
        for lock in bounded_sample.get("git_locks") or []:
            if time.monotonic() > deadline:
                budget_exceeded = True
                break
            if not isinstance(lock, dict):
                skipped_locks += 1
                continue
            lock_path = str(lock.get("path") or "").strip()
            if not lock_path or _is_under_any_root(lock_path, excluded):
                continue
            if lock.get("has_live_holder") is True:
                continue
            age_s, age_ok = _parse_nonneg_float(lock.get("age_seconds"), 0.0)
            if not age_ok:
                skipped_locks += 1
                continue
            if age_s >= 1800.0:
                sev = "high"
            elif age_s >= 120.0:
                sev = "warn"
            else:
                sev = "info"
            quoted_lock = shlex.quote(lock_path)
            findings.append(
                make_finding(
                    finding=f"Stale git lock with no live holder: {lock_path}",
                    evidence=f"Lock file age is {_format_duration(age_s)} and collector reported no live holder.",
                    severity=sev,
                    next_step=(
                        f"Confirm no git process holds {quoted_lock} (for example `lsof -- {quoted_lock}`), "
                        "then remove the stale lock manually."
                    ),
                    category="stale_git_lock",
                    key=f"stale_git_lock:{lock_path}",
                )
            )
    if skipped_locks:
        notes.append(f"Skipped {skipped_locks} malformed git lock record(s) in sample.")

    # 3. Disk use by worktree roots, temp, caches, and images, with trend.
    skipped_disks = 0
    if not budget_exceeded:
        for disk in bounded_sample.get("disk_paths") or []:
            if time.monotonic() > deadline:
                budget_exceeded = True
                break
            if not isinstance(disk, dict):
                skipped_disks += 1
                continue
            dpath = str(disk.get("path") or "").strip()
            if not dpath or _is_under_any_root(dpath, excluded):
                continue
            kind = str(disk.get("kind") or "directory").replace("_", " ")
            used_b, u_ok = _parse_nonneg_int(disk.get("used_bytes"), 0)
            fs_total, t_ok = _parse_nonneg_int(disk.get("fs_total_bytes"), 0)
            fs_used, f_ok = _parse_nonneg_int(disk.get("fs_used_bytes"), 0)
            if not (u_ok and t_ok and f_ok):
                skipped_disks += 1
                continue
            fs_used_pct = (fs_used / fs_total * 100.0) if fs_total > 0 else 0.0

            prior_disk = disk_history.get(dpath, [])
            trend_text = "no prior samples yet"
            grew_above_baseline = False
            if prior_disk:
                earliest_epoch, earliest_bytes = prior_disk[0]
                delta_b = used_b - earliest_bytes
                dt_hours = max((epoch - earliest_epoch) / 3600.0, 0.0)
                sign = "+" if delta_b >= 0 else "-"
                if dt_hours >= 0.05:
                    rate_b = abs(delta_b) / dt_hours
                    trend_text = f"{sign}{_format_bytes(abs(delta_b))} ({sign}{_format_bytes(rate_b)}/h)"
                else:
                    trend_text = f"{sign}{_format_bytes(abs(delta_b))} over window"

                if len(prior_disk) >= min_baseline_samples:
                    base_disk = statistics.median([b for _, b in prior_disk])
                    delta_from_base = used_b - base_disk
                    delta_fs_pct = (delta_from_base / fs_total * 100.0) if fs_total > 0 else 0.0
                    if used_b >= base_disk * 1.25 and delta_fs_pct >= 2.0:
                        grew_above_baseline = True

            if fs_used_pct >= 90.0:
                sev = "high"
            elif fs_used_pct >= 80.0 or grew_above_baseline:
                sev = "warn"
            else:
                sev = ""

            if sev:
                quoted_dpath = shlex.quote(dpath)
                findings.append(
                    make_finding(
                        finding=f"Disk usage pressure on {kind} {dpath}",
                        evidence=(
                            f"Path uses {_format_bytes(used_b)} (trend: {trend_text}); "
                            f"filesystem is {fs_used_pct:.1f}% full "
                            f"({_format_bytes(fs_used)} / {_format_bytes(fs_total)})."
                        ),
                        severity=sev,
                        next_step=(
                            f"Inspect largest items under {quoted_dpath} (for example `du -sh -- {quoted_dpath}/*`) "
                            "and prune finished worktrees, caches, or unused images manually."
                        ),
                        category="disk_usage",
                        key=f"disk_usage:{dpath}",
                    )
                )
    if skipped_disks:
        notes.append(f"Skipped {skipped_disks} malformed disk path record(s) in sample.")

    # 4. Swap and memory pressure trends.
    if not budget_exceeded and mem_total > 0 and memory:
        has_avail = "available_bytes" in memory and memory.get("available_bytes") is not None
        avail_b, avail_ok = _parse_nonneg_int(memory.get("available_bytes"), 0) if has_avail else (0, True)
        has_swap = "swap_used_bytes" in memory and memory.get("swap_used_bytes") is not None
        swap_used_b, swap_u_ok = _parse_nonneg_int(memory.get("swap_used_bytes"), 0) if has_swap else (0, True)
        if not (avail_ok and swap_u_ok):
            notes.append("Sample 'memory' metrics were malformed; skipping memory pressure check.")
        else:
            pressure = str(memory.get("pressure") or "normal").strip().lower()
            avail_pct = (avail_b / mem_total) * 100.0 if has_avail else None
            swap_pct = (swap_used_b / swap_total * 100.0) if (has_swap and swap_total > 0) else 0.0

            swap_growing = False
            swap_trend_text = "no prior samples yet"
            if has_swap and swap_history:
                earliest_swap = swap_history[0][1]
                delta_swap = swap_used_b - earliest_swap
                sign = "+" if delta_swap >= 0 else "-"
                swap_trend_text = f"{sign}{_format_bytes(abs(delta_swap))} over {len(swap_history)} samples"
                if len(swap_history) >= min_baseline_samples:
                    base_swap = statistics.median([s for _, s in swap_history])
                    swap_delta_base = swap_used_b - base_swap
                    swap_delta_pct_ram = (swap_delta_base / mem_total) * 100.0
                    swap_delta_pct_swap = (swap_delta_base / swap_total * 100.0) if swap_total > 0 else 0.0
                    if swap_delta_base > 0 and (swap_delta_pct_ram >= 5.0 or swap_delta_pct_swap >= 15.0):
                        swap_growing = True

            sev = ""
            if (
                pressure == "critical"
                or (avail_pct is not None and avail_pct <= 5.0)
                or (has_swap and swap_total > 0 and swap_pct >= 80.0)
            ):
                sev = "high"
            elif (
                pressure in ("warn", "warning")
                or (avail_pct is not None and avail_pct <= 15.0)
                or (has_swap and swap_total > 0 and swap_pct >= 50.0)
                or swap_growing
            ):
                sev = "warn"

            if sev:
                avail_part = (
                    f"Available RAM is {_format_bytes(avail_b)} ({avail_pct:.1f}% of {_format_bytes(mem_total)})"
                    if avail_pct is not None
                    else f"Available RAM not reported (total {_format_bytes(mem_total)})"
                )
                if has_swap:
                    swap_part = (
                        f"swap {_format_bytes(swap_used_b)} / {_format_bytes(swap_total)} ({swap_pct:.1f}%, trend {swap_trend_text})"
                        if swap_total > 0
                        else f"swap {_format_bytes(swap_used_b)} (trend {swap_trend_text})"
                    )
                else:
                    swap_part = "swap not reported"
                findings.append(
                    make_finding(
                        finding="Elevated memory pressure or swap growth",
                        evidence=f"{avail_part}, pressure={pressure}, {swap_part}.",
                        severity=sev,
                        next_step=(
                            "Inspect top memory consumers and close unused apps, browsers, or finished lanes manually."
                        ),
                        category="swap_memory_pressure",
                        key="swap_memory_pressure:machine",
                    )
                )

    if budget_exceeded:
        notes.append(
            f"Evaluation reached time budget ({time_budget_seconds:.2f}s); "
            "remaining checks were skipped to keep sampling bounded."
        )

    compact = _compact_sample_for_history(bounded_sample, epoch, excluded_roots=excluded)
    updated_history = (list(history) + [compact])[-MAX_HISTORY_SAMPLES:]
    return findings, updated_history, notes


def select_notifications(
    findings: list[dict[str, Any]],
    notify_state: dict[str, Any],
    now_epoch: float,
    *,
    min_severity: str = "warn",
    cooldown_seconds: int = DEFAULT_NOTIFY_COOLDOWN_SECONDS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Select findings that cross the notify bar and are not in cooldown."""
    min_rank = SEVERITY_RANK.get(min_severity, SEVERITY_RANK["warn"])
    raw_sent = notify_state.get("sent") if isinstance(notify_state, dict) else None
    sent_map: dict[str, dict[str, Any]] = {}
    if isinstance(raw_sent, dict):
        for k, v in raw_sent.items():
            if not isinstance(k, str) or not isinstance(v, dict):
                continue
            ep, ep_ok = _parse_nonneg_float(v.get("epoch"), 0.0)
            if not ep_ok or v.get("epoch") is None:
                continue
            sent_map[k] = {"epoch": ep, "severity": str(v.get("severity") or "info")}
    to_notify: list[dict[str, Any]] = []

    for item in findings:
        sev = str(item.get("severity") or "info")
        rank = SEVERITY_RANK.get(sev, 0)
        if rank < min_rank:
            continue
        key = str(item.get("key") or item.get("finding") or "")
        prev = sent_map.get(key)
        should_send = True
        if isinstance(prev, dict):
            last_epoch, _ = _parse_nonneg_float(prev.get("epoch"), 0.0)
            last_rank = SEVERITY_RANK.get(str(prev.get("severity") or "info"), 0)
            if (now_epoch - last_epoch) < cooldown_seconds and rank <= last_rank:
                should_send = False
        if should_send:
            to_notify.append(item)
            sent_map[key] = {"epoch": now_epoch, "severity": sev}

    # Bound stored notification keys to avoid unbounded state growth.
    if len(sent_map) > 500:
        newest = sorted(sent_map.items(), key=lambda kv: kv[1]["epoch"], reverse=True)[:500]
        sent_map = dict(newest)

    return to_notify, {"schema_version": CORE_SCHEMA_VERSION, "sent": sent_map}


def dispatch_notifications(
    to_notify: list[dict[str, Any]],
    notify_cmd: list[str] | None,
    *,
    timeout_seconds: float = DEFAULT_NOTIFY_TIMEOUT_SECONDS,
) -> str | None:
    """Invoke an optional platform-provided notifier hook with JSON payload on stdin."""
    if not to_notify or not notify_cmd:
        return None
    payload = json.dumps({"schema_version": CORE_SCHEMA_VERSION, "findings": to_notify})
    try:
        proc = _run_bounded_subprocess(
            notify_cmd,
            input_text=payload,
            timeout_seconds=timeout_seconds,
        )
    except (FileNotFoundError, PermissionError, OSError):
        return "Notifier hook command was missing or not executable; findings remain in latest-report.json."
    except subprocess.TimeoutExpired:
        return f"Notifier hook timed out after {timeout_seconds:.1f}s; findings remain in latest-report.json."
    except UnicodeDecodeError:
        return "Notifier hook produced unreadable output; findings remain in latest-report.json."
    if proc.returncode != 0:
        return f"Notifier hook exited with status {proc.returncode}; findings remain in latest-report.json."
    return None


def record_and_report(
    sample: dict[str, Any],
    *,
    state_dir: Path,
    work_repo_doctor_cmd: list[str] | None = None,
    work_repo_cwd: str | None = None,
    excluded_roots: list[str] | None = None,
    notify_cmd: list[str] | None = None,
    min_notify_severity: str = "warn",
    cooldown_seconds: int = DEFAULT_NOTIFY_COOLDOWN_SECONDS,
    time_budget_seconds: float = DEFAULT_TIME_BUDGET_SECONDS,
    doctor_timeout_seconds: float = DEFAULT_DOCTOR_TIMEOUT_SECONDS,
    notify_timeout_seconds: float = DEFAULT_NOTIFY_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """End-to-end sample ingestion, baseline update, report persistence, and notify gating."""
    notes: list[str] = []

    baseline_data, baseline_note = _load_json_dict(baseline_path_for(state_dir))
    if baseline_note:
        notes.append(baseline_note)
    raw_samples = (baseline_data or {}).get("samples")
    if raw_samples is None:
        history: list[dict[str, Any]] = []
    elif isinstance(raw_samples, list):
        history = list(raw_samples)
    else:
        notes.append("Baseline state 'samples' was not a list; starting fresh.")
        history = []

    notify_data, notify_load_note = _load_json_dict(notify_state_path_for(state_dir))
    if notify_load_note:
        notes.append(notify_load_note)
    if notify_data is not None and not isinstance(notify_data.get("sent", {}), dict):
        notes.append("Notify state 'sent' was not an object; resetting notify state.")
        notify_state: dict[str, Any] = {"schema_version": CORE_SCHEMA_VERSION, "sent": {}}
    else:
        notify_state = notify_data or {"schema_version": CORE_SCHEMA_VERSION, "sent": {}}

    doctor_result = run_work_repo_doctor_hook(
        work_repo_doctor_cmd,
        cwd=work_repo_cwd,
        timeout_seconds=doctor_timeout_seconds,
    )
    if doctor_result.note:
        notes.append(doctor_result.note)

    combined_excluded = list(excluded_roots or []) + list(doctor_result.excluded_roots)
    findings, updated_history, eval_notes = evaluate_sample(
        sample,
        history,
        excluded_roots=combined_excluded,
        time_budget_seconds=time_budget_seconds,
    )
    notes.extend(eval_notes)

    findings.extend(doctor_result.findings)
    findings.sort(key=lambda f: SEVERITY_RANK.get(str(f.get("severity")), 0), reverse=True)

    now_epoch = _parse_timestamp_epoch(sample.get("timestamp"))
    notified_count = 0
    final_notify_state = notify_state
    if notify_cmd:
        to_notify, candidate_notify_state = select_notifications(
            findings,
            notify_state,
            now_epoch,
            min_severity=min_notify_severity,
            cooldown_seconds=cooldown_seconds,
        )
        if to_notify:
            notify_err = dispatch_notifications(
                to_notify,
                notify_cmd,
                timeout_seconds=notify_timeout_seconds,
            )
            if notify_err:
                notes.append(notify_err)
            else:
                notified_count = len(to_notify)
                final_notify_state = candidate_notify_state

    # Deduplicate notes while preserving order.
    deduped_notes = list(dict.fromkeys(notes))

    machine = sample.get("machine") if isinstance(sample.get("machine"), dict) else {}
    cpus_val, _ = _parse_nonneg_int(machine.get("cpus"), 1)
    mem_val, _ = _parse_nonneg_int(machine.get("memory_total_bytes"), 0)
    swap_val, _ = _parse_nonneg_int(machine.get("swap_total_bytes"), 0)
    report: dict[str, Any] = {
        "schema_version": CORE_SCHEMA_VERSION,
        "timestamp": sample.get("timestamp") or datetime.fromtimestamp(now_epoch, tz=timezone.utc).isoformat(),
        "observe_only": True,
        "machine": {
            "cpus": max(cpus_val, 1),
            "memory_total_bytes": mem_val,
            "swap_total_bytes": swap_val,
            "os": str(machine.get("os") or "unknown"),
        },
        "baseline_samples": len(updated_history),
        "work_repo_doctor": {
            "status": doctor_result.status,
            "excluded_roots": combined_excluded,
        },
        "findings": findings,
        "notified_count": notified_count,
        "notes": deduped_notes,
        "report_path": str(report_path_for(state_dir)),
    }

    _atomic_write_json(
        baseline_path_for(state_dir),
        {"schema_version": CORE_SCHEMA_VERSION, "samples": updated_history},
    )
    _atomic_write_json(notify_state_path_for(state_dir), final_notify_state)
    _atomic_write_json(report_path_for(state_dir), report)
    return report


def format_report_text(report: dict[str, Any]) -> str:
    """Render a human-readable summary for `groundwork doctor`."""
    machine = report.get("machine") or {}
    lines = [
        f"Groundwork resource watch ({report.get('timestamp', 'unknown')})",
        (
            f"Machine: {machine.get('os', 'unknown')} | "
            f"{machine.get('cpus', '?')} CPUs | "
            f"{_format_bytes(machine.get('memory_total_bytes') or 0)} RAM | "
            f"baseline samples: {report.get('baseline_samples', 0)}"
        ),
    ]

    findings = report.get("findings") or []
    if not findings:
        lines.append("Status: OK (no resource drift or pressure findings).")
    else:
        lines.append(f"Findings ({len(findings)}) — observe and advise only (no automatic action taken):")
        for item in findings:
            sev = str(item.get("severity") or "info").upper()
            lines.append(f"  [{sev}] {item.get('finding', '')}")
            lines.append(f"    Evidence:  {item.get('evidence', '')}")
            lines.append(f"    Next step: {item.get('next_step', '')}")

    notes = report.get("notes") or []
    if notes:
        lines.append("Notes:")
        for note in notes:
            lines.append(f"  - {note}")

    return "\n".join(lines) + "\n"


def _read_json_input(path: str) -> Any:
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    return json.loads(raw)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="resource_watch.py",
        description="Shared machine-layer resource watch (observe and advise only).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_rec = sub.add_parser("record", help="Ingest a sample JSON, update baseline, and emit report.")
    p_rec.add_argument("--sample", default="-", help="Path to sample JSON or '-' for stdin.")
    p_rec.add_argument("--state-dir", default="", help="Override state directory.")
    p_rec.add_argument("--format", choices=("text", "json"), default="text")
    p_rec.add_argument(
        "--work-repo-doctor-cmd",
        default="",
        help=(
            "Optional command string (shell-split via shlex) to invoke a work-repo "
            "machine doctor, e.g. './tools/agent doctor --machine --json'."
        ),
    )
    p_rec.add_argument("--work-repo-cwd", default=None, help="Optional working directory for work-repo doctor.")
    p_rec.add_argument("--exclude-root", action="append", default=[], help="Path root owned by a work-repo doctor.")
    p_rec.add_argument(
        "--notify-cmd",
        default="",
        help="Optional platform notifier hook command string (shell-split via shlex).",
    )
    p_rec.add_argument("--min-notify-severity", choices=SEVERITY_LEVELS, default="warn")
    p_rec.add_argument("--cooldown-seconds", type=int, default=DEFAULT_NOTIFY_COOLDOWN_SECONDS)
    p_rec.add_argument("--time-budget", type=float, default=DEFAULT_TIME_BUDGET_SECONDS)

    p_rep = sub.add_parser("report", help="Print the latest persisted report for groundwork doctor.")
    p_rep.add_argument("--state-dir", default="", help="Override state directory.")
    p_rep.add_argument("--format", choices=("text", "json"), default="text")

    p_chk = sub.add_parser("check-finding", help="Validate finding JSON against the shared contract.")
    p_chk.add_argument("input", nargs="?", default="-", help="Path to finding JSON or '-' for stdin.")

    args = parser.parse_args(argv)

    if args.command == "record":
        try:
            sample = _read_json_input(args.sample)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: could not read sample JSON: {exc}", file=sys.stderr)
            return 2
        if not isinstance(sample, dict):
            print("error: sample JSON must be an object", file=sys.stderr)
            return 2
        try:
            doctor_cmd = shlex.split(args.work_repo_doctor_cmd) if args.work_repo_doctor_cmd.strip() else None
            notify_cmd = shlex.split(args.notify_cmd) if args.notify_cmd.strip() else None
        except ValueError as exc:
            print(f"error: invalid hook command syntax: {exc}", file=sys.stderr)
            return 2
        sdir = Path(args.state_dir) if args.state_dir else default_state_dir()
        report = record_and_report(
            sample,
            state_dir=sdir,
            work_repo_doctor_cmd=doctor_cmd,
            work_repo_cwd=args.work_repo_cwd,
            excluded_roots=args.exclude_root,
            notify_cmd=notify_cmd,
            min_notify_severity=args.min_notify_severity,
            cooldown_seconds=args.cooldown_seconds,
            time_budget_seconds=args.time_budget,
        )
        if args.format == "json":
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            sys.stdout.write(format_report_text(report))
        return 0

    if args.command == "report":
        sdir = Path(args.state_dir) if args.state_dir else default_state_dir()
        rpath = report_path_for(sdir)
        data, err = _load_json_dict(rpath)
        if err:
            print(f"error: {err}", file=sys.stderr)
            return 2
        if data is None:
            if args.format == "json":
                print(json.dumps({"schema_version": CORE_SCHEMA_VERSION, "findings": [], "notes": ["No resource-watch report recorded yet."]}))
            else:
                print("Groundwork resource watch: no report recorded yet.")
            return 0
        if args.format == "json":
            print(json.dumps(data, indent=2, sort_keys=True))
        else:
            sys.stdout.write(format_report_text(data))
        return 0

    if args.command == "check-finding":
        try:
            raw = _read_json_input(args.input)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: could not read finding JSON: {exc}", file=sys.stderr)
            return 2
        items = raw if isinstance(raw, list) else [raw]
        all_errors: list[str] = []
        for idx, item in enumerate(items):
            for err in validate_finding(item):
                all_errors.append(f"item[{idx}]: {err}")
        if all_errors:
            for line in all_errors:
                print(f"FAIL: {line}", file=sys.stderr)
            return 1
        print(f"OK: {len(items)} finding(s) match contract.")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
