from __future__ import annotations

import json
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import docker

from swebench.harness.constants import (
    DOCKER_PATCH,
    DOCKER_USER,
    DOCKER_WORKDIR,
    LOG_TEST_OUTPUT,
    RUN_EVALUATION_LOG_DIR,
    SWEbenchInstance,
    TestStatus,
)
from swebench.harness.docker_build import (
    build_container,
    build_env_images,
    close_logger,
    setup_logger,
)
from swebench.harness.docker_utils import copy_to_container, exec_run_with_timeout, remove_image
from swebench.harness.log_parsers import MAP_REPO_TO_PARSER
from swebench.harness.test_spec.test_spec import make_test_spec
import platform as py_platform


GIT_APPLY_CMDS = [
    # Prefer 3-way merge and whitespace-tolerant apply
    "git apply --verbose --3way --reject --ignore-space-change --ignore-whitespace",
    "git apply --verbose --3way --reject --ignore-space-change --ignore-whitespace -p0",
    "git apply --verbose --3way --reject --ignore-space-change --ignore-whitespace -p1",
    # Standard apply with different -p levels
    "git apply --verbose --reject --ignore-space-change --ignore-whitespace",
    "git apply --verbose --reject --ignore-space-change --ignore-whitespace -p0",
    "git apply --verbose --reject --ignore-space-change --ignore-whitespace -p1",
    "git apply --verbose --reject --whitespace=nowarn",
    # Fall back to patch with fuzz
    "patch --batch --fuzz=5 -p0 -i",
    "patch --batch --fuzz=5 -p1 -i",
]


def load_dataset_line(dataset_path: Path, instance_id: str) -> SWEbenchInstance:
    with open(dataset_path, "r") as f:
        for line in f:
            obj = json.loads(line)
            if obj.get("instance_id") == instance_id:
                return obj  # type: ignore
    raise ValueError(f"Instance {instance_id} not found in {dataset_path}")


def compute_f2p_for_instance(dataset_path: Path, instance_id: str, run_id: str, arch_override: str | None = None) -> dict[str, Any]:
    instance = load_dataset_line(dataset_path, instance_id)
    
    # Architecture selection logic
    if arch_override:
        arch = arch_override
    else:
        # Check if this is a Dart package
        repo = instance.get("repo")
        version = str(instance.get("version")) if instance.get("version") is not None else None
        # For Dart repos, use pull_number as version if version is not set
        if version is None and "pull_number" in instance:
            version = str(instance["pull_number"])
        
        is_dart_package = False
        if isinstance(repo, str) and version:
            from swebench.harness.constants.dart import MAP_REPO_VERSION_TO_SPECS_DART
            repo_specs = MAP_REPO_VERSION_TO_SPECS_DART.get(repo, {})
            is_dart_package = version in repo_specs
        
        # Check if this is a Flutter package (needs x86_64) vs pure Dart (can use ARM64)
        from swebench.harness.constants.dart import MAP_REPO_VERSION_TO_SPECS_DART
        repo_specs = MAP_REPO_VERSION_TO_SPECS_DART.get(repo, {}).get(version, {})
        install_list = repo_specs.get("install", [])
        test_cmd_list = repo_specs.get("test_cmd", [])
        spec_str = "\n".join(install_list + test_cmd_list).lower()
        is_flutter = ("flutter " in spec_str)
        
        # Both Flutter and pure Dart can use native architecture since we build Flutter from source
        host_arch = py_platform.machine()
        arch = "arm64" if host_arch in ("arm64", "aarch64") else "x86_64"
    test_spec = make_test_spec(instance, arch=arch)

    client = docker.from_env(timeout=600)  # 10 minute timeout for Docker builds
    # Build env images (base handled within). Force rebuild to ensure latest Flutter-enabled images.
    build_env_images(client, [test_spec], force_rebuild=True, max_workers=1)

    # Prepare log dir
    model_name = "gold"
    log_dir = RUN_EVALUATION_LOG_DIR / run_id / model_name.replace("/", "__") / instance_id
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = setup_logger(instance_id, log_dir / "compute_f2p.log")

    container = None
    try:
        # Build/start container
        container = build_container(test_spec, client, run_id, logger, nocache=False, force_rebuild=True)
        container.start()

        # Write eval script and copy in
        eval_file = log_dir / "eval.sh"
        eval_file.write_text(test_spec.eval_script)
        copy_to_container(container, eval_file, PurePosixPath("/eval.sh"))

        # Baseline run (before applying gold patch)
        baseline_path = log_dir / ("baseline_" + LOG_TEST_OUTPUT)
        baseline_out, baseline_timed_out, _ = exec_run_with_timeout(container, "/bin/bash /eval.sh", timeout=int(os.environ.get("SB_TEST_TIMEOUT", "3600")))
        baseline_path.write_text(baseline_out)
        if baseline_timed_out:
            raise RuntimeError("Baseline timed out")

        # Apply gold patch
        patch_file = log_dir / "patch.diff"
        patch_file.write_text(instance.get("patch") or "")
        copy_to_container(container, patch_file, PurePosixPath(DOCKER_PATCH))
        applied = False
        for cmd in GIT_APPLY_CMDS:
            res = container.exec_run(f"{cmd} {DOCKER_PATCH}", workdir=DOCKER_WORKDIR, user=DOCKER_USER)
            if res.exit_code == 0:
                applied = True
                break
        if not applied:
            raise RuntimeError("Failed to apply patch")

        # Post-patch run
        post_path = log_dir / LOG_TEST_OUTPUT
        post_out, post_timed_out, _ = exec_run_with_timeout(container, "/bin/bash /eval.sh", timeout=int(os.environ.get("SB_TEST_TIMEOUT", "3600")))
        post_path.write_text(post_out)
        if post_timed_out:
            raise RuntimeError("Post-patch timed out")

        # Parse logs
        parser = MAP_REPO_TO_PARSER.get(test_spec.repo)
        if parser is None:
            raise RuntimeError(f"No parser registered for repo {test_spec.repo}")
        baseline_map = parser(baseline_out, test_spec)
        post_map = parser(post_out, test_spec)

        # Use file::name keys
        keys = {k for k in post_map.keys() if "::" in k}
        f2p = [
            k
            for k in sorted(keys)
            if (baseline_map.get(k) in (TestStatus.FAILED.value, TestStatus.ERROR.value))
            and (post_map.get(k) == TestStatus.PASSED.value)
        ]
        p2p = [
            k
            for k in sorted(keys)
            if (baseline_map.get(k) == TestStatus.PASSED.value)
            and (post_map.get(k) == TestStatus.PASSED.value)
        ]
        result = {"instance_id": instance_id, "FAIL_TO_PASS": f2p, "PASS_TO_PASS": p2p}
        (log_dir / "computed_test_fields.json").write_text(json.dumps(result, indent=2))
        return result
    finally:
        try:
            if container is not None:
                container.stop()
                container.remove()
        except Exception:
            pass
        # Proactively clean up images to save disk space
        try:
            # Always remove per-instance eval image
            remove_image(client, test_spec.instance_image_key, "quiet")
            # Optionally remove env image if requested
            if os.environ.get("SB_CLEAN_ENV_IMAGES", "0") == "1":
                remove_image(client, test_spec.env_image_key, "quiet")
        except Exception:
            pass
        close_logger(logger)


if __name__ == "__main__":
    if len(sys.argv) < 4:
        print("Usage: python -m swebench.collect.compute_f2p_single <dataset_path.jsonl> <instance_id> <run_id> [arch]")
        sys.exit(1)
    dataset = Path(sys.argv[1])
    instance_id = sys.argv[2]
    run_id = sys.argv[3]
    arch = sys.argv[4] if len(sys.argv) > 4 else None
    res = compute_f2p_for_instance(dataset, instance_id, run_id, arch_override=arch)
    print(json.dumps(res, indent=2))


