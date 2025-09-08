import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import logging
import functools
from dataclasses import dataclass
from typing import Optional, Tuple

import requests


GITHUB_API = "https://api.github.com"
LOGGER_NAME = "gen_dart_constants"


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


def choose_dart_version(constraint: Optional[str]) -> str:
    """
    Pick a representative Dart SDK that satisfies the pubspec constraint.
    Strategy: choose the highest known stable within the allowed range.
    """
    known = [
        "2.12.0",
        "2.17.6",
        "2.18.7",
        "2.19.6",
        "3.0.0",
        "3.1.5",
        "3.2.6",
        "3.3.4",
        "3.4.4",
        "3.5.1",
    ]
    if not constraint:
        return known[-1]
    c = constraint.replace(" ", "")
    # Normalize caret constraints like ^2.12.0
    m = re.search(r"\^(\d+)\.(\d+)\.(\d+)", c)
    if m:
        major = int(m.group(1))
        if major < 3:
            # Highest 2.x
            return "2.19.6"
        else:
            return known[-1]
    # Upper-bound checks
    if re.search(r"<3(\.0\.0)?", c) and not re.search(r">=?3", c):
        # choose highest 2.x
        return "2.19.6"
    # Lower-bound only >=3.x
    if re.search(r">=?3", c) and not re.search(r"<3", c):
        return known[-1]
    # Specific lower bounds in 2.x
    if re.search(r">=?2\.19", c):
        return "2.19.6"
    if re.search(r">=?2\.18", c):
        return "2.18.7"
    if re.search(r">=?2\.17", c):
        return "2.17.6"
    # Fallbacks
    if re.search(r"<3", c):
        return "2.19.6"
    return known[-1]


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


@functools.lru_cache(maxsize=1)
def load_flutter_dart_map() -> dict:
    """Load official Flutter→Dart SDK mapping from Flutter release metadata."""
    url = "https://storage.googleapis.com/flutter_infra_release/releases/releases_linux.json"
    mapping = {}
    try:
        logging.getLogger(LOGGER_NAME).info("Fetching Flutter releases mapping …")
        r = requests.get(url, timeout=30)
        if r.status_code != 200:
            logging.getLogger(LOGGER_NAME).warning(
                f"Flutter releases mapping HTTP {r.status_code}"
            )
            return mapping
        data = r.json()
        releases = data.get("releases", [])
        logging.getLogger(LOGGER_NAME).info(
            f"Flutter releases entries: {len(releases)}"
        )
        for rel in releases:
            # Only include stable channel entries
            channel = rel.get("channel")
            if channel != "stable":
                continue
            ver = rel.get("version")
            dart_ver = rel.get("dart_sdk_version")
            if not ver or not dart_ver:
                continue
            # Normalize dart version to x.y.z (strip build/prerelease info)
            m = re.search(r"\b(\d+\.\d+\.\d+)\b", str(dart_ver))
            dart_clean = m.group(1) if m else str(dart_ver)
            mapping[ver] = dart_clean
        logging.getLogger(LOGGER_NAME).info(
            f"Flutter→Dart versions mapped: {len(mapping)}"
        )
    except Exception:
        logging.getLogger(LOGGER_NAME).exception("Failed to load Flutter releases mapping")
        pass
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


def pick_flutter_and_dart(flutter_constraint: Optional[str], dart_constraint: Optional[str]) -> Tuple[str, str]:
    """Pick minimum stable Flutter that satisfies BOTH:
    - the Flutter SDK constraint lower bound, and
    - the Dart SDK lower bound (mapped to the earliest Flutter whose Dart ≥ required Dart).
    Then map to normalized Dart via Flutter→Dart mapping.
    """
    flutter_to_dart = load_flutter_dart_map()  # stable-only, dart normalized
    if not flutter_to_dart:
        fv = choose_flutter_version(flutter_constraint)
        return fv, choose_dart_version(dart_constraint)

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

    dart = flutter_to_dart.get(chosen) or choose_dart_version(dart_constraint)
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


def generate_constants_per_version(repo_to_versions: dict[str, list[Tuple[str, PubspecInfo]]]) -> str:
    lines = []
    lines.append("# Generated by swebench.collect.gen_dart_constants.py (pub.dev mode)\n\n")
    lines.append("MAP_REPO_VERSION_TO_SPECS_DART = {\n")
    for repo, versions in repo_to_versions.items():
        logging.getLogger(LOGGER_NAME).info(
            f"Writing specs for {repo}: {len(versions)} versions"
        )
        lines.append(f"    \"{repo}\": {{\n")
        for ver, info in versions:
            try:
                if info.is_flutter:
                    flutter_ver, dart_ver = pick_flutter_and_dart(info.flutter_constraint, info.dart_constraint)
                if info.is_flutter:
                    flutter_ver, dart_ver = pick_flutter_and_dart(info.flutter_constraint, info.dart_constraint)
                else:
                    flutter_ver = None
                    dart_ver = choose_dart_version(info.dart_constraint)
            except Exception:
                logging.getLogger(LOGGER_NAME).exception(
                    f"Version mapping failed for {repo}@{ver}; falling back"
                )
                flutter_ver = None
                dart_ver = choose_dart_version(info.dart_constraint)
            install = "flutter pub get" if info.is_flutter else "dart pub get"
            test_cmd = "flutter test -r json" if info.is_flutter else "dart test -r json"
            lines.append(f"        \"{ver}\": {{\n")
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


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--repos_file", default="dart_repos_clean.txt")
    p.add_argument(
        "--out_file",
        default="swebench/harness/constants/dart.py",
        help="Path to write the dart constants file",
    )
    p.add_argument(
        "--pubdev_rankings",
        default="pubdev_rankings.jsonl",
        help="JSONL mapping with name/pubdev/github for repo-to-package mapping",
    )
    p.add_argument(
        "--cutoff_date",
        default=None,
        help="YYYYMMDD cutoff for package versions (inclusive)",
    )
    p.add_argument(
        "--mode",
        choices=["pubdev", "github"],
        default="pubdev",
        help="pubdev: per-version via pub.dev API; github: default-branch pubspec only",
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

    cutoff = None
    if args.cutoff_date:
        cutoff = dt.datetime.strptime(args.cutoff_date, "%Y%m%d").date()
        logger.info(f"Using cutoff_date >= {cutoff}")

    repos = []
    with open(args.repos_file, "r") as f:
        for line in f:
            slug = line.strip()
            if not slug or "/" not in slug:
                continue
            repos.append(slug)

    repo_to_pkg = load_repo_to_package_map(args.pubdev_rankings)
    logger.info(f"Loaded repo→package mappings: {len(repo_to_pkg)}")

    if args.mode == "pubdev":
        repo_to_versions: dict[str, list[Tuple[str, PubspecInfo]]] = {}
        logger.info(f"Processing {len(repos)} repos in pubdev mode")
        for slug in repos:
            pkg = repo_to_pkg.get(slug)
            if not pkg:
                logger.warning(f"No pub.dev package mapping found for {slug}; skipping")
                continue
            logger.info(f"{slug}: fetching versions for package '{pkg}'")
            vers = pubdev_list_versions(pkg)
            logger.info(f"{slug}: found {len(vers)} versions (pre-filter)")
            versions_list: list[Tuple[str, PubspecInfo]] = []
            for v in vers:
                if not cutoff_check(v.get("published"), cutoff):
                    continue
                pubspec = v.get("pubspec")
                if not pubspec:
                    # Fallback to per-version endpoint
                    ver = v.get("version")
                    if not ver:
                        continue
                    url = f"https://pub.dev/api/packages/{pkg}/versions/{ver}"
                    r = requests.get(url, timeout=30)
                    if r.status_code != 200:
                        continue
                    pubspec = r.json().get("pubspec")
                if not pubspec:
                    continue
                info = parse_pubspec_json(pubspec)
                ver_str = v.get("version") or "unknown"
                versions_list.append((ver_str, info))
                logger.debug(
                    json.dumps(
                        {
                            "repo": slug,
                            "package": pkg,
                            "version": ver_str,
                            "published": v.get("published"),
                            "dart_constraint": info.dart_constraint,
                            "flutter_constraint": info.flutter_constraint,
                            "is_flutter": info.is_flutter,
                        }
                    )
                )
            if versions_list:
                logger.info(f"{slug}: {len(versions_list)} versions after cutoff")
                repo_to_versions[slug] = versions_list

        header = (
            "# Minimal Dart/Flutter specs scaffolding.\n\n"
            "# NOTE: This file is autogenerated. Edits may be overwritten.\n"
            "# docker_specs can override ubuntu_version, dart_sdk_version, flutter_version, run_args.\n\n"
        )
        body = generate_constants_per_version(repo_to_versions)
        logger.info(f"Writing constants for {len(repo_to_versions)} repos → {args.out_file}")
        with open(args.out_file, "w") as f:
            f.write(header)
            f.write(body)
        logger.info(f"Wrote {args.out_file} with {len(repo_to_versions)} repos (per-version)")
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


