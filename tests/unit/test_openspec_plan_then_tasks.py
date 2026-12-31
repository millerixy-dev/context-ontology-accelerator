"""Exercise the project schema with the pinned OpenSpec CLI in an isolated root."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def openspec(tmp_path):
    project = tmp_path / "openspec"
    project.mkdir()
    shutil.copy(ROOT / "openspec/config.yaml", project)
    shutil.copytree(ROOT / "openspec/schemas", project / "schemas")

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

    return run


def test_default_change_preserves_existing_schema(openspec, tmp_path):
    changes = tmp_path / "openspec/changes"
    existing = changes / "existing"
    existing.mkdir(parents=True)
    (existing / ".openspec.yaml").write_text("schema: spec-driven\n")
    openspec("new", "change", "new-change")
    assert openspec("status", "--change", "new-change")["schemaName"] == "tasks-then-plan"
    assert openspec("status", "--change", "existing")["schemaName"] == "spec-driven"


def test_plan_then_tasks_workflow(openspec, tmp_path):
    assert openspec("schema", "validate", "plan-then-tasks")["valid"]
    openspec("new", "change", "sample-change", "--schema", "plan-then-tasks")
    change = tmp_path / "openspec/changes/sample-change"

    def instructions(artifact):
        return openspec("instructions", artifact, "--change", "sample-change")

    def states():
        status = openspec("status", "--change", "sample-change")
        assert status["schemaName"] == "plan-then-tasks"
        return {item["id"]: item["status"] for item in status["artifacts"]}

    assert states()["design"] == "blocked"
    (change / "proposal.md").write_text("# Proposal")
    assert states()["design"] == "ready"
    assert states()["specs"] == "ready"
    design = instructions("design")
    for view in ("类图", "序列图", "活动图"):
        assert view in design["template"]
        assert view in design["instruction"]
    assert "省略依据" in design["template"]
    (change / "design.md").write_text("# Design")
    assert states()["implementation"] == "blocked"
    spec = change / "specs/sample/spec.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("# Spec Delta")
    assert states()["implementation"] == "ready"
    assert states()["tasks"] == "blocked"
    implementation = instructions("implementation")
    assert "Complexity Assessment" in implementation["template"]
    assert "验收条件：" in implementation["template"]

    tasks = change / "tasks.md"
    tasks.write_text("# Tasks\n\n## 1. 验收\n\n- [ ] 1.1 验证查询结果\n")
    assert instructions("apply")["state"] == "blocked"
    plan = change / "implementation.md"
    plan.write_text("# Implementation Plan\n\n## 1.1 验证查询结果")
    for artifact in (spec, change / "design.md", change / "proposal.md"):
        original = artifact.read_text()
        artifact.unlink()
        assert instructions("apply")["state"] == "blocked"
        artifact.write_text(original)
    task_instructions = instructions("tasks")
    assert "；验收条件：" in task_instructions["template"]
    assert implementation["rules"][0] == task_instructions["rules"][0]
    assert "Model Tier:" in implementation["template"]
    assert "等级 | OpenAI 推荐模型" in implementation["template"]
    assert "GPT-6.3 Astra" in implementation["rules"][2]
    assert "上下文范围" in implementation["rules"][1]
    assert "L4 11-15 分" in implementation["rules"][2]
    dimensions = ("目标", "验收", "上下文", "技术决策", "失败恢复", "依赖关系", "执行周期")
    for dimension in dimensions:
        assert f"{dimension}：" in implementation["rules"][0]
    assert any("仅作辅助估计" in rule for rule in implementation["rules"])
    apply = instructions("apply")
    assert apply["state"] == "ready"
    assert "scripts/validate_agent_driven.py --change" in apply["instruction"]
    assert apply["contextFiles"]["implementation"] == [str(plan.resolve())]
    assert apply["progress"]["remaining"] == 1
    tasks.write_text(tasks.read_text().replace("[ ]", "[x]"))
    assert instructions("apply")["state"] == "all_done"


def test_skip_specs_still_requires_design(openspec, tmp_path):
    openspec("new", "change", "docs-only", "--schema", "plan-then-tasks")
    change = tmp_path / "openspec/changes/docs-only"
    (change / ".openspec.yaml").write_text("schema: plan-then-tasks\nskip_specs: true\n")
    (change / "proposal.md").write_text("# Proposal")
    status = openspec("status", "--change", "docs-only")
    states = {item["id"]: item["status"] for item in status["artifacts"]}
    assert states["specs"] == "skipped"
    assert states["implementation"] == "blocked"
    (change / "design.md").write_text("# Design")
    status = openspec("status", "--change", "docs-only")
    states = {item["id"]: item["status"] for item in status["artifacts"]}
    assert states["implementation"] == "ready"
    assert states["tasks"] == "blocked"
    (change / "implementation.md").write_text("# Implementation Plan")
    (change / "tasks.md").write_text("- [ ] 1.1 更新文档")
    assert openspec("instructions", "apply", "--change", "docs-only")["state"] == "ready"
