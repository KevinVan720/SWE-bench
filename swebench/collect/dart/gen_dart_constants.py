import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import logging
from dataclasses import dataclass
from typing import Optional, Tuple

import requests


GITHUB_API = "https://api.github.com"
LOGGER_NAME = "gen_dart_constants"

# Global cache for Flutter releases data
_flutter_releases_cache = None


@dataclass
class PubspecInfo:
    is_flutter: bool
    dart_constraint: Optional[str]
    flutter_constraint: Optional[str]


def get_auth_header() -> dict:
    token = os.environ.get("GITHUB_TOKENS") or os.environ.get("GITHUB_TOKEN")
    if token:
        # GITHUB_TOKENS might be multiple; use the first
        token = token.split(",")[0].strip()
        return {"Authorization": f"token {token}"}
    return {}


def get_default_branch(owner: str, repo: str) -> Optional[str]:
    url = f"{GITHUB_API}/repos/{owner}/{repo}"
    r = requests.get(url, headers=get_auth_header(), timeout=30)
    if r.status_code == 200:
        return r.json().get("default_branch")
    return None


def fetch_pubspec(owner: str, repo: str, branch: str) -> Optional[str]:
    # Try GitHub contents API first to avoid raw path issues
    url = f"{GITHUB_API}/repos/{owner}/{repo}/contents/pubspec.yaml?ref={branch}"
    r = requests.get(url, headers=get_auth_header(), timeout=30)
    if r.status_code == 200:
        data = r.json()
        if isinstance(data, dict) and data.get("content"):
            try:
                return base64.b64decode(data["content"]).decode("utf-8", errors="ignore")
            except Exception:
                pass
    # Fallback to raw URL
    raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/pubspec.yaml"
    r = requests.get(raw, timeout=30)
    if r.status_code == 200:
        return r.text
    return None


def parse_pubspec(content: str) -> PubspecInfo:
    lines = content.splitlines()
    in_environment = False
    in_dependencies = False
    in_dev_dependencies = False
    in_flutter_top = False
    env_indent = None
    deps_indent = None
    dev_deps_indent = None
    flutter_top_indent = None

    dart_constraint = None
    flutter_constraint = None
    is_flutter = False

    def indent_of(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    for raw in lines:
        line = raw.rstrip()
        if not line or line.strip().startswith("#"):
            continue

        # Detect top-level sections and track indentation scopes
        if re.match(r"^environment:\s*$", line):
            in_environment = True
            env_indent = indent_of(line)
            continue
        if in_environment and indent_of(line) <= (env_indent or 0) and not line.startswith(" "):
            in_environment = False

        if re.match(r"^dependencies:\s*$", line):
            in_dependencies = True
            deps_indent = indent_of(line)
            continue
        if in_dependencies and indent_of(line) <= (deps_indent or 0) and not line.startswith(" "):
            in_dependencies = False

        if re.match(r"^dev_dependencies:\s*$", line):
            in_dev_dependencies = True
            dev_deps_indent = indent_of(line)
            continue
        if in_dev_dependencies and indent_of(line) <= (dev_deps_indent or 0) and not line.startswith(" "):
            in_dev_dependencies = False

        if re.match(r"^flutter:\s*$", line):
            in_flutter_top = True
            flutter_top_indent = indent_of(line)
            continue
        if in_flutter_top and indent_of(line) <= (flutter_top_indent or 0) and not line.startswith(" "):
            in_flutter_top = False

        # Parse environment constraints
        if in_environment:
            m_sdk = re.search(r"sdk:\s*['\"]?([^'\"]+)['\"]?", line)
            if m_sdk and dart_constraint is None:
                dart_constraint = m_sdk.group(1).strip()
                continue
            m_flutter = re.search(r"flutter:\s*['\"]?([^'\"]+)['\"]?", line)
            if m_flutter and flutter_constraint is None:
                flutter_constraint = m_flutter.group(1).strip()
                continue

        # Heuristics for Flutter package
        if in_dependencies or in_dev_dependencies:
            # flutter:
            if re.match(r"^\s*flutter:\s*$", line):
                # next lines may contain sdk: flutter
                is_flutter = True
            if re.search(r"sdk:\s*flutter", line):
                is_flutter = True

        # Top-level flutter: also indicates Flutter package
        if in_flutter_top:
            is_flutter = True

    return PubspecInfo(is_flutter=is_flutter, dart_constraint=dart_constraint, flutter_constraint=flutter_constraint)


def choose_dart_version(constraint: Optional[str], pr_date: Optional[dt.datetime] = None) -> str:
    """
    Pick a representative Dart SDK that satisfies the pubspec constraint.
    Uses official Flutter releases to get accurate Dart versions and release dates.
    """
    # Get Dart versions from Flutter releases (more accurate than hardcoded list)
    flutter_releases = load_flutter_releases()
    if not flutter_releases:
        # Fallback to latest known if API fails
        return "3.9.2"
    
    # Extract unique Dart versions with their earliest release dates
    dart_versions = {}
    for release in flutter_releases:
        dart_ver = release["dart"]
        release_date = release.get("release_date")
        if dart_ver and release_date:
            try:
                date_obj = dt.datetime.fromisoformat(release_date.replace("Z", "+00:00"))
                if dart_ver not in dart_versions or date_obj < dart_versions[dart_ver]:
                    dart_versions[dart_ver] = date_obj
            except:
                continue
    
    # Filter by PR date if provided (only versions released before/on PR date)
    available_versions = list(dart_versions.keys())
    if pr_date:
        available_versions = [
            ver for ver, rel_date in dart_versions.items()
            if rel_date <= pr_date
        ]
    
    if not available_versions:
        return "2.18.6"  # Safe fallback
    
    # Sort versions by semver
    available_versions.sort(key=_parse_semver_tuple)
    
    if not constraint:
        return available_versions[-1]  # Latest available
    
    # Try to find explicit lower bound first
    try:
        lb = _constraint_lower_bound(constraint)
        if lb:
            # Find the latest version that satisfies the constraint
            lb_tuple = _parse_semver_tuple(lb)
            candidates = [v for v in available_versions if _parse_semver_tuple(v) >= lb_tuple]
            return candidates[-1] if candidates else available_versions[-1]
    except Exception:
        pass
    
    # Parse constraint for version bounds
    c = constraint.replace(" ", "")
    
    # Handle version range constraints
    if re.search(r"<3(\.0\.0)?", c) and not re.search(r">=?3", c):
        # Constraint excludes 3.x - choose highest 2.x
        candidates = [v for v in available_versions if _parse_semver_tuple(v)[0] < 3]
        return candidates[-1] if candidates else available_versions[-1]
    
    if re.search(r">=?3", c) and not re.search(r"<", c):
        # Constraint requires 3.x+ - choose latest available 3.x+
        candidates = [v for v in available_versions if _parse_semver_tuple(v)[0] >= 3]
        return candidates[-1] if candidates else available_versions[-1]
    
    # Specific lower bound patterns
    patterns = [
        (r">=?2\.19", (2, 19, 0)),
        (r">=?2\.18", (2, 18, 0)),
        (r">=?2\.17", (2, 17, 0)),
    ]
    
    for pattern, min_tuple in patterns:
        if re.search(pattern, c):
            candidates = [v for v in available_versions if _parse_semver_tuple(v) >= min_tuple]
            return candidates[-1] if candidates else available_versions[-1]
    
    # Default: return latest available
    return available_versions[-1]


def choose_flutter_version(constraint: Optional[str]) -> str:
    """
    Pick a representative Flutter SDK within constraint.
    Coarse mapping by major ranges.
    """
    if not constraint:
        return "3.22.2"
    c = constraint.replace(" ", "")
    # Old 1.x line
    if re.search(r"<2(\.0\.0)?", c):
        return "1.22.6"
    # 2.x range
    if re.search(r">=?2", c) and (re.search(r"<3", c) or not re.search(r">=?3", c)):
        return "2.10.5"
    # 3.x range
    return "3.22.2"


def load_flutter_releases() -> list[dict]:
    """Return stable Flutter releases with version, dart_sdk_version, and release_date if present."""
    global _flutter_releases_cache
    
    # Return cached result if available
    if _flutter_releases_cache is not None:
        return _flutter_releases_cache
    
    # Skip loading if environment variable is set (for testing/debugging)
    if os.environ.get("SB_SKIP_FLUTTER_RELEASES"):
        logging.getLogger(LOGGER_NAME).info("Skipping Flutter releases fetch (SB_SKIP_FLUTTER_RELEASES set)")
        _flutter_releases_cache = []
        return _flutter_releases_cache
    
    url = "https://storage.googleapis.com/flutter_infra_release/releases/releases_linux.json"
    try:
        logging.getLogger(LOGGER_NAME).info("Fetching Flutter releases mapping …")
        r = requests.get(url, timeout=30)
        if r.status_code != 200:
            logging.getLogger(LOGGER_NAME).warning(
                f"Flutter releases mapping HTTP {r.status_code}"
            )
            _flutter_releases_cache = []
            return _flutter_releases_cache
        data = r.json()
        releases = data.get("releases", [])
        logging.getLogger(LOGGER_NAME).info(
            f"Flutter releases entries: {len(releases)}"
        )
        out = []
        for rel in releases:
            if rel.get("channel") != "stable":
                continue
            ver = rel.get("version")
            dart_ver = rel.get("dart_sdk_version")
            if not ver or not dart_ver:
                continue
            m = re.search(r"\b(\d+\.\d+\.\d+)\b", str(dart_ver))
            dart_clean = m.group(1) if m else str(dart_ver)
            out.append({
                "version": ver,
                "dart": dart_clean,
                "release_date": rel.get("release_date"),
            })
        _flutter_releases_cache = out
        return _flutter_releases_cache
    except Exception:
        logging.getLogger(LOGGER_NAME).exception("Failed to load Flutter releases mapping")
        _flutter_releases_cache = []
        return _flutter_releases_cache


def load_flutter_dart_map() -> dict:
    rels = load_flutter_releases()
    mapping = {r["version"]: r["dart"] for r in rels}
    logging.getLogger(LOGGER_NAME).info(
        f"Flutter→Dart versions mapped: {len(mapping)}"
    )
    return mapping


def _parse_semver_tuple(v: str) -> Tuple[int, int, int]:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", v)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _constraint_lower_bound(constraint: Optional[str]) -> Optional[str]:
    if not constraint:
        return None
    c = constraint.replace(" ", "")
    m = re.search(r"\^(\d+\.\d+\.\d+)", c)
    if m:
        return m.group(1)
    m = re.search(r">=\s*(\d+\.\d+\.\d+)", c)
    if m:
        return m.group(1)
    m = re.search(r"\b(\d+\.\d+\.\d+)\b", c)
    if m:
        return m.group(1)
    return None


def pick_flutter_and_dart(flutter_constraint: Optional[str], dart_constraint: Optional[str], pr_date: Optional[dt.datetime] = None) -> Tuple[str, str]:
    """Pick minimum stable Flutter that satisfies BOTH:
    - the Flutter SDK constraint lower bound, and
    - the Dart SDK lower bound (mapped to the earliest Flutter whose Dart ≥ required Dart).
    Then map to normalized Dart via Flutter→Dart mapping.
    """
    flutter_to_dart = load_flutter_dart_map()  # stable-only, dart normalized
    if not flutter_to_dart:
        fv = choose_flutter_version(flutter_constraint)
        return fv, choose_dart_version(dart_constraint, pr_date)

    known = sorted(flutter_to_dart.keys(), key=_parse_semver_tuple)

    lower_flutter = _constraint_lower_bound(flutter_constraint)
    lower_dart = _constraint_lower_bound(dart_constraint)

    # Earliest Flutter whose mapped Dart ≥ lower_dart
    dart_implied_flutter = None
    if lower_dart:
        ld = _parse_semver_tuple(lower_dart)
        for v in known:
            dv = flutter_to_dart.get(v)
            if dv and _parse_semver_tuple(dv) >= ld:
                dart_implied_flutter = v
                break

    # Target lower bound in Flutter space is the max of (flutter lower bound, dart-implied lower bound)
    target_lower = None
    if lower_flutter and dart_implied_flutter:
        target_lower = max(lower_flutter, dart_implied_flutter, key=_parse_semver_tuple)
    elif lower_flutter:
        target_lower = lower_flutter
    elif dart_implied_flutter:
        target_lower = dart_implied_flutter

    chosen = None
    if target_lower:
        tlb = _parse_semver_tuple(target_lower)
        for v in known:
            if _parse_semver_tuple(v) >= tlb:
                chosen = v
                break
    if not chosen:
        chosen = known[0]

    dart = flutter_to_dart.get(chosen) or choose_dart_version(dart_constraint, pr_date)
    return chosen, dart


def get_pr_created_at(owner: str, repo: str, pr_number: str) -> Optional[dt.datetime]:
    try:
        url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}"
        r = requests.get(url, headers=get_auth_header(), timeout=30)
        if r.status_code != 200:
            return None
        created_at = r.json().get("created_at")
        if not created_at:
            return None
        # e.g., 2024-06-01T12:34:56Z
        return dt.datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except Exception:
        return None


def select_flutter_by_pr_date(owner: str, name: str, pr_number: str) -> Tuple[str, str]:
    """Pick the latest stable Flutter release available on or before the PR creation date."""
    releases = load_flutter_releases()
    if not releases:
        # Fallback: pick the latest overall
        m = load_flutter_dart_map()
        if not m:
            return ("3.22.2", "3.4.3")
        latest = sorted(m.keys(), key=_parse_semver_tuple)[-1]
        return latest, m[latest]

    created_at = get_pr_created_at(owner, name, pr_number)
    if created_at is not None:
        releases = [
            r for r in releases
            if r.get("release_date") and dt.datetime.fromisoformat(r["release_date"].replace("Z", "+00:00")) <= created_at
        ] or releases

    # Choose the max by semver among filtered releases
    chosen = sorted(releases, key=lambda r: _parse_semver_tuple(r["version"]))[-1]
    return chosen["version"], chosen["dart"]


def select_flutter_by_pr_date_only(pr_created_at: dt.datetime, flutter_constraint: Optional[str], dart_constraint: Optional[str]) -> Tuple[str, str]:
    """Pick the latest stable Flutter release available on or before the PR creation date."""
    releases = load_flutter_releases()
    if not releases:
        return ("3.22.2", "3.4.3")

    # Filter releases to only those available at PR creation time
    available_releases = [
        r for r in releases
        if r.get("release_date") and dt.datetime.fromisoformat(r["release_date"].replace("Z", "+00:00")) <= pr_created_at
    ]
    
    if not available_releases:
        available_releases = releases  # Fallback to all releases
    
    # Apply constraint filtering if provided
    if flutter_constraint:
        lower_flutter = _constraint_lower_bound(flutter_constraint)
        if lower_flutter:
            lower_tuple = _parse_semver_tuple(lower_flutter)
            available_releases = [
                r for r in available_releases 
                if _parse_semver_tuple(r["version"]) >= lower_tuple
            ]
    
    if dart_constraint:
        lower_dart = _constraint_lower_bound(dart_constraint)
        if lower_dart:
            lower_tuple = _parse_semver_tuple(lower_dart)
            available_releases = [
                r for r in available_releases 
                if _parse_semver_tuple(r["dart"]) >= lower_tuple
            ]
    
    if not available_releases:
        available_releases = releases  # Fallback if constraints are too restrictive
    
    # Choose the latest available version
    chosen = sorted(available_releases, key=lambda r: _parse_semver_tuple(r["version"]))[-1]
    return chosen["version"], chosen["dart"]


def select_flutter_by_date_and_constraints(
    owner: str,
    name: str,
    base_commit: str,
    pr_number: str,
    flutter_constraint: Optional[str],
    dart_constraint: Optional[str],
) -> Tuple[str, str]:
    releases = load_flutter_releases()
    if not releases:
        # Fall back to simple mapping when release metadata not available
        fv, dv = select_flutter_by_pr_date(owner, name, pr_number)
        return fv, dv

    # Filter by PR creation date if available
    created_at = get_pr_created_at(owner, name, pr_number)
    if created_at is not None:
        releases = [
            r
            for r in releases
            if r.get("release_date")
            and dt.datetime.fromisoformat(r["release_date"].replace("Z", "+00:00"))
            <= created_at
        ] or releases

    # Build Flutter->Dart map from filtered releases
    flutter_to_dart = {r["version"]: r["dart"] for r in releases}

    # Compute max Dart lower bound across all pubspecs at base_commit
    dart_lowers: list[str] = []
    for path in list_pubspec_paths(owner, name, base_commit):
        content = fetch_pubspec_at_path(owner, name, base_commit, path)
        if not content:
            continue
        info = parse_pubspec(content)
        lb = _constraint_lower_bound(info.dart_constraint)
        if lb:
            dart_lowers.append(lb)
    lb_top = _constraint_lower_bound(dart_constraint)
    if lb_top:
        dart_lowers.append(lb_top)
    max_dart = None
    if dart_lowers:
        max_dart = sorted(dart_lowers, key=_parse_semver_tuple)[-1]

    # Minimum flutter from flutter constraint lower bound
    min_flutter = _constraint_lower_bound(flutter_constraint)

    # Convert max_dart to minimum flutter requiring at least that dart
    req_flutter_from_dart = None
    if max_dart:
        for r in sorted(releases, key=lambda x: _parse_semver_tuple(x["version"])):
            if _parse_semver_tuple(r["dart"]) >= _parse_semver_tuple(max_dart):
                req_flutter_from_dart = r["version"]
                break

    # Final minimum flutter: max(min_flutter, req_flutter_from_dart)
    targets = [v for v in [min_flutter, req_flutter_from_dart] if v]
    min_required_flutter = None
    if targets:
        min_required_flutter = sorted(targets, key=_parse_semver_tuple)[-1]

    chosen = None
    if min_required_flutter:
        for r in sorted(releases, key=lambda x: _parse_semver_tuple(x["version"])):
            if _parse_semver_tuple(r["version"]) >= _parse_semver_tuple(min_required_flutter):
                chosen = r["version"]
                break
    if not chosen and releases:
        # fallback to latest by date bound
        chosen = sorted(releases, key=lambda x: _parse_semver_tuple(x["version"]))[-1]["version"]
    dart = flutter_to_dart.get(chosen) if chosen else None
    if not chosen or not dart:
        # final fallback to pick by PR date only
        return select_flutter_by_pr_date(owner, name, pr_number)
    return chosen, dart



def generate_constants(entries: list[Tuple[str, PubspecInfo]]) -> str:
    lines = []
    lines.append("# Generated by swebench.collect.gen_dart_constants.py\n")
    lines.append("\n")
    lines.append("MAP_REPO_VERSION_TO_SPECS_DART = {\n")
    for repo, info in entries:
        if info.is_flutter:
            flutter_ver, dart_ver = pick_flutter_and_dart(info.flutter_constraint)
        else:
            flutter_ver = None
            dart_ver = choose_dart_version(info.dart_constraint)
        install = "flutter pub get" if info.is_flutter else "dart pub get"
        test_cmd = "flutter test -r json" if info.is_flutter else "dart test -r json"
        lines.append(f"    \"{repo}\": {{\n")
        lines.append("        \"any\": {\n")
        lines.append(f"            \"install\": [\"{install}\"],\n")
        lines.append(f"            \"test_cmd\": [\"{test_cmd}\"],\n")
        if flutter_ver:
            lines.append("            \"docker_specs\": {\n")
            lines.append(f"                \"dart_sdk_version\": \"{dart_ver}\",\n")
            lines.append(f"                \"flutter_version\": \"{flutter_ver}\",\n")
            lines.append("            },\n")
        else:
            lines.append("            \"docker_specs\": {\n")
            lines.append(f"                \"dart_sdk_version\": \"{dart_ver}\",\n")
            lines.append("            },\n")
        lines.append("        },\n")
        lines.append("    },\n")
    lines.append("}\n")
    lines.append("\n")
    lines.append("MAP_REPO_TO_INSTALL_DART = {}\n")
    lines.append("\n")
    return "".join(lines)


def repo_slug_from_github_url(url: str) -> Optional[str]:
    m = re.search(r"github\.com/([^/]+)/([^/#?]+)", url)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    # Strip .git if present
    repo = re.sub(r"\.git$", "", repo)
    return f"{owner}/{repo}"


def load_repo_to_package_map(pubdev_rankings_path: str) -> dict:
    mapping = {}
    if not os.path.exists(pubdev_rankings_path):
        return mapping
    with open(pubdev_rankings_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            pkg = obj.get("name")
            gh = obj.get("github")
            if not pkg or not gh:
                continue
            slug = repo_slug_from_github_url(gh)
            if not slug:
                continue
            mapping[slug] = pkg
    return mapping


def pubdev_list_versions(package: str) -> list[dict]:
    # https://pub.dev/api/packages/<package>
    url = f"https://pub.dev/api/packages/{package}"
    r = requests.get(url, timeout=30)
    if r.status_code != 200:
        logging.getLogger(LOGGER_NAME).warning(
            f"pub.dev list versions HTTP {r.status_code} for package {package}"
        )
        return []
    data = r.json()
    versions = data.get("versions", [])
    # Normalize: ensure each entry has 'version', 'published', 'pubspec'
    out = []
    for v in versions:
        ver = v.get("version") or v.get("name")
        published = v.get("published")
        pubspec = v.get("pubspec")
        out.append({"version": ver, "published": published, "pubspec": pubspec})
    return out


def parse_pubspec_json(pubspec: dict) -> PubspecInfo:
    env = pubspec.get("environment", {}) or {}
    dart_constraint = env.get("sdk")
    flutter_constraint = env.get("flutter")
    deps = pubspec.get("dependencies", {}) or {}
    dev_deps = pubspec.get("dev_dependencies", {}) or {}
    is_flutter = False
    # Dependency shape can be {'flutter': {'sdk': 'flutter'}}
    def has_flutter(dep_map: dict) -> bool:
        val = dep_map.get("flutter")
        if isinstance(val, dict) and val.get("sdk") == "flutter":
            return True
        return False

    if has_flutter(deps) or has_flutter(dev_deps) or ("flutter" in pubspec):
        is_flutter = True
    return PubspecInfo(is_flutter=is_flutter, dart_constraint=dart_constraint, flutter_constraint=flutter_constraint)


def cutoff_check(published_iso: Optional[str], cutoff: Optional[dt.date]) -> bool:
    """Return True if this version should be included given cutoff.

    Semantics: include versions published ON or AFTER the cutoff date.
    """
    if cutoff is None or not published_iso:
        return True
    try:
        d = dt.datetime.fromisoformat(published_iso.replace("Z", "+00:00")).date()
        return d >= cutoff
    except Exception:
        return True


## Removed generate_constants_per_version (unused)


def generate_constants_per_pr(repo_to_prs: dict[str, list[Tuple[str, str, PubspecInfo, dt.datetime]]]) -> str:
    """Write constants keyed by PR number (string), similar to JS constants.

    repo_to_prs: repo -> list of (pr_number, base_commit, PubspecInfo, pr_created_at)
    """
    lines = []
    lines.append("# Generated by swebench.collect.gen_dart_constants.py (dataset mode)\n\n")
    lines.append("MAP_REPO_VERSION_TO_SPECS_DART = {\n")
    for repo, items in repo_to_prs.items():
        logging.getLogger(LOGGER_NAME).info(
            f"Writing PR-keyed specs for {repo}: {len(items)} PRs"
        )
        lines.append(f"    \"{repo}\": {{\n")
        seen_prs = set()
        for pr_number, base_commit, info, pr_created_at in items:
            key = str(pr_number)
            if key in seen_prs:
                continue
            seen_prs.add(key)
            try:
                if info.is_flutter:
                    # Use the PR creation date from dataset instead of making API calls
                    if pr_created_at:
                        flutter_ver, dart_ver = select_flutter_by_pr_date_only(pr_created_at, info.flutter_constraint, info.dart_constraint)
                    else:
                        # Fallback if no PR date available
                        flutter_ver, dart_ver = "3.22.2", "3.4.3"
                else:
                    # For Dart-only packages, use latest Dart available at PR creation time
                    dart_ver = choose_dart_version(info.dart_constraint, pr_created_at)
                    flutter_ver = None
            except Exception:
                logging.getLogger(LOGGER_NAME).exception(
                    f"PR mapping failed for {repo}#{key}; falling back"
                )
                flutter_ver = None
                # Use PR creation date from dataset for fallback case too
                dart_ver = choose_dart_version(info.dart_constraint, pr_created_at)
            install = "flutter pub get" if info.is_flutter else "dart pub get"
            test_cmd = "flutter test -r json" if info.is_flutter else "dart test -r json"
            lines.append(f"        \"{key}\": {{\n")
            lines.append(f"            \"install\": [\"{install}\"],\n")
            lines.append(f"            \"test_cmd\": [\"{test_cmd}\"],\n")
            if flutter_ver:
                lines.append("            \"docker_specs\": {\n")
                lines.append(f"                \"dart_sdk_version\": \"{dart_ver}\",\n")
                lines.append(f"                \"flutter_version\": \"{flutter_ver}\",\n")
                lines.append("            },\n")
            else:
                lines.append("            \"docker_specs\": {\n")
                lines.append(f"                \"dart_sdk_version\": \"{dart_ver}\",\n")
                lines.append("            },\n")
            lines.append("        },\n")
        lines.append("    },\n")
    lines.append("}\n\n")
    lines.append("MAP_REPO_TO_INSTALL_DART = {}\n\n")
    return "".join(lines)


def fetch_pubspec_at_ref(owner: str, repo: str, ref: str) -> Optional[str]:
    """Fetch pubspec.yaml at a specific git ref (branch, tag, or commit SHA)."""
    # Try GitHub contents API with ref
    url = f"{GITHUB_API}/repos/{owner}/{repo}/contents/pubspec.yaml?ref={ref}"
    r = requests.get(url, headers=get_auth_header(), timeout=30)
    if r.status_code == 200:
        data = r.json()
        if isinstance(data, dict) and data.get("content"):
            try:
                return base64.b64decode(data["content"]).decode("utf-8", errors="ignore")
            except Exception:
                pass
    # Fallback to raw URL
    raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/pubspec.yaml"
    r = requests.get(raw, timeout=30)
    if r.status_code == 200:
        return r.text
    return None


def find_pubspec_path(owner: str, repo: str, ref: str) -> Optional[str]:
    """Search the git tree at ref for a pubspec.yaml path (handles monorepos)."""
    url = f"{GITHUB_API}/repos/{owner}/{repo}/git/trees/{ref}?recursive=1"
    r = requests.get(url, headers=get_auth_header(), timeout=30)
    if r.status_code != 200:
        return None
    data = r.json() or {}
    tree = data.get("tree", [])
    candidates = [
        entry.get("path")
        for entry in tree
        if isinstance(entry, dict)
        and entry.get("type") == "blob"
        and str(entry.get("path", "")).endswith("pubspec.yaml")
    ]
    if not candidates:
        return None
    # Prefer the shortest path (closest to repo root)
    candidates.sort(key=lambda p: (p.count("/"), len(p)))
    return candidates[0]


def fetch_pubspec_at_path(owner: str, repo: str, ref: str, path: str) -> Optional[str]:
    url = f"{GITHUB_API}/repos/{owner}/{repo}/contents/{path}?ref={ref}"
    r = requests.get(url, headers=get_auth_header(), timeout=30)
    if r.status_code == 200:
        data = r.json()
        if isinstance(data, dict) and data.get("content"):
            try:
                return base64.b64decode(data["content"]).decode("utf-8", errors="ignore")
            except Exception:
                pass
    raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}"
    r = requests.get(raw, timeout=30)
    if r.status_code == 200:
        return r.text
    return None


def list_pubspec_paths(owner: str, repo: str, ref: str) -> list:
    """Return all pubspec.yaml paths in repo at ref (handles monorepos), excluding examples."""
    url = f"{GITHUB_API}/repos/{owner}/{repo}/git/trees/{ref}?recursive=1"
    r = requests.get(url, headers=get_auth_header(), timeout=30)
    if r.status_code != 200:
        return []
    data = r.json() or {}
    tree = data.get("tree", [])
    paths = []
    for entry in tree:
        if (isinstance(entry, dict)
            and entry.get("type") == "blob"
            and str(entry.get("path", "")).endswith("pubspec.yaml")):
            path = entry.get("path")
            # Skip example/examples directories and test directories
            if path and not any(part in path.lower() for part in ["example", "test"]):
                paths.append(path)
    
    # If no non-example pubspecs found, include the root pubspec.yaml if it exists
    if not paths:
        for entry in tree:
            if (isinstance(entry, dict)
                and entry.get("type") == "blob"
                and entry.get("path") == "pubspec.yaml"):
                paths.append("pubspec.yaml")
                break
    
    return sorted(paths)

def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "--dataset_path",
        required=True,
        help="Path to dataset JSONL (per-PR instances)",
    )
    p.add_argument(
        "--out_file",
        default="swebench/harness/constants/dart.py",
        help="Path to write the dart constants file",
    )
    p.add_argument(
        "--log_level",
        default="INFO",
        choices=["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"],
        help="Logging level",
    )
    args = p.parse_args()

    # Setup logging
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s - %(levelname)s - %(message)s",
    )
    logger = logging.getLogger(LOGGER_NAME)

    # Build repo -> [ (pr_number, base_commit, PubspecInfo) ] map from dataset
    repo_to_prs: dict[str, list[Tuple[str, str, PubspecInfo]]] = {}
    logger.info(f"Reading dataset from {args.dataset_path}")
    with open(args.dataset_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            repo = obj.get("repo")
            pr = obj.get("pull_number")
            base_commit = obj.get("base_commit")
            created_at_str = obj.get("created_at")
            if not repo or not pr or not base_commit:
                continue
            
            # Parse PR creation date from dataset (avoid additional API calls)
            pr_created_at = None
            if created_at_str:
                try:
                    pr_created_at = dt.datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
                except:
                    pass
            
            owner, name = repo.split("/", 1)
            
            # Check all pubspec files in the repo to handle monorepos/workspaces
            logger.info(f"[{repo}#{pr}] base={base_commit} → discovering pubspec paths…")
            all_pubspec_paths = list_pubspec_paths(owner, name, base_commit)
            if all_pubspec_paths:
                logger.info(f"[{repo}#{pr}] found {len(all_pubspec_paths)} pubspec.yaml path(s)")
            if not all_pubspec_paths:
                # Fallback: try a root pubspec.yaml at this ref
                logger.info(f"[{repo}#{pr}] no tree pubspecs; trying root pubspec at ref…")
                content_root = fetch_pubspec_at_ref(owner, name, base_commit)
                if not content_root:
                    logger.warning(f"No pubspec files found for {repo}@{base_commit} (PR {pr})")
                    continue
                # Parse single root pubspec as a minimal fallback
                pubspec_info = parse_pubspec(content_root)
                logger.info(
                    f"[{repo}#{pr}] root pubspec: flutter={pubspec_info.is_flutter} "
                    f"dart={pubspec_info.dart_constraint} flutter_env={pubspec_info.flutter_constraint}"
                )
                info = PubspecInfo(
                    is_flutter=pubspec_info.is_flutter,
                    dart_constraint=pubspec_info.dart_constraint,
                    flutter_constraint=pubspec_info.flutter_constraint,
                )
                repo_to_prs.setdefault(repo, []).append((str(pr), base_commit, info, pr_created_at))
                continue
            
            # Parse all pubspec files and determine if any are Flutter packages
            is_flutter_repo = False
            dart_constraints = []
            flutter_constraints = []
            
            for pubspec_path in all_pubspec_paths:
                logger.info(f"[{repo}#{pr}] fetch {pubspec_path}")
                content = fetch_pubspec_at_path(owner, name, base_commit, pubspec_path)
                if content:
                    pubspec_info = parse_pubspec(content)
                    if pubspec_info.is_flutter:
                        is_flutter_repo = True
                    if pubspec_info.dart_constraint:
                        dart_constraints.append(pubspec_info.dart_constraint)
                    if pubspec_info.flutter_constraint:
                        flutter_constraints.append(pubspec_info.flutter_constraint)
                else:
                    logger.info(f"[{repo}#{pr}] missing content for {pubspec_path}")
            
            # Create combined info - if any package is Flutter, treat repo as Flutter
            # Use the most restrictive constraints
            combined_dart_constraint = None
            combined_flutter_constraint = None
            
            if dart_constraints:
                # For simplicity, use the first constraint found
                # TODO: Could be improved to find the most restrictive constraint
                combined_dart_constraint = dart_constraints[0]
            
            if flutter_constraints:
                combined_flutter_constraint = flutter_constraints[0]
            
            logger.info(
                f"[{repo}#{pr}] summary: flutter_repo={is_flutter_repo} "
                f"dart_constraint={combined_dart_constraint} flutter_constraint={combined_flutter_constraint}"
            )
            info = PubspecInfo(
                is_flutter=is_flutter_repo,
                dart_constraint=combined_dart_constraint,
                flutter_constraint=combined_flutter_constraint
            )
            repo_to_prs.setdefault(repo, []).append((str(pr), base_commit, info, pr_created_at))

    header = (
        "# Dart/Flutter specs keyed by PR numbers.\n\n"
        "# NOTE: Autogenerated from dataset; do not edit by hand.\n\n"
    )
    body = generate_constants_per_pr(repo_to_prs)
    logger.info(f"Writing PR-keyed constants for {len(repo_to_prs)} repos → {args.out_file}")
    with open(args.out_file, "w") as f:
        f.write(header)
        f.write(body)
    logger.info(f"Wrote {args.out_file} with {len(repo_to_prs)} repos (per-PR)")
    return

    # github mode (single pubspec on default branch)
    results: list[Tuple[str, PubspecInfo]] = []
    for slug in repos:
        owner, repo = slug.split("/", 1)
        try:
            default_branch = get_default_branch(owner, repo) or "main"
            content = fetch_pubspec(owner, repo, default_branch)
            if not content:
                print(f"[WARN] No pubspec.yaml in {slug}@{default_branch}")
                continue
            info = parse_pubspec(content)
            results.append((slug, info))
            logger.debug(
                json.dumps(
                    {
                        "repo": slug,
                        "dart_constraint": info.dart_constraint,
                        "flutter_constraint": info.flutter_constraint,
                        "is_flutter": info.is_flutter,
                    }
                )
            )
        except Exception as e:
            logger.error(f"Error processing {slug}: {e}")

    header = (
        "# Minimal Dart/Flutter specs scaffolding.\n\n"
        "# NOTE: This file is autogenerated. Edits may be overwritten.\n"
        "# docker_specs can override ubuntu_version, dart_sdk_version, flutter_version, run_args.\n\n"
    )
    body = generate_constants(results)
    with open(args.out_file, "w") as f:
        f.write(header)
        f.write(body)
    logger.info(f"Wrote {args.out_file} with {len(results)} repos")


if __name__ == "__main__":
    main()


