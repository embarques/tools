"""Local subprocess protocol regressions; no database or external service access."""
import json
import os
import sys

import pytest

from pg2mongo.employee_import import run_employee_process


def test_live_progress_keeps_final_stdout_json_and_errors_separate():
    script = '''
import json, sys
for phase in ("validation", "import"):
    for count in range(3):
        print(f"EMSYS_PROGRESS employees {phase} {count} 2", file=sys.stderr, flush=True)
print("private diagnostic", file=sys.stderr)
print(json.dumps({"rows": [{"status": "created"}, {"status": "created"}]}))
'''
    result = run_employee_process([sys.executable, "-c", script], os.environ.copy(), 2)
    assert result.returncode == 0
    assert len(json.loads(result.stdout)["rows"]) == 2
    assert result.stderr == "private diagnostic"
    assert "EMSYS_PROGRESS" not in result.stdout + result.stderr


def test_progress_count_mismatch_stops_process_without_claiming_completion():
    script = '''
import sys, time
print("EMSYS_PROGRESS employees import 3 3", file=sys.stderr, flush=True)
time.sleep(60)
'''
    with pytest.raises(ValueError, match="differs from source"):
        run_employee_process([sys.executable, "-c", script], os.environ.copy(), 2)
