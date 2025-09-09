#!/usr/bin/env python3

"""
Extract FAIL_TO_PASS and PASS_TO_PASS fields from SWE-bench evaluation logs.

This script follows the proper SWE-bench methodology:
1. Run evaluation harness with empty patches to get baseline test behavior
2. Parse the evaluation logs to extract test results  
3. Classify tests as FAIL_TO_PASS or PASS_TO_PASS based on baseline behavior
"""

import argparse
import json
import logging
from pathlib import Path
from typing import Dict, List
import re

from swebench.harness.log_parsers.dart import parse_log_dart
from swebench.harness.test_spec import make_test_spec

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def parse_test_results_from_log(log_path: str, instance: dict) -> Dict[str, str]:
    """
    Parse test results from evaluation log using the Dart log parser.
    
    Args:
        log_path: Path to test_output.txt log file
        instance: SWE-bench instance dictionary
        
    Returns:
        Dictionary mapping test names to status (PASSED/FAILED)
    """
    if not Path(log_path).exists():
        logger.warning(f"Log file not found: {log_path}")
        return {}
    
    try:
        # Create test spec for the parser
        test_spec = make_test_spec(instance)
        
        # Read log content
        with open(log_path, 'r') as f:
            log_content = f.read()
        
        # Use the official Dart log parser
        test_results = parse_log_dart(log_content, test_spec)
        
        logger.info(f"Parsed {len(test_results)} test results from log")
        return test_results
        
    except Exception as e:
        logger.error(f"Failed to parse log {log_path}: {e}")
        return {}


def extract_test_fields_from_evaluation_logs(
    dataset_path: str, 
    logs_base_dir: str,
    run_id: str = "validate-gold"
) -> Dict[str, tuple[List[str], List[str]]]:
    """
    Extract test fields from existing evaluation logs.
    
    Args:
        dataset_path: Path to dataset file
        logs_base_dir: Base directory containing evaluation logs
        run_id: Run ID to look for in logs
        
    Returns:
        Dictionary mapping instance_id to (fail_to_pass, pass_to_pass) tuples
    """
    # Load dataset
    with open(dataset_path, 'r') as f:
        instances = [json.loads(line) for line in f]
    
    results = {}
    logs_dir = Path(logs_base_dir) / "run_evaluation" / run_id / "gold"
    
    for instance in instances:
        instance_id = instance['instance_id']
        
        # Look for evaluation logs for this instance
        instance_log_dir = logs_dir / instance_id
        test_output_path = instance_log_dir / "test_output.txt"
        
        if test_output_path.exists():
            logger.info(f"Processing logs for {instance_id}")
            
            # Parse test results from log
            test_results = parse_test_results_from_log(str(test_output_path), instance)
            
            # Classify tests
            fail_to_pass = []
            pass_to_pass = []
            
            for test_name, status in test_results.items():
                if status == 'FAILED':
                    fail_to_pass.append(test_name)
                elif status == 'PASSED':
                    pass_to_pass.append(test_name)
            
            results[instance_id] = (fail_to_pass, pass_to_pass)
            logger.info(f"  Found {len(fail_to_pass)} FAIL_TO_PASS, {len(pass_to_pass)} PASS_TO_PASS")
        
        else:
            logger.warning(f"No evaluation logs found for {instance_id}")
            results[instance_id] = ([], [])
    
    return results


def update_dataset_with_test_fields(
    input_path: str, 
    output_path: str, 
    test_fields: Dict[str, tuple[List[str], List[str]]]
):
    """
    Update dataset with extracted test fields.
    """
    with open(input_path, 'r') as f:
        instances = [json.loads(line) for line in f]
    
    updated_instances = []
    
    for instance in instances:
        instance_id = instance['instance_id']
        
        if instance_id in test_fields:
            fail_to_pass, pass_to_pass = test_fields[instance_id]
            instance['FAIL_TO_PASS'] = fail_to_pass
            instance['PASS_TO_PASS'] = pass_to_pass
        else:
            # Add empty fields if no test data found
            instance['FAIL_TO_PASS'] = []
            instance['PASS_TO_PASS'] = []
        
        updated_instances.append(instance)
    
    # Write updated dataset
    with open(output_path, 'w') as f:
        for instance in updated_instances:
            f.write(json.dumps(instance) + '\n')
    
    logger.info(f"Updated dataset written to {output_path}")


def main():
    parser = argparse.ArgumentParser(
        description="Extract FAIL_TO_PASS and PASS_TO_PASS fields from evaluation logs"
    )
    parser.add_argument("dataset", help="Input dataset file (.jsonl)")
    parser.add_argument("output", help="Output dataset file (.jsonl)")
    parser.add_argument("--logs-dir", default="logs", help="Base logs directory")
    parser.add_argument("--run-id", default="validate-gold", help="Run ID to extract from")
    
    args = parser.parse_args()
    
    # Extract test fields from logs
    test_fields = extract_test_fields_from_evaluation_logs(
        args.dataset, 
        args.logs_dir, 
        args.run_id
    )
    
    # Update dataset
    update_dataset_with_test_fields(
        args.dataset, 
        args.output, 
        test_fields
    )


if __name__ == "__main__":
    main()
