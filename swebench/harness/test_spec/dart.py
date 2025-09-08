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
    cmds = make_repo_script_list_common(specs, repo, repo_directory, base_commit, env_name)
    # If the first install step needs pubspec.yaml, cd into the first pubspec dir
    if "install" in specs:
        first = specs["install"][0] if specs["install"] else None
        if first in ["dart pub get", "flutter pub get"]:
            cmds.append(
                "if [ ! -f pubspec.yaml ]; then P=$(git ls-files | grep -m1 '^.*pubspec.yaml$' || true); fi"
            )
            cmds.append(
                "if [ ! -z \"$P\" ]; then cd $(dirname \"$P\"); fi"
            )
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
        "      dart pub get || true",
        "      dart test -r json || true",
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


