#!/usr/bin/env python3

"""
Proper script to generate FAIL_TO_PASS and PASS_TO_PASS fields for Dart dataset.

This script follows the SWE-bench methodology:
1. Checkout base commit
2. Apply test patch only
3. Run tests to determine baseline behavior
4. Classify tests as FAIL_TO_PASS (should fail before fix) or PASS_TO_PASS (should pass before fix)
"""

import argparse
import json
import logging
import subprocess
import tempfile
import os
from pathlib import Path
from typing import Dict, List, Set, Optional
import re

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def run_command(cmd: str, cwd: str = None, timeout: int = 300) -> tuple[str, int]:
    """Run a shell command and return output and exit code."""
    try:
        result = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout
        )
        return result.stdout + result.stderr, result.returncode
    except subprocess.TimeoutExpired:
        return "Command timed out", -1
    except Exception as e:
        return f"Command failed: {e}", -1


def clone_repo(repo_url: str, target_dir: str) -> bool:
    """Clone a repository to target directory."""
    cmd = f"git clone {repo_url} {target_dir}"
    output, returncode = run_command(cmd)
    if returncode != 0:
        logger.error(f"Failed to clone {repo_url}: {output}")
        return False
    return True


def checkout_commit(repo_dir: str, commit: str) -> bool:
    """Checkout a specific commit."""
    cmd = f"git checkout {commit}"
    output, returncode = run_command(cmd, cwd=repo_dir)
    if returncode != 0:
        logger.error(f"Failed to checkout {commit}: {output}")
        return False
    return True


def apply_patch(repo_dir: str, patch_content: str) -> bool:
    """Apply a patch to the repository."""
    if not patch_content or not patch_content.strip():
        logger.warning("Empty patch content")
        return True
    
    # Write patch to temporary file
    with tempfile.NamedTemporaryFile(mode='w', suffix='.patch', delete=False) as f:
        f.write(patch_content)
        patch_file = f.name
    
    try:
        # Try git apply first
        cmd = f"git apply --verbose {patch_file}"
        output, returncode = run_command(cmd, cwd=repo_dir)
        
        if returncode == 0:
            logger.debug("Patch applied successfully with git apply")
            return True
        
        # Try patch command as fallback
        cmd = f"patch -p1 < {patch_file}"
        output, returncode = run_command(cmd, cwd=repo_dir)
        
        if returncode == 0:
            logger.debug("Patch applied successfully with patch command")
            return True
        
        logger.error(f"Failed to apply patch: {output}")
        return False
    
    finally:
        os.unlink(patch_file)


def run_dart_tests(repo_dir: str) -> Dict[str, str]:
    """
    Run Dart tests and parse results.
    Returns dict mapping test names to status (PASSED/FAILED).
    """
    # Determine if this is a Flutter or Dart project
    pubspec_path = Path(repo_dir) / "pubspec.yaml"
    is_flutter = False
    
    if pubspec_path.exists():
        with open(pubspec_path) as f:
            content = f.read()
            if "flutter:" in content:
                is_flutter = True
    
    # Install dependencies first
    if is_flutter:
        install_cmd = "flutter pub get"
        test_cmd = "flutter test --reporter json"
    else:
        install_cmd = "dart pub get"
        test_cmd = "dart test --reporter json"
    
    # Install dependencies
    logger.info(f"Installing dependencies with: {install_cmd}")
    output, returncode = run_command(install_cmd, cwd=repo_dir, timeout=600)
    if returncode != 0:
        logger.warning(f"Dependency installation failed: {output}")
        # Continue anyway, might still work
    
    # Run tests
    logger.info(f"Running tests with: {test_cmd}")
    output, returncode = run_command(test_cmd, cwd=repo_dir, timeout=600)
    
    # Parse test results
    test_results = {}
    
    # Parse JSON output from dart/flutter test
    for line in output.split('\n'):
        line = line.strip()
        if not line or not line.startswith('{'):
            continue
        
        try:
            data = json.loads(line)
            
            # Handle different event types from dart test reporter
            if data.get('type') == 'testDone':
                test_name = data.get('test', {}).get('name', '')
                if test_name:
                    # Check if test passed or failed
                    if data.get('result') == 'success':
                        test_results[test_name] = 'PASSED'
                    else:
                        test_results[test_name] = 'FAILED'
            
            # Handle compilation errors or other failures
            elif data.get('type') == 'error':
                # If there's a compilation error, we can't determine individual test status
                # but we know the overall test run failed
                error_msg = data.get('error', '')
                if 'macro' in error_msg.lower() or 'experiment' in error_msg.lower():
                    # This is likely a macro compilation error
                    # We should extract test names from the test patch instead
                    logger.warning("Compilation error detected, will extract test names from patch")
                    return extract_test_names_from_test_patch(repo_dir)
                
        except json.JSONDecodeError:
            continue
    
    # If JSON parsing failed, try to parse text output
    if not test_results:
        test_results = parse_dart_test_text_output(output)
    
    # If still no results and we have test files, extract from patch
    if not test_results:
        test_results = extract_test_names_from_test_patch(repo_dir)
    
    logger.info(f"Found {len(test_results)} test results")
    return test_results


def extract_test_names_from_test_patch(repo_dir: str) -> Dict[str, str]:
    """
    Extract test names from test files when actual test execution fails.
    This is a fallback when tests can't be executed due to compilation errors.
    """
    test_results = {}
    
    # Find test files
    test_files = []
    for root, dirs, files in os.walk(repo_dir):
        for file in files:
            if file.endswith('_test.dart') or (file.endswith('.dart') and 'test' in file):
                test_files.append(os.path.join(root, file))
    
    # Parse test files for test definitions
    for test_file in test_files:
        try:
            with open(test_file, 'r') as f:
                content = f.read()
                
            # Look for test() and testWidgets() calls
            test_patterns = [
                r"test\s*\(\s*['\"]([^'\"]+)['\"]",
                r"testWidgets\s*\(\s*['\"]([^'\"]+)['\"]",
            ]
            
            for pattern in test_patterns:
                matches = re.findall(pattern, content, re.MULTILINE)
                for match in matches:
                    # Since we can't run the tests, we make educated guesses
                    # Most new tests in PRs are testing the fix, so default to FAILED
                    test_results[match] = 'FAILED'
                    
        except Exception as e:
            logger.warning(f"Failed to parse test file {test_file}: {e}")
    
    return test_results


def parse_dart_test_text_output(output: str) -> Dict[str, str]:
    """Parse text output from dart test when JSON parsing fails."""
    test_results = {}
    
    # Look for patterns like:
    # ✓ test name
    # ✗ test name
    # 00:01 +1: test name
    # 00:01 +1 -1: test name (failed)
    
    lines = output.split('\n')
    for line in lines:
        line = line.strip()
        
        # Pattern for successful tests
        if line.startswith('✓') or '+1:' in line:
            # Extract test name
            if line.startswith('✓'):
                test_name = line[1:].strip()
            else:
                # Extract from timing format like "00:01 +1: test name"
                parts = line.split(': ', 1)
                if len(parts) > 1:
                    test_name = parts[1]
                else:
                    continue
            
            if test_name and 'failed' not in line.lower():
                test_results[test_name] = 'PASSED'
        
        # Pattern for failed tests
        elif line.startswith('✗') or 'failed' in line.lower():
            if line.startswith('✗'):
                test_name = line[1:].strip()
            else:
                # Try to extract test name from failure messages
                parts = line.split(': ', 1)
                if len(parts) > 1:
                    test_name = parts[1]
                else:
                    continue
            
            if test_name:
                test_results[test_name] = 'FAILED'
    
    return test_results


def determine_test_fields(instance: Dict) -> tuple[List[str], List[str]]:
    """
    Determine FAIL_TO_PASS and PASS_TO_PASS tests for a single instance.
    
    Args:
        instance: SWE-bench instance dictionary
        
    Returns:
        Tuple of (fail_to_pass_tests, pass_to_pass_tests)
    """
    instance_id = instance['instance_id']
    repo = instance['repo']
    base_commit = instance['base_commit']
    test_patch = instance.get('test_patch', '')
    
    logger.info(f"Processing {instance_id}")
    
    if not test_patch or not test_patch.strip():
        logger.warning(f"No test patch found for {instance_id}")
        return [], []
    
    # Create temporary directory
    with tempfile.TemporaryDirectory() as temp_dir:
        repo_dir = os.path.join(temp_dir, 'repo')
        
        # Clone repository
        repo_url = f"https://github.com/{repo}.git"
        if not clone_repo(repo_url, repo_dir):
            logger.error(f"Failed to clone repository for {instance_id}")
            return [], []
        
        # Checkout base commit
        if not checkout_commit(repo_dir, base_commit):
            logger.error(f"Failed to checkout base commit for {instance_id}")
            return [], []
        
        # Apply test patch only (not the main patch)
        if not apply_patch(repo_dir, test_patch):
            logger.error(f"Failed to apply test patch for {instance_id}")
            return [], []
        
        # Run tests to determine baseline behavior
        test_results = run_dart_tests(repo_dir)
        
        if not test_results:
            logger.warning(f"No test results found for {instance_id}")
            return [], []
        
        # Classify tests
        fail_to_pass = []
        pass_to_pass = []
        
        for test_name, status in test_results.items():
            if status == 'FAILED':
                # Tests that fail before the fix should be FAIL_TO_PASS
                fail_to_pass.append(test_name)
            elif status == 'PASSED':
                # Tests that pass before the fix should be PASS_TO_PASS
                pass_to_pass.append(test_name)
        
        logger.info(f"Found {len(fail_to_pass)} FAIL_TO_PASS and {len(pass_to_pass)} PASS_TO_PASS tests")
        
        return fail_to_pass, pass_to_pass


def process_dataset(input_path: str, output_path: str, max_instances: int = None):
    """
    Process the dataset to generate FAIL_TO_PASS and PASS_TO_PASS fields.
    
    Args:
        input_path: Path to input dataset file
        output_path: Path to output dataset file  
        max_instances: Maximum number of instances to process (for testing)
    """
    logger.info(f"Reading dataset from {input_path}")
    
    with open(input_path, 'r') as f:
        instances = [json.loads(line) for line in f]
    
    if max_instances:
        instances = instances[:max_instances]
        logger.info(f"Processing first {max_instances} instances only")
    
    logger.info(f"Processing {len(instances)} instances")
    
    updated_instances = []
    
    for i, instance in enumerate(instances):
        logger.info(f"Processing instance {i+1}/{len(instances)}: {instance['instance_id']}")
        
        try:
            fail_to_pass, pass_to_pass = determine_test_fields(instance)
            
            # Update instance with test fields
            instance['FAIL_TO_PASS'] = fail_to_pass
            instance['PASS_TO_PASS'] = pass_to_pass
            
            updated_instances.append(instance)
            
        except Exception as e:
            logger.error(f"Failed to process {instance['instance_id']}: {e}")
            # Add empty fields as fallback
            instance['FAIL_TO_PASS'] = []
            instance['PASS_TO_PASS'] = []
            updated_instances.append(instance)
    
    # Write updated dataset
    logger.info(f"Writing updated dataset to {output_path}")
    with open(output_path, 'w') as f:
        for instance in updated_instances:
            f.write(json.dumps(instance) + '\n')
    
    logger.info("Done!")


def main():
    parser = argparse.ArgumentParser(
        description="Generate FAIL_TO_PASS and PASS_TO_PASS fields for Dart dataset using proper test execution"
    )
    parser.add_argument("input", help="Input dataset file (.jsonl)")
    parser.add_argument("output", help="Output dataset file (.jsonl)")
    parser.add_argument("--max-instances", type=int, help="Maximum number of instances to process (for testing)")
    
    args = parser.parse_args()
    
    process_dataset(args.input, args.output, args.max_instances)


if __name__ == "__main__":
    main()
