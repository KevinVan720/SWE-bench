#!/usr/bin/env python3
"""
Create final working Dart/Flutter dataset with only instances that have non-zero FAIL_TO_PASS/PASS_TO_PASS results.

This script combines results from multiple F2P evaluation runs and filters the original dataset
to include only instances with meaningful test results.

Usage:
    python create_final_dataset.py --input out/dart_dataset_prkey.jsonl --output out/dart_dataset_final_working.jsonl
"""

import argparse
import json
from pathlib import Path


def collect_successful_instances(result_dirs: list[str]) -> dict:
    """
    Collect instances with non-zero F2P/P2P results from evaluation runs.
    
    Args:
        result_dirs: List of paths to evaluation result directories
        
    Returns:
        Dict mapping instance_id to best F2P/P2P results
    """
    successful_instances = {}
    
    for result_dir in result_dirs:
        gold_dir = Path(result_dir)
        if not gold_dir.exists():
            print(f"Warning: Result directory {result_dir} does not exist, skipping...")
            continue
            
        print(f"Scanning {result_dir}...")
        
        for folder in gold_dir.iterdir():
            if folder.is_dir():
                result_file = folder / 'computed_test_fields.json'
                if result_file.exists():
                    try:
                        with open(result_file) as f:
                            data = json.load(f)
                            f2p = data.get('FAIL_TO_PASS', [])
                            p2p = data.get('PASS_TO_PASS', [])
                            
                            # Only include instances with non-zero results
                            if len(f2p) > 0 or len(p2p) > 0:
                                # Use the best result if instance appears in multiple runs
                                current_total = len(f2p) + len(p2p)
                                if (folder.name not in successful_instances or 
                                    current_total > len(successful_instances[folder.name].get('FAIL_TO_PASS', [])) + 
                                                   len(successful_instances[folder.name].get('PASS_TO_PASS', []))):
                                    successful_instances[folder.name] = {
                                        'FAIL_TO_PASS': f2p,
                                        'PASS_TO_PASS': p2p
                                    }
                    except Exception as e:
                        print(f"Warning: Could not parse {result_file}: {e}")
                        continue
    
    return successful_instances


def create_final_dataset(input_path: str, output_path: str, result_dirs: list[str]):
    """
    Create final dataset with only successful instances.
    
    Args:
        input_path: Path to original dataset JSONL
        output_path: Path to write filtered dataset
        result_dirs: List of evaluation result directories to scan
    """
    # Collect successful instances
    successful_instances = collect_successful_instances(result_dirs)
    print(f"Found {len(successful_instances)} instances with non-zero F2P/P2P results")
    
    # Load original dataset and filter to successful instances
    output_dataset = []
    with open(input_path) as f:
        for line in f:
            instance = json.loads(line)
            instance_id = instance['instance_id']
            
            if instance_id in successful_instances:
                # Update with the computed F2P/P2P results
                instance['FAIL_TO_PASS'] = successful_instances[instance_id]['FAIL_TO_PASS']
                instance['PASS_TO_PASS'] = successful_instances[instance_id]['PASS_TO_PASS']
                output_dataset.append(instance)
    
    # Write the filtered dataset
    with open(output_path, 'w') as f:
        for instance in output_dataset:
            f.write(json.dumps(instance) + '\n')
    
    # Print summary statistics
    total_instances = 0
    with open(input_path) as f:
        total_instances = sum(1 for line in f)
    
    total_f2p = sum(len(inst['FAIL_TO_PASS']) for inst in output_dataset)
    total_p2p = sum(len(inst['PASS_TO_PASS']) for inst in output_dataset)
    
    print(f'')
    print(f'✅ FINAL WORKING DATASET CREATED:')
    print(f'Output file: {output_path}')
    print(f'Total instances: {len(output_dataset)}')
    print(f'Coverage: {len(output_dataset)}/{total_instances} original instances ({len(output_dataset)/total_instances*100:.1f}%)')
    print(f'')
    print(f'📊 DATASET STATISTICS:')
    print(f'Instances with F2P > 0: {sum(1 for inst in output_dataset if len(inst["FAIL_TO_PASS"]) > 0)}')
    print(f'Instances with P2P > 0: {sum(1 for inst in output_dataset if len(inst["PASS_TO_PASS"]) > 0)}')
    print(f'Total F2P tests: {total_f2p}')
    print(f'Total P2P tests: {total_p2p}')
    print(f'Total tests: {total_f2p + total_p2p}')
    print(f'Average tests per instance: {(total_f2p + total_p2p)/len(output_dataset):.1f}')
    
    # Show top instances
    print(f'')
    print(f'🏆 TOP 10 INSTANCES BY TOTAL TESTS:')
    output_dataset.sort(key=lambda x: len(x['FAIL_TO_PASS']) + len(x['PASS_TO_PASS']), reverse=True)
    for i, instance in enumerate(output_dataset[:10], 1):
        f2p_count = len(instance['FAIL_TO_PASS'])
        p2p_count = len(instance['PASS_TO_PASS'])
        print(f'  {i:2d}. {instance["instance_id"]}: F2P={f2p_count}, P2P={p2p_count} (total={f2p_count+p2p_count})')


def main():
    parser = argparse.ArgumentParser(description='Create final working Dart/Flutter dataset')
    parser.add_argument('--input', default='out/dart_dataset_prkey.jsonl', 
                       help='Input dataset JSONL file (default: out/dart_dataset_prkey.jsonl)')
    parser.add_argument('--output', default='out/dart_dataset_final_working.jsonl',
                       help='Output dataset JSONL file (default: out/dart_dataset_final_working.jsonl)')
    parser.add_argument('--result-dirs', nargs='+', 
                       default=[
                           'logs/run_evaluation/dart-f2p-final-corrected/gold',
                           'logs/run_evaluation/dart-f2p-clean-final/gold'
                       ],
                       help='Evaluation result directories to scan for F2P/P2P results')
    
    args = parser.parse_args()
    
    create_final_dataset(args.input, args.output, args.result_dirs)


if __name__ == '__main__':
    main()
