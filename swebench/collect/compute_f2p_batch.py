from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Iterable

from swebench.collect.compute_f2p_single import compute_f2p_for_instance
from swebench.harness.constants.dart import MAP_REPO_VERSION_TO_SPECS_DART
from swebench.harness.constants import RUN_EVALUATION_LOG_DIR


def load_instances(dataset_path: Path) -> list[dict]:
    instances: list[dict] = []
    with dataset_path.open("r") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj.get("instance_id"), str):
                instances.append(obj)
    return instances


def iter_slice(items: list[str], start: int | None, end: int | None) -> Iterable[str]:
    s = start if start is not None else 0
    e = end if end is not None else len(items)
    return items[s:e]


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch compute FAIL_TO_PASS/PASS_TO_PASS for instances.")
    parser.add_argument("dataset", type=Path, help="Path to dataset JSONL")
    parser.add_argument("run_id", type=str, help="Run ID used for logs directory")
    parser.add_argument("--arch", type=str, default=None, choices=["arm64", "x86_64"], help="Override architecture")
    parser.add_argument("--start", type=int, default=None, help="Start index (inclusive)")
    parser.add_argument("--end", type=int, default=None, help="End index (exclusive)")
    parser.add_argument("--only-missing", action="store_true", help="Skip instances that already have computed_test_fields.json")
    args = parser.parse_args()

    instances = load_instances(args.dataset)
    total = len(instances)
    print(f"Total instances in dataset: {total}")

    ok = 0
    fail = 0
    for idx, inst in enumerate(iter_slice(instances, args.start, args.end), 1):
        instance_id = inst["instance_id"]
        # Skip if already computed
        if args.only_missing:
            out_dir = RUN_EVALUATION_LOG_DIR / args.run_id / "gold" / instance_id
            if (out_dir / "computed_test_fields.json").exists():
                print(f"[{idx}] {instance_id}: SKIP (already computed)")
                continue
        try:
            # Choose arch: Force x86_64 for all Dart packages since Flutter Linux releases are x86_64 only
            # and Rosetta emulation is enabled in Docker
            chosen_arch = args.arch
            if chosen_arch is None:
                repo = inst.get("repo")
                version = str(inst.get("version")) if inst.get("version") is not None else None
                # For Dart repos, use pull_number as version if version is not set
                if version is None and "pull_number" in inst:
                    version = str(inst["pull_number"])
                
                # Check if this is a Dart package by looking at the constants
                is_dart_package = False
                if isinstance(repo, str) and version:
                    repo_specs = MAP_REPO_VERSION_TO_SPECS_DART.get(repo, {})
                    is_dart_package = version in repo_specs
                
                # Force x86_64 for all Dart packages, use host arch for others
                if is_dart_package:
                    chosen_arch = "x86_64"
                else:
                    import platform as py_platform
                    host_arch = py_platform.machine()
                    chosen_arch = "arm64" if host_arch in ("arm64", "aarch64") else "x86_64"

            res = compute_f2p_for_instance(args.dataset, instance_id, args.run_id, arch_override=chosen_arch)
            ok += 1
            print(
                f"[{idx}] {instance_id}: OK (F2P={len(res.get('FAIL_TO_PASS', []))}, P2P={len(res.get('PASS_TO_PASS', []))})"
            )
        except Exception as exc:
            fail += 1
            print(f"[{idx}] {instance_id}: ERROR {exc}")
    print(f"Done. ok={ok} fail={fail}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())


