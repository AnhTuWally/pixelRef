"""Static guards for the release pipeline: the key must be unreachable from pull requests."""

from __future__ import annotations

import re

import yaml

from harness import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"


def load(name: str) -> tuple[dict, str]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return yaml.safe_load(text), text


def triggers(doc: dict) -> dict:
    return doc.get(True) or doc.get("on")  # YAML 1.1 reads the key `on` as True


def test_no_workflow_uses_dangerous_triggers():
    for path in WORKFLOWS.glob("*.yml"):
        doc, text = load(path.name)
        assert "pull_request_target" not in triggers(doc), path.name
        assert "workflow_run" not in triggers(doc), path.name
        assert doc["permissions"] == {"contents": "read"}, f"{path.name}: default token must be read-only"


def test_ci_has_no_secrets_and_runs_on_pull_requests():
    doc, text = load("ci.yml")
    assert "pull_request" in triggers(doc)
    assert "secrets." not in text and "environment:" not in text


def test_linux_build_has_no_secrets_and_publishes_nothing():
    doc, text = load("linux-build.yml")
    assert set(triggers(doc)) == {"workflow_call", "workflow_dispatch", "pull_request"}
    assert "secrets." not in text and "environment:" not in text
    assert not any("permissions" in job for job in doc["jobs"].values())
    assert "--max-glibc 2.34" in text  # what the README promises


def test_release_runs_only_on_tags_and_only_sign_job_sees_the_key():
    doc, text = load("release.yml")
    assert set(triggers(doc)) == {"push"} and triggers(doc)["push"] == {"tags": ["v*"]}
    holders = [name for name, job in doc["jobs"].items() if "secrets.PIXELREF_RELEASE_KEY" in yaml.safe_dump(job)]
    assert holders == ["sign"], holders
    assert doc["jobs"]["sign"]["environment"] == "release"
    assert "secrets." not in yaml.safe_dump({k: v for k, v in doc["jobs"].items() if k != "sign"})
    writers = [name for name, job in doc["jobs"].items() if job.get("permissions", {}).get("contents") == "write"]
    assert writers == ["publish"]
    assert doc["jobs"]["publish"]["needs"] == "sign" and set(doc["jobs"]["sign"]["needs"]) == {"test", "build", "linux"}
    assert doc["jobs"]["linux"] == {"uses": "./.github/workflows/linux-build.yml"}, "it must be given no secrets"


def test_ci_parts_cover_the_whole_suite():
    """Every test file runs in exactly one part, and the parts in ci.yml are all of them."""
    from run_tests import shard

    files = sorted((ROOT / "tests").glob("test_*.py"))
    parts = [shard(files, f"{k}/4") for k in range(1, 5)]
    assert sorted(f for part in parts for f in part) == files and all(parts)
    entries = load("ci.yml")[0]["jobs"]["test"]["strategy"]["matrix"]["include"]
    for system in ("ubuntu-latest", "windows-latest"):
        mine = [e for e in entries if e["os"] == system]
        count = len(mine)
        assert [e["shard"] for e in mine] == [f"{k}/{count}" for k in range(1, count + 1)], system
        assert sum(bool(e.get("gate")) for e in mine) == 1, f"{system}: the update tests run once"


def test_untrusted_values_never_expand_inside_shell_scripts():
    """Tag names, branch names and secrets reach scripts only through env vars, never `${{ }}` in `run`."""
    for path in WORKFLOWS.glob("*.yml"):
        doc, _ = load(path.name)
        for job in doc["jobs"].values():
            for step in job.get("steps", ()):
                assert "${{" not in step.get("run", ""), (path.name, step.get("name"))


def test_actions_are_versioned_and_publish_verifies_before_releasing():
    for path in WORKFLOWS.glob("*.yml"):
        doc, _ = load(path.name)
        for job in doc["jobs"].values():
            for step in job.get("steps", ()):
                if "uses" in step:
                    assert re.match(r"^[\w.-]+/[\w.-]+@(v\d+|[0-9a-f]{40})$", step["uses"]), step["uses"]
    publish = load("release.yml")[0]["jobs"]["publish"]["steps"]
    names = [s.get("name", "") for s in publish]
    draft = next(i for i, n in enumerate(names) if n.startswith("Create a draft"))
    verify = next(i for i, n in enumerate(names) if n.startswith("Re-download"))
    final = next(i for i, n in enumerate(names) if n.startswith("Publish"))
    assert draft < verify < final
    assert all(tool in publish[verify]["run"] for tool in ("verify_release.py", "release_sums.py verify"))
    assert "--draft" in publish[draft]["run"] and "--draft=false" in publish[final]["run"]
