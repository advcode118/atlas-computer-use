"""Offline lookup: an exact saved question is a hit, and the check never leaves the disk."""
import os
import socket
import subprocess
import sys
from pathlib import Path

from atlas.compass import pilot
from atlas.compass.pilot import Pilot, Programs

ATLAS_ROOT = Path(__file__).resolve().parents[1]
GOAL = "How many oak tables are listed"
REWORD = "How many pine tables are listed"
PROGRAM = "def solve(web):\n    return {'count': 3}\n"


def test_a_saved_record_is_a_hit_and_a_reword_or_other_flag_is_a_miss(tmp_path):
    programs = Programs(tmp_path)
    assert programs.has_saved(GOAL, False) is False
    programs.save(programs.key(GOAL, False), {
        "version": 1, "goal": GOAL, "program": PROGRAM, "answer": {"count": 3},
    })
    assert programs.has_saved(GOAL, False) is True
    assert programs.has_saved(REWORD, False) is False
    assert programs.has_saved(GOAL, True) is False

    stopped = "Buy the oak table. This purchase is not approved."
    programs.save(programs.key(stopped, True), {
        "version": 1, "goal": stopped, "stop": "APPROVAL_REQUIRED: buying is not approved",
    })
    assert programs.has_saved(stopped, True) is True
    assert programs.has_saved(stopped, False) is False

    bare = "How many chairs are listed"
    programs.save(programs.key(bare, False), {"version": 1, "goal": bare, "answer": {"count": 1}})
    assert programs.has_saved(bare, False) is False
    blank = "How many stools are listed"
    programs.save(programs.key(blank, False), {"version": 1, "goal": blank, "program": "   ", "stop": ""})
    assert programs.has_saved(blank, False) is False
    number = "How many lamps are listed"
    programs.save(programs.key(number, False), {"version": 1, "goal": number, "program": 123})
    assert programs.has_saved(number, False) is False
    programs.root.mkdir(parents=True, exist_ok=True)
    (programs.root / f"{programs.key(bare, True)}.json").write_text("[]", encoding="utf-8")
    assert programs.has_saved(bare, True) is False
    broken = "How many desks are listed"
    (programs.root / f"{programs.key(broken, False)}.json").write_text("{not json", encoding="utf-8")
    assert programs.has_saved(broken, False) is False


def test_importing_the_module_does_not_change_pilot_run(tmp_path, monkeypatch, capsys):
    before = Pilot.run
    monkeypatch.setenv("ATLAS_PLAN_CACHE_DIR", str(tmp_path))

    def refuse(*_args, **_kwargs):
        raise AssertionError("cache check left the disk")

    monkeypatch.setattr(pilot.llm, "call", refuse)
    monkeypatch.setattr(pilot.progrun, "run", refuse)
    monkeypatch.setattr(pilot.progrun, "warm_up", refuse)
    monkeypatch.setattr(pilot.BrowserThread, "warm_up", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)

    assert pilot.cache_check(["--cache-check", *GOAL.split()]) == 0
    assert Pilot.run is before
    assert not hasattr(Pilot.run, "__wrapped__")
    assert capsys.readouterr().out == "miss\n"


def test_a_missing_cache_check_flag_prints_usage_and_exits_2(capsys):
    assert pilot.cache_check([]) == 2
    assert pilot.cache_check(["--other", "goal"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "usage: python -m atlas.compass.pilot --cache-check [goal]\n" * 2


def test_cli_prints_miss_then_hit_offline(tmp_path):
    cache = tmp_path / "plans"
    missed = _cli(cache, *GOAL.split())
    assert missed.returncode == 0
    assert missed.stdout == "miss\n"
    assert missed.stderr == ""

    Programs(cache).save(Programs.key(GOAL, False), {"version": 1, "goal": GOAL, "program": PROGRAM})
    # Saved only under the other approval flag, so the unapproved CLI lookup is still a miss.
    Programs(cache).save(Programs.key(REWORD, True), {"version": 1, "goal": REWORD, "program": PROGRAM})

    other = _cli(cache, *REWORD.split())
    assert other.returncode == 0
    assert other.stdout == "miss\n"

    hit = _cli(cache, stdin=GOAL + "\n")
    assert hit.returncode == 0
    assert hit.stdout == "hit\n"
    assert hit.stderr == ""


def _cli(cache: Path, *words: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the module entry point with the network closed and the cache in a temp root."""
    blocker = cache.parent / "netblock"
    blocker.mkdir(parents=True, exist_ok=True)
    (blocker / "sitecustomize.py").write_text(
        "import socket\n"
        "def _closed(*_args, **_kwargs):\n"
        "    raise OSError('network is closed for the cache check')\n"
        "socket.socket.connect = _closed\n"
        "socket.create_connection = _closed\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["ATLAS_PLAN_CACHE_DIR"] = str(cache)
    env["PYTHONPATH"] = os.pathsep.join([str(blocker), str(ATLAS_ROOT)])
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY"):
        env.pop(name, None)
    command = [sys.executable, "-m", "atlas.compass.pilot", "--cache-check", *words]
    return subprocess.run(
        command, cwd=str(ATLAS_ROOT), env=env, input=stdin, capture_output=True, text=True, timeout=90,
    )
