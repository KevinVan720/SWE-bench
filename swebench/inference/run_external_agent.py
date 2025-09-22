import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path


def load_instance(dataset_path: str, instance_id: str) -> dict:
    with open(dataset_path) as f:
        for line in f:
            inst = json.loads(line)
            if inst.get("instance_id") == instance_id:
                return inst
    raise ValueError(f"Instance {instance_id} not found in {dataset_path}")


def prepare_workspace(inst: dict, workdir: Path) -> Path:
    repo = inst["repo"]
    base_commit = inst["base_commit"]
    test_patch = inst["test_patch"]
    repo_dir = workdir / "repo"
    subprocess.check_call(["git", "clone", f"https://github.com/{repo}.git", str(repo_dir)])
    subprocess.check_call(["git", "checkout", base_commit], cwd=repo_dir)
    p = subprocess.Popen(["git", "apply", "--verbose", "--reject", "-"], cwd=repo_dir, stdin=subprocess.PIPE)
    p.communicate(input=test_patch.encode("utf-8"))
    if p.returncode != 0:
        raise RuntimeError("Failed to apply test_patch")
    # Commit test changes so subsequent diffs only capture agent edits
    subprocess.check_call(["git", "add", "-A"], cwd=repo_dir)
    subprocess.check_call(["git", "commit", "-m", "swebench: apply test patch"], cwd=repo_dir)
    return repo_dir


def write_prompt(
    inst: dict,
    repo_dir: Path,
    prompt_path: Path,
    mcp_mode: str,
    allowed_tools_list: list[str] | None,
):
    lines = []
    lines.append(f"Repository: {inst['repo']}")
    lines.append(f"Base commit: {inst['base_commit']}")
    lines.append("")
    lines.append("Issue:")
    lines.append(inst.get("problem_statement", "").strip())
    lines.append("")
    lines.append("Tests to fix (FAIL_TO_PASS):")
    for t in inst.get("FAIL_TO_PASS", []):
        lines.append(f"  - {t}")
    lines.append("")
    lines.append("Tests that must still pass (PASS_TO_PASS):")
    for t in inst.get("PASS_TO_PASS", []):
        lines.append(f"  - {t}")
    lines.append("")
    # MCP-mode specific guidance (mirrors claude_cli_interface.py tone)
    if mcp_mode == "full":
        mcp_block = [
            "IMPORTANT MCP DART INSTRUCTIONS:",
            "- Prefer dart MCP tools when exploring or editing:",
            "  * pub_dev_search, convert_dart_uri, get_dart_file_outline, get_signature, analyze_files, pub",
            "- Add imports first so analyzer can load symbols, then inspect APIs via get_dart_file_outline/get_signature.",
            "- Use analyze_files to catch issues early; fix errors before proceeding.",
            "- Do NOT modify tests. Only change library/source files.",
        ]
    elif mcp_mode == "limited":
        mcp_block = [
            "IMPORTANT MCP DART INSTRUCTIONS (LIMITED):",
            "- Available tools: pub_dev_search, analyze_files, pub",
            "- Use analyze_files to keep changes type-safe; prefer small, verifiable edits.",
            "- Do NOT modify tests. Only change library/source files.",
        ]
    else:
        mcp_block = [
            "STANDARD MODE (NO MCP TOOLS):",
            "- Rely on your Dart/Flutter knowledge; write minimal, correct fixes.",
            "- Keep changes focused; do NOT modify tests.",
        ]
    lines.extend(["", *mcp_block, ""]) 

    # Show allowed tools explicitly when present
    if allowed_tools_list:
        lines.append("Allowed MCP tools:")
        for t in allowed_tools_list:
            lines.append(f"  - {t}")
        lines.append("")

    lines.append(
        "Instructions: Modify files in this repo to resolve the issue. Do NOT change tests. When done, stage your changes with 'git add -A'."
    )
    prompt_path.write_text("\n".join(lines))


def run_agent(repo_dir: Path, prompt_path: Path, agent_cmd: str | None):
    if agent_cmd:
        # Replace placeholders
        cmd = agent_cmd.format(repo=str(repo_dir), prompt=str(prompt_path))
        subprocess.check_call(["bash", "-lc", cmd], cwd=repo_dir)
    else:
        # Placeholder no-op: user can edit manually or use their own tool
        pass


def capture_patch(repo_dir: Path) -> str:
    # Ensure there is something staged or committed; diff staged for reproducibility
    try:
        subprocess.check_call(["git", "add", "-A"], cwd=repo_dir)
    except subprocess.CalledProcessError:
        pass
    diff = subprocess.check_output(["git", "diff", "--staged"], cwd=repo_dir)
    return diff.decode("utf-8")


def verify_cli_installed(cli_command: str) -> bool:
    try:
        result = subprocess.run([cli_command, "--version"], capture_output=True, text=True, timeout=10)
        return result.returncode == 0
    except Exception:
        return False


def run_claude_cli(
    repo_dir: Path,
    prompt_path: Path,
    cli_command: str,
    mcp_mode: str,
    allowed_tools: str | None,
    debug: bool,
    timeout: int,
    save_dir: Path | None,
):
    prompt_text = Path(prompt_path).read_text()
    args = [cli_command, "-p", "--output-format", "json"]
    if debug:
        args += ["--debug", "--verbose"]

    # Pass allowed tools when requested
    if allowed_tools:
        args += ["--allowedTools", allowed_tools]

    # Run Claude Code CLI in the repo dir with the prompt piped via stdin
    result = subprocess.run(
        args,
        input=prompt_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=repo_dir,
    )
    # Emit minimal logs to help debugging, but don't fail hard on non-zero
    stdout_len = len(result.stdout or "")
    stderr_len = len(result.stderr or "")
    print(f"Claude CLI exited {result.returncode}, stdout={stdout_len} chars, stderr={stderr_len} chars")
    if debug:
        # Write debug logs to save_dir if provided, otherwise into repo
        target_dir = save_dir if save_dir is not None else repo_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "claude_debug_stdout.json").write_text(result.stdout or "")
        (target_dir / "claude_debug_stderr.txt").write_text(result.stderr or "")

    # Try parse JSON stats similar to claude_cli_interface.py
    stats: dict = {}
    try:
        if result.stdout:
            try:
                j = json.loads(result.stdout)
                if isinstance(j, dict):
                    stats = {
                        "total_cost_usd": j.get("total_cost_usd", 0),
                        "duration_ms": j.get("duration_ms", 0),
                        "duration_api_ms": j.get("duration_api_ms", 0),
                        "num_turns": j.get("num_turns", 0),
                        "session_id": j.get("session_id", ""),
                        "usage": j.get("usage", {}),
                        "service_tier": j.get("service_tier", ""),
                    }
            except json.JSONDecodeError:
                # Fallback: try to locate a JSON object within the stdout by scanning for a block starting with '{'
                lines = (result.stdout or "").splitlines()
                for i in range(len(lines)):
                    chunk = "\n".join(lines[i:])
                    try:
                        j = json.loads(chunk)
                        if isinstance(j, dict):
                            stats = {
                                "total_cost_usd": j.get("total_cost_usd", 0),
                                "duration_ms": j.get("duration_ms", 0),
                                "duration_api_ms": j.get("duration_api_ms", 0),
                                "num_turns": j.get("num_turns", 0),
                                "session_id": j.get("session_id", ""),
                                "usage": j.get("usage", {}),
                                "service_tier": j.get("service_tier", ""),
                            }
                            break
                    except Exception:
                        continue
    except Exception:
        stats = {}

    # Analyze MCP tool usage from stdout (when available)
    def _analyze_mcp_usage(text: str) -> dict:
        import re, json, collections
        pat = re.compile(r'MCP\s+server\s+"([^"]+)":\s+Calling\s+MCP\s+tool:\s+([\w_]+)', re.IGNORECASE)
        counts = collections.Counter()
        by_server = collections.defaultdict(collections.Counter)
        for server, tool in pat.findall(text or ""):
            counts[tool] += 1
            by_server[server][tool] += 1
        total_calls = sum(counts.values())
        mcp_stats = {
            "total_mcp_calls": total_calls,
            "unique_tools": len(counts),
            "by_tool": dict(counts),
            "by_server": {srv: dict(ctr) for srv, ctr in by_server.items()},
        }
        return mcp_stats

    mcp_stats = _analyze_mcp_usage(result.stdout)
    if save_dir is not None:
        try:
            (save_dir / "mcp_stats.json").write_text(json.dumps(mcp_stats, indent=2))
        except Exception:
            pass

    return {"returncode": result.returncode, "stats": stats, "mcp_stats": mcp_stats}


def build_allowed_tools(mcp_mode: str, allowed_tools_arg: str | None) -> tuple[list[str], str | None]:
    """Return (list, comma-separated string) of allowed tools for CLI and prompt."""
    if allowed_tools_arg:
        lst = [s.strip() for s in allowed_tools_arg.split(",") if s.strip()]
        return lst, ",".join(lst) if lst else None
    if mcp_mode == "full":
        lst = [
            "mcp__dart__pub_dev_search",
            "mcp__dart__convert_dart_uri",
            "mcp__dart__get_dart_file_outline",
            "mcp__dart__get_signature",
            "mcp__dart__analyze_files",
            "mcp__dart__pub",
        ]
        return lst, ",".join(lst)
    if mcp_mode == "limited":
        lst = [
            "mcp__dart__pub_dev_search",
            "mcp__dart__analyze_files",
            "mcp__dart__pub",
        ]
        return lst, ",".join(lst)
    return [], None


def main():
    parser = argparse.ArgumentParser(description="Run Claude Code CLI on an instance and capture a patch.")
    parser.add_argument("dataset", help="Path to JSONL dataset (e.g., out/dart_dataset_final.jsonl)")
    parser.add_argument("instance_id", help="Instance ID to work on")
    # Claude Code CLI options
    parser.add_argument("--cli", default="claude", help="Claude Code CLI command (default: claude)")
    parser.add_argument("--mcp-mode", choices=["none", "limited", "full"], default="none", help="MCP tools mode")
    parser.add_argument("--allowed-tools", default=None, help="Comma-separated allowed tools for Claude CLI")
    parser.add_argument("--debug", action="store_true", help="Enable verbose CLI logs and save outputs")
    parser.add_argument("--timeout", type=int, default=1800, help="CLI timeout seconds")
    parser.add_argument("--save_dir", default=None, help="Persist workspace/logs to this directory (otherwise temp)")
    parser.add_argument("--output", default="predictions_external.jsonl", help="Predictions output path")
    args = parser.parse_args()

    inst = load_instance(args.dataset, args.instance_id)
    # Compute allowed tools once for CLI and prompt
    allowed_list, allowed_csv = build_allowed_tools(args.mcp_mode, args.allowed_tools)

    if args.save_dir:
        workdir = Path(args.save_dir)
        workdir.mkdir(parents=True, exist_ok=True)
        repo_dir = prepare_workspace(inst, workdir)
        prompt_path = workdir / "PROMPT.txt"
        write_prompt(inst, repo_dir, prompt_path, args.mcp_mode, allowed_list)

        if not verify_cli_installed(args.cli):
            raise RuntimeError(f"CLI '{args.cli}' not found. Install or adjust --cli path.")
        agent_info = run_claude_cli(
            repo_dir=repo_dir,
            prompt_path=prompt_path,
            cli_command=args.cli,
            mcp_mode=args.mcp_mode,
            allowed_tools=allowed_csv,
            debug=args.debug,
            timeout=args.timeout,
            save_dir=workdir,
        )
        patch = capture_patch(repo_dir)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            repo_dir = prepare_workspace(inst, workdir)
            prompt_path = workdir / "PROMPT.txt"
            write_prompt(inst, repo_dir, prompt_path, args.mcp_mode, allowed_list)

            if not verify_cli_installed(args.cli):
                raise RuntimeError(f"CLI '{args.cli}' not found. Install or adjust --cli path.")
            agent_info = run_claude_cli(
                repo_dir=repo_dir,
                prompt_path=prompt_path,
                cli_command=args.cli,
                mcp_mode=args.mcp_mode,
                allowed_tools=allowed_csv,
                debug=args.debug,
                timeout=args.timeout,
                save_dir=None,
            )
            patch = capture_patch(repo_dir)

    pred = {
        "instance_id": inst["instance_id"],
        "model_name_or_path": f"{args.cli}__mcp-{args.mcp_mode}",
        "model_patch": patch,
        "agent_stats": agent_info.get("stats", {}),
        "mcp_stats": agent_info.get("mcp_stats", {}),
    }
    with open(args.output, "a") as f:
        f.write(json.dumps(pred) + "\n")
    print(f"Wrote prediction to {args.output}")


if __name__ == "__main__":
    main()


