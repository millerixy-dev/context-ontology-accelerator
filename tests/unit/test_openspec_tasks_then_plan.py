"""Check task-first planning and per-task designs with OpenSpec."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("skip_specs", [False, True])
def test_tasks_then_plan_workflow(tmp_path, skip_specs):
    project = tmp_path / "openspec"
    shutil.copytree(ROOT / "openspec/schemas", project / "schemas")
    shutil.copy(ROOT / "openspec/config.yaml", project)

    def run(*args):
        result = subprocess.run(
            [ROOT / "node_modules/.bin/openspec", *args, "--json"],
            cwd=tmp_path,
            env={**os.environ, "OPENSPEC_TELEMETRY": "0"},
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr or result.stdout
        return json.loads(result.stdout)

    def status():
        result = run("status", "--change", "sample-change")
        assert result["schemaName"] == "tasks-then-plan"
        return {item["id"]: item["status"] for item in result["artifacts"]}

    def instructions(artifact):
        return run("instructions", artifact, "--change", "sample-change")

    assert run("schema", "validate", "tasks-then-plan")["valid"]
    run("new", "change", "sample-change")
    change = project / "changes/sample-change"
    if skip_specs:
        (change / ".openspec.yaml").write_text("schema: tasks-then-plan\nskip_specs: true\n")
    (change / "proposal.md").write_text("# Proposal")
    assert status()["specs"] == ("skipped" if skip_specs else "ready")
    assert status()["design"] == "ready"
    assert status()["tasks"] == "blocked"
    architecture = instructions("design")
    assert "主 Agent" in architecture["instruction"]
    assert "## Global Design Review" in architecture["template"]
    (change / "design.md").write_text("# Design")
    if not skip_specs:
        assert status()["tasks"] == "blocked"
        spec = change / "specs/sample/spec.md"
        spec.parent.mkdir(parents=True)
        spec.write_text("# Spec Delta")
    assert status()["tasks"] == "ready"
    assert status()["implementation"] == "blocked"
    assert instructions("apply")["state"] == "blocked"
    checklist = instructions("tasks")
    assert "主 Agent" in checklist["instruction"]
    assert "前置：" in checklist["template"]
    assert "验收条件：" in checklist["template"]
    assert "粒度" in checklist["rules"][0]
    tasks = change / "tasks.md"
    tasks.write_text(
        "## 1. 查询\n\n"
        "- [ ] 1.1 加载本体；前置：无；验收条件：类数量为 3\n"
        "- [ ] 1.2 查询本体；前置：1.1；验收条件：返回 3 行\n"
    )
    assert status()["implementation"] == "ready"
    assert instructions("apply")["state"] == "blocked"
    design = instructions("implementation")
    assert "implementations/T1.2.md" in design["instruction"]
    assert "全局设计审查" in design["instruction"]
    assert "Inputs:" in design["template"]
    assert "Read:" in design["template"]
    assert "Complexity Assessment" in design["template"]
    assert "上下文范围" in design["rules"][1]
    plans = change / "implementations"
    plans.mkdir()
    for number in ("1.1", "1.2"):
        (plans / f"T{number}.md").write_text(f"# Implementation Plan\n\n## {number} 查询")
    assert run("status", "--change", "sample-change")["isPlanningComplete"]
    apply = instructions("apply")
    assert apply["state"] == "ready"
    assert apply["progress"]["remaining"] == 2
    assert "validate_agent_driven.py" in apply["instruction"]
    for rule in ("主 Agent", "子 Agent", "按任务加载上下文", "D1", "D2", "D3", "恢复点", "集成验收"):
        assert rule in apply["instruction"]
    assert apply["contextFiles"]["implementation"] == [str(path.resolve()) for path in sorted(plans.glob("T*.md"))]
    tasks.write_text(tasks.read_text().replace("[ ]", "[x]", 1))
    assert instructions("apply")["progress"]["remaining"] == 1
    tasks.write_text(tasks.read_text().replace("[ ]", "[x]"))
    assert instructions("apply")["state"] == "all_done"
