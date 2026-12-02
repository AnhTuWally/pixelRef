"""pytest setup: the same per-test cleanup as run_tests.py."""

from __future__ import annotations

import os

import pytest

import harness


@pytest.fixture(autouse=True)
def _cleanup():
    start_dir = os.getcwd()
    yield
    harness.flush_deleted()
    os.chdir(start_dir)
