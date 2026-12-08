"""Turns every YAML test case in tests/specs/ into one pytest test.

Requirement IDs are written into the JUnit XML (<property name="requirements">),
into Allure (as labels and links) and into the SQLite result store.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from testbench import SpecRunner, load_requirements, load_specs

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = load_requirements(ROOT / "requirements" / "acc_requirements.yaml")
SPECS = load_specs(ROOT / "tests" / "specs", known_reqs=set(REQUIREMENTS))

try:
    import allure
except ImportError:  # pragma: no cover
    allure = None


@pytest.mark.parametrize(
    "spec",
    [pytest.param(s, id=s.id, marks=[getattr(pytest.mark, t) for t in s.tags]) for s in SPECS],
)
def test_spec(spec, bench, timing_scale, record_property):
    record_property("requirements", ",".join(spec.requirements))
    record_property("source", spec.source)
    if allure is not None:
        allure.dynamic.title(f"{spec.id}: {spec.title}")
        allure.dynamic.feature(spec.source.removesuffix(".yaml"))
        for req in spec.requirements:
            allure.dynamic.label("requirement", req)
            allure.dynamic.story(f"{req} {REQUIREMENTS[req]['title']}")

    runner = SpecRunner(bench, timing_scale)
    try:
        runner.run(spec)
    finally:
        if allure is not None:
            allure.attach("\n".join(runner.log), name="step log", attachment_type=allure.attachment_type.TEXT)
        print("\n".join(runner.log))  # shown by pytest on failure
