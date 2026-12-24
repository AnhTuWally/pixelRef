"""pytest setup: the same isolation around each test as run_tests.py."""

from __future__ import annotations

import pytest

import harness


@pytest.fixture(autouse=True)
def _isolated():
    with harness.isolated():
        yield
