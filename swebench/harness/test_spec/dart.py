from swebench.harness.constants import (
    END_TEST_OUTPUT,
    START_TEST_OUTPUT,
)
from swebench.harness.test_spec.utils import (
    make_repo_script_list_common,
    make_env_script_list_common,
    get_modified_files,
)


def make_repo_script_list_dart(specs, repo, repo_directory, base_commit, env_name) -> list:
    cmds = [
        # Ensure system Dart (installed in /usr/lib/dart/bin) is preferred over Flutter-bundled Dart
        "export PATH=/usr/lib/dart/bin:$PATH",
        "dart --version || true",
    ] + make_repo_script_list_common(specs, repo, repo_directory, base_commit, env_name)

    # Force using the system Dart explicitly if commands use 'dart pub get'
    cmds = [c.replace("dart pub get", "/usr/lib/dart/bin/dart pub get") for c in cmds]
    # Make pub get non-fatal during image build to avoid SDK constraint failures aborting the build
    def _append_nonfatal(cmd: str) -> str:
        s = cmd.strip()
        if s.startswith("/usr/lib/dart/bin/dart pub get") and "|| true" not in cmd:
            return cmd + " || true"
        if s.startswith("flutter pub get") and "|| true" not in cmd:
            return cmd + " || true"
        return cmd
    cmds = [_append_nonfatal(c) for c in cmds]
    # If the first install step needs pubspec.yaml, cd into the first pubspec dir BEFORE running it
    if "install" in specs:
        first = specs["install"][0] if specs["install"] else None
        if first in ["dart pub get", "/usr/lib/dart/bin/dart pub get", "flutter pub get"]:
            # Find the index of the first install command in the assembled cmds list
            def _is_install(c: str) -> bool:
                s = c.strip()
                return s.startswith("/usr/lib/dart/bin/dart pub get") or s.startswith("dart pub get") or s.startswith("flutter pub get")

            try:
                idx = next(i for i, c in enumerate(cmds) if _is_install(c))
            except StopIteration:
                idx = None
            if idx is not None:
                insert_lines = [
                    "P=\"\"",
                    "if [ ! -f pubspec.yaml ]; then P=$(git ls-files | grep -E '(^|.*/)pubspec.yaml$' | while read -r f; do if ! grep -qE '(^|\\s)sdk:\\s*flutter' \"$f\" && ! grep -qE '^\\s*flutter\\s*:' \"$f\"; then echo \"$f\"; break; fi; done || true); fi",
                    "if [ -n \"${P:-}\" ]; then cd \"$(dirname \"$P\")\"; fi",
                ]
                cmds[idx:idx] = insert_lines
    return cmds


def make_env_script_list_dart(instance, specs, env_name) -> list:
    return make_env_script_list_common(instance, specs, env_name)


def make_eval_script_list_dart(
    instance, specs, env_name, repo_directory, base_commit, test_patch
) -> list:
    HEREDOC_DELIMITER = "EOF_114329324912"
    test_files = get_modified_files(test_patch)
    if test_files:
        reset_tests_command = f"git checkout {base_commit} {' '.join(test_files)}"
    else:
        reset_tests_command = 'echo "No test files to reset"'

    build_commands = []
    if "build" in specs:
        build_commands.extend(specs["build"])

    apply_test_patch_command = f"git apply --verbose --reject - <<'{HEREDOC_DELIMITER}'\n{test_patch}\n{HEREDOC_DELIMITER}"

    # Derive any extra global args for `dart` before `test` from specs["test_cmd"], e.g.
    # "dart --enable-experiment=macros test -r json" → ["--enable-experiment=macros"]
    extra_dart_global_args: list[str] = []
    if "test_cmd" in specs:
        for cmd in specs["test_cmd"]:
            parts = cmd.strip().split()
            if len(parts) >= 2 and parts[0] == "dart":
                if "test" in parts:
                    test_idx = parts.index("test")
                    extra_dart_global_args = parts[1:test_idx]
                    break

    run_pkg_tests = [
        "# Discover package roots and run tests per-package",
        "PKGS=$(git ls-files | grep -E '(^|.*/)pubspec.yaml$' | xargs -n1 dirname | sort -u)",
        "for P in $PKGS; do",
        "  if [ -d \"$P/test\" ]; then",
        "    cd $P",
        "    if grep -qE '(^|\\s)sdk:\\s*flutter' pubspec.yaml || grep -qE '^\\s*flutter\\s*:' pubspec.yaml; then",
        "      flutter pub get || true",
        "      flutter test -r json || true",
        "    else",
        "      /usr/lib/dart/bin/dart pub get || true",
        f"      /usr/lib/dart/bin/dart{' ' + ' '.join(extra_dart_global_args) if extra_dart_global_args else ''} test -r json || true",
        "    fi",
        f"    cd {repo_directory}",
        "  fi",
        "done",
    ]

    eval_commands = [
        f"cd {repo_directory}",
        f"git config --global --add safe.directory {repo_directory}",
        f"cd {repo_directory}",
        reset_tests_command,
        apply_test_patch_command,
        *build_commands,
        f": '{START_TEST_OUTPUT}'",
        *run_pkg_tests,
        f": '{END_TEST_OUTPUT}'",
        reset_tests_command,
    ]
    return eval_commands


