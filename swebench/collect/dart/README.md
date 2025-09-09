# Dart Dataset Collection and Processing Tools

This directory contains tools specific to Dart/Flutter dataset collection and processing for SWE-bench.

## Files Overview

### 📊 Data Files
- **`dart_repos.txt`** - List of Dart repositories for dataset collection
- **`dart_repos_clean.txt`** - Cleaned/filtered list of Dart repositories  
- **`gold.dart-smoke.json`** - Evaluation results from Dart smoke test run

### 🔧 Processing Scripts

#### Dataset Collection
- **`get_top_pubdev.py`** - Scrapes top Dart/Flutter packages from pub.dev with GitHub repository information
- **`gen_dart_constants.py`** - Generates SWE-bench constants file (`dart.py`) with Docker specs for each repository/version

#### Test Field Generation
- **`extract_dart_test_fields.py`** - ⭐ **Main tool** for extracting FAIL_TO_PASS and PASS_TO_PASS fields from SWE-bench evaluation logs
- **`generate_dart_test_fields.py`** - Alternative approach using direct test execution (more complex)
- **`generate_dart_baseline.py`** - Script for running baseline evaluations using SWE-bench harness
- **`extract_test_fields_from_logs.py`** - Generic log parsing utilities

#### Documentation
- **`generate_test_fields_properly.md`** - Complete guide on the proper SWE-bench methodology for generating test fields

## Usage

### Dataset Collection Workflow

#### 1. Collect Top Dart/Flutter Packages
```bash
# Scrape top packages from pub.dev (requires GITHUB_TOKEN)
export GITHUB_TOKEN="your_token_here"
python3 swebench/collect/dart/get_top_pubdev.py \
    --max-repos 1000 \
    --output pubdev_rankings.jsonl \
    --query "flutter" \
    --sort "popularity"
```

#### 2. Generate SWE-bench Constants
```bash
# Generate dart.py constants file from your dataset
python3 swebench/collect/dart/gen_dart_constants.py \
    --dataset_path out/dart_dataset_20230101.jsonl \
    --out_file swebench/harness/constants/dart.py \
    --log_level INFO
```

### Extracting Test Fields from Existing Logs

If you already have evaluation logs from running SWE-bench on your Dart dataset:

```bash
# Extract FAIL_TO_PASS and PASS_TO_PASS fields from evaluation logs
python3 swebench/collect/dart/extract_dart_test_fields.py \
    logs/run_evaluation/<run_id>/gold/<instance_id>/test_output.txt
```

**Output format** (matches Python convention):
```json
{
  "FAIL_TO_PASS": [
    "device_frame/test/devices_golden_test.dart::The frame renders correctly for  ios_phone_iphone-11-pro-max",
    "device_frame/test/devices_golden_test.dart::The frame renders correctly for  ios_phone_iphone-12-mini"
  ],
  "PASS_TO_PASS": []
}
```

### Generating Test Fields from Scratch

To generate test fields for a new Dart dataset:

1. **Prepare dataset with temporary empty fields**:
```bash
python3 -c "
import json
with open('your_dart_dataset.jsonl', 'r') as f:
    instances = [json.loads(line) for line in f]
for instance in instances:
    instance['version'] = str(instance['pull_number'])
    instance['FAIL_TO_PASS'] = []
    instance['PASS_TO_PASS'] = []
with open('dart_dataset_temp.jsonl', 'w') as f:
    for instance in instances:
        f.write(json.dumps(instance) + '\n')
"
```

2. **Run SWE-bench evaluation with gold patches**:
```bash
python -m swebench.harness.run_evaluation \
    --dataset_name dart_dataset_temp.jsonl \
    --predictions_path gold \
    --max_workers 4 \
    --run_id dart-baseline \
    --namespace ''
```

3. **Extract test fields from logs**:
```bash
# For each instance
python3 swebench/collect/dart/extract_dart_test_fields.py \
    logs/run_evaluation/dart-baseline/gold/<instance_id>/test_output.txt
```

## Methodology

This follows the **proper SWE-bench methodology**:

1. **Run actual tests** in the evaluation environment
2. **Parse test execution logs** to get real test names and results
3. **Classify tests** based on baseline behavior:
   - Tests that **fail** without the fix → `FAIL_TO_PASS`
   - Tests that **pass** without the fix → `PASS_TO_PASS`

This ensures the test fields are based on **actual test execution** rather than heuristics or guesses.

## Test Identifier Format

Dart test identifiers follow the same format as other SWE-bench languages:

- **Format**: `file_path::test_name`
- **Example**: `device_frame/test/devices_golden_test.dart::The frame renders correctly for  ios_phone_iphone-11-pro-max`
- **Matches**: Python format like `test/cli/commands_test.py::test__cli__fix_multiple_errors_quiet_force`

## Integration with SWE-bench

These test fields are used by the SWE-bench evaluation harness to:
- Determine if patches successfully fix failing tests (FAIL_TO_PASS → success)
- Ensure patches don't break existing functionality (PASS_TO_PASS → maintenance)
- Calculate resolution metrics and success rates
