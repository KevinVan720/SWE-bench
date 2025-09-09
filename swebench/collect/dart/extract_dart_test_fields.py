#!/usr/bin/env python3

"""
Extract FAIL_TO_PASS and PASS_TO_PASS fields from Dart test execution logs.

This script parses the JSON test output from Flutter/Dart tests to properly
classify tests as failing or passing in the baseline (before fix is applied).
"""

import argparse
import json
import logging
from pathlib import Path
from typing import Dict, List, Tuple

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def parse_dart_test_json_output(test_output: str) -> Dict[str, str]:
    """
    Parse JSON output from dart/flutter test execution.
    
    Args:
        test_output: Raw test output containing JSON lines
        
    Returns:
        Dictionary mapping test identifiers to their status (PASSED/FAILED)
    """
    test_results = {}
    test_id_to_info = {}  # Map test IDs to test info (name, suite)
    suite_id_to_path = {}  # Map suite IDs to file paths
    
    # First pass: collect suite and test mappings
    suite_counter = 0  # Track unique suite IDs since they may repeat
    
    for line in test_output.split('\n'):
        line = line.strip()
        if not line or not line.startswith('{'):
            continue
        
        try:
            data = json.loads(line)
            
            # Collect test file paths from suite events
            if data.get('type') == 'suite':
                suite_id = data.get('suite', {}).get('id')
                suite_path = data.get('suite', {}).get('path', '')
                
                if suite_id is not None and suite_path:
                    # Convert absolute path to relative
                    if '/testbed/' in suite_path:
                        relative_path = suite_path.split('/testbed/')[1]
                        # Use a unique key combining suite counter and original ID
                        unique_suite_key = f"{suite_counter}_{suite_id}"
                        suite_id_to_path[unique_suite_key] = relative_path
                        # Also map the original suite ID to the current path for this run
                        suite_id_to_path[suite_id] = relative_path
                        suite_counter += 1
            
            # Collect test names from testStart events
            elif data.get('type') == 'testStart':
                test_id = data.get('test', {}).get('id')
                test_name = data.get('test', {}).get('name', '')
                suite_id = data.get('test', {}).get('suiteID')
                
                if test_id and test_name and suite_id is not None:
                    # Skip loading tests
                    if 'loading' not in test_name.lower():
                        test_id_to_info[test_id] = {
                            'name': test_name,
                            'suite_id': suite_id
                        }
                    
        except json.JSONDecodeError:
            continue
    
    # Second pass: collect test results with proper identifiers
    for line in test_output.split('\n'):
        line = line.strip()
        if not line or not line.startswith('{'):
            continue
        
        try:
            data = json.loads(line)
            
            # Look for testDone events which contain the final test results
            if data.get('type') == 'testDone':
                test_id = data.get('testID')
                result = data.get('result')
                
                # Skip hidden tests (like loading tests)
                if data.get('hidden', False):
                    continue
                
                # Get test info
                test_info = test_id_to_info.get(test_id)
                if not test_info:
                    continue
                
                test_name = test_info['name']
                suite_id = test_info['suite_id']
                
                # Get the file path for this suite
                file_path = suite_id_to_path.get(suite_id, f'unknown_suite_{suite_id}')
                
                # Create test identifier in format: file_path::test_name
                test_identifier = f'{file_path}::{test_name}'
                
                if result == 'success':
                    test_results[test_identifier] = 'PASSED'
                elif result == 'error':
                    test_results[test_identifier] = 'FAILED'
                    
        except json.JSONDecodeError:
            continue
    
    return test_results


def extract_test_fields_from_logs(log_file_path: str) -> Tuple[List[str], List[str]]:
    """
    Extract FAIL_TO_PASS and PASS_TO_PASS from a test output log file.
    
    Args:
        log_file_path: Path to test_output.txt file
        
    Returns:
        Tuple of (fail_to_pass_tests, pass_to_pass_tests)
    """
    if not Path(log_file_path).exists():
        logger.warning(f"Log file not found: {log_file_path}")
        return [], []
    
    with open(log_file_path, 'r') as f:
        content = f.read()
    
    # Extract the test execution section
    start_marker = ">>>>> Start Test Output"
    end_marker = ">>>>> End Test Output"
    
    if start_marker in content and end_marker in content:
        test_section = content.split(start_marker)[1].split(end_marker)[0]
    else:
        logger.warning("Test output markers not found, using full content")
        test_section = content
    
    # Parse the test results
    test_results = parse_dart_test_json_output(test_section)
    
    # Classify tests
    fail_to_pass = []
    pass_to_pass = []
    
    for test_name, status in test_results.items():
        if status == 'FAILED':
            fail_to_pass.append(test_name)
        elif status == 'PASSED':
            pass_to_pass.append(test_name)
    
    logger.info(f"Found {len(fail_to_pass)} FAIL_TO_PASS and {len(pass_to_pass)} PASS_TO_PASS tests")
    logger.info(f"FAIL_TO_PASS: {fail_to_pass[:5]}{'...' if len(fail_to_pass) > 5 else ''}")
    logger.info(f"PASS_TO_PASS: {pass_to_pass[:5]}{'...' if len(pass_to_pass) > 5 else ''}")
    
    return fail_to_pass, pass_to_pass


def main():
    parser = argparse.ArgumentParser(description="Extract test fields from Dart evaluation logs")
    parser.add_argument("log_file", help="Path to test_output.txt file")
    
    args = parser.parse_args()
    
    fail_to_pass, pass_to_pass = extract_test_fields_from_logs(args.log_file)
    
    print(f"FAIL_TO_PASS: {json.dumps(fail_to_pass, indent=2)}")
    print(f"PASS_TO_PASS: {json.dumps(pass_to_pass, indent=2)}")


if __name__ == "__main__":
    main()
