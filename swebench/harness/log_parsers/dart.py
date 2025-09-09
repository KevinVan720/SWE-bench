import json
from typing import Any

from swebench.harness.constants import MAP_REPO_VERSION_TO_SPECS_DART, TestStatus
from swebench.harness.test_spec.test_spec import TestSpec


def _normalize_status(result: str, skipped: bool | None = None) -> str:
    if skipped:
        return TestStatus.PASSED.value
    r = (result or "").lower()
    if r == "success":
        return TestStatus.PASSED.value
    if r == "failure":
        return TestStatus.FAILED.value
    if r == "error":
        return TestStatus.ERROR.value
    return TestStatus.ERROR.value


def parse_dart_or_flutter_json(log_content: str, test_spec: TestSpec) -> dict[str, str]:
    """
    Parse output from `dart test -r json` or `flutter test -r json`.

    Builds a status map keyed by both test name and file::name to maximize matching
    with gold test identifiers.
    """
    status_map: dict[str, str] = {}
    id_to_name: dict[int, str] = {}
    id_to_suite: dict[int, int] = {}
    suite_to_path: dict[int, str] = {}

    for raw_line in log_content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Lines may include non-JSON; ignore failures to parse
        obj: dict[str, Any]
        try:
            obj = json.loads(line)
        except Exception:
            continue
        typ = obj.get("type")
        if typ == "suite":
            suite = obj.get("suite") or {}
            suite_id = suite.get("id")
            path = suite.get("path") or suite.get("url") or ""
            # Normalize absolute file URLs to repo-relative paths if present
            if isinstance(path, str) and path.startswith("file:///testbed/"):
                path = path.replace("file:///testbed/", "")
            if isinstance(suite_id, int) and isinstance(path, str):
                suite_to_path[suite_id] = path
        elif typ in ("test", "testStart"):
            # Dart JSON reporter emits "testStart" for test metadata; support both
            test = obj.get("test") or {}
            test_id = test.get("id")
            name = test.get("name") or ""
            suite_id = test.get("suiteID")
            if isinstance(test_id, int) and isinstance(name, str):
                id_to_name[test_id] = name
            if isinstance(test_id, int) and isinstance(suite_id, int):
                id_to_suite[test_id] = suite_id
        elif typ == "testDone":
            test_id = obj.get("testID")
            result = obj.get("result")
            skipped = obj.get("skipped") or False
            if isinstance(test_id, int):
                name = id_to_name.get(test_id)
                suite_id = id_to_suite.get(test_id)
                path = suite_to_path.get(suite_id, "") if suite_id is not None else ""
                status = _normalize_status(result, bool(skipped))
                if name:
                    status_map[name] = status
                    if path:
                        status_map[f"{path}::{name}"] = status
        # ignore other event types

    return status_map


MAP_REPO_TO_PARSER_DART = {
    repo: parse_dart_or_flutter_json for repo in MAP_REPO_VERSION_TO_SPECS_DART.keys()
}


