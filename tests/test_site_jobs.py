"""The site's hourly jobs run here from its own repository. These logs are public and its code is not."""
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from tests.test_database_primary import SITE_JOBS, steps, workflow

QUIET = Path(__file__).resolve().parents[1] / "scripts/quiet.sh"
SECRET = "hidden_rule"


@pytest.mark.parametrize("name", SITE_JOBS)
def test_a_site_job_leaves_no_trace_of_the_code(name):
    text = workflow(name)
    triggers = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert re.findall(r"^  (\w+):", triggers, re.M) == (
        ["schedule", "workflow_dispatch"] if name == "radar-watchdog.yml" else ["workflow_dispatch"])
    checkout = next(step for step in steps(text) if "repository: danielet087/game-trend-radar\n" in step)
    assert "ref: main\n" in checkout and "persist-credentials: false" in checkout
    assert "token: ${{ secrets.FRONTEND_READ_TOKEN }}" in checkout
    assert text.count("FRONTEND_READ_TOKEN") == 1
    assert "upload-artifact" not in text and "actions/cache" not in text and "cache:" not in text


@pytest.mark.parametrize("name", SITE_JOBS)
def test_every_command_that_runs_the_code_is_quiet(name):
    for step in steps(workflow(name)):
        if "run: " not in step:
            continue
        script = step.split("run: ", 1)[1]
        assert "${{" not in script
        lines = [line for line in script.splitlines() if not line.strip().startswith("#")]
        runs = [line for line in lines if re.search(r"\b(python3?|node) (-m )?scripts[./]", line)]
        assert all(re.search(r"\bquiet (timeout \d+ )?(python|node) ", line) for line in runs), runs
        assert not runs or "source ../scripts/quiet.sh" in script


def quiet(*command):
    return subprocess.run(["bash", "-eo", "pipefail", "-c", f'source "{QUIET}"; quiet "$@"', "_", *map(str, command)],
                          capture_output=True, text=True)


@pytest.mark.parametrize("suffix, code", [
    (".py", f"{SECRET} = 1\nraise ValueError({SECRET})\n"), (".py", f"{SECRET} = = 1\n"),
    (".mjs", f"const {SECRET} = 1;\nthrow new Error('x', {{ cause: {SECRET} }});\n"), (".mjs", f"const {SECRET} = = 1;\n"),
])
def test_an_error_keeps_its_place_and_kind_but_no_code(tmp_path, suffix, code):
    program = sys.executable if suffix == ".py" else shutil.which("node")
    if not program:
        pytest.skip("node is not installed")
    file = tmp_path / f"job{suffix}"
    file.write_text(code)
    done = quiet(program, file)
    assert done.returncode == 1 and SECRET not in done.stdout + done.stderr
    assert "Error" in done.stderr


def test_an_error_code_stays_and_a_message_goes():
    script = "import sys; print('radar_core.StorageError: LEASE_BUSY', file=sys.stderr); raise KeyError('hidden_rule')"
    done = quiet(sys.executable, "-c", script)
    assert done.stderr.splitlines()[0] == "radar_core.StorageError LEASE_BUSY"
    assert done.stderr.splitlines()[-1] == "KeyError" and SECRET not in done.stderr


def test_a_quiet_command_keeps_its_output_and_plain_messages():
    done = quiet("bash", "-c", "echo '{\"games\": 3}'; echo 'Storage lease is busy; retrying in 9 seconds.' >&2; "
                               "echo 'The lease is busy.' >&2; exit 7")
    assert (done.returncode, done.stdout, done.stderr) == (7, '{"games": 3}\n', "The lease is busy.\n")
