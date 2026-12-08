"""Tests of the YAML spec engine itself - a test framework needs its own tests."""

import textwrap

import pytest

from testbench.spec import SpecError, check, load_specs


@pytest.mark.parametrize(
    "actual, condition, expected",
    [
        (80, 80, True),
        (80.0000001, 80, True),
        ("ACTIVE", "ACTIVE", True),
        ("STANDBY", "ACTIVE", False),
        (1.5, {"min": 0, "max": 2.0}, True),
        (2.5, {"min": 0, "max": 2.0}, False),
        (0, {"gt": 0}, False),
        (-0.1, {"lt": 0}, True),
        (3, {"ne": 0}, True),
        ("FAULT", {"ne": "ACTIVE"}, True),
    ],
)
def test_check(actual, condition, expected):
    assert check(actual, condition) is expected


def test_check_rejects_unknown_operator():
    with pytest.raises(SpecError):
        check(1, {"between": [0, 2]})


def write(tmp_path, body: str):
    (tmp_path / "x.yaml").write_text(textwrap.dedent(body))
    return tmp_path


def test_missing_requirement_is_rejected(tmp_path):
    folder = write(tmp_path, """
        tests:
          - id: T1
            title: t
            requirements: []
            steps: [{wait_ms: 1}]
    """)
    with pytest.raises(SpecError, match="at least one requirement"):
        load_specs(folder)


def test_unknown_requirement_is_rejected(tmp_path):
    folder = write(tmp_path, """
        tests:
          - id: T1
            title: t
            requirements: [REQ-NOPE]
            steps: [{wait_ms: 1}]
    """)
    with pytest.raises(SpecError, match="unknown requirement"):
        load_specs(folder, known_reqs={"REQ-ACC-001"})


def test_step_with_two_actions_is_rejected(tmp_path):
    folder = write(tmp_path, """
        tests:
          - id: T1
            title: t
            requirements: [R1]
            steps: [{wait_ms: 1, stop: VehicleData}]
    """)
    with pytest.raises(SpecError, match="exactly one"):
        load_specs(folder)


def test_duplicate_ids_are_rejected(tmp_path):
    folder = write(tmp_path, """
        tests:
          - {id: T1, title: a, requirements: [R1], steps: [{wait_ms: 1}]}
          - {id: T1, title: b, requirements: [R1], steps: [{wait_ms: 1}]}
    """)
    with pytest.raises(SpecError, match="duplicate"):
        load_specs(folder)


def test_repository_specs_are_valid():
    """All real spec files load and every requirement is covered by at least one test."""
    from pathlib import Path

    from testbench.spec import load_requirements

    root = Path(__file__).resolve().parents[2]
    reqs = load_requirements(root / "requirements" / "acc_requirements.yaml")
    specs = load_specs(root / "tests" / "specs", known_reqs=set(reqs))
    covered = {r for s in specs for r in s.requirements}
    assert covered == set(reqs), f"requirements without tests: {sorted(set(reqs) - covered)}"
