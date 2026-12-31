"""Regression cases for both OpenSpec planning workflows."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.validate_agent_driven import load_routes, plantuml_command, validate_change

ROOT = Path(__file__).resolve().parents[2]
DESIGN = """# Design

## UML

| 必选图 | 设计问题 | 选择 | 图的位置或省略依据 |
| --- | --- | --- | --- |
| 类图 | 结构 | 绘制 | Class Diagram |
| 序列图 | 交互 | 绘制 | Sequence Diagram |
| 活动图 | 流程 | 绘制 | Activity Diagram |

### Class Diagram

~~~mermaid
classDiagram
class Query
~~~

### Sequence Diagram

~~~mermaid
sequenceDiagram
Client->>Query: 请求
~~~

### Activity Diagram

~~~mermaid
flowchart TD
A[校验] --> B[查询]
~~~
"""
ASSESSMENT = """### Complexity Assessment

| 上下文范围 | 实现不确定性 | 推理难度 | 依赖复杂度 | 验证难度 | 总分 | 等级 | OpenAI 推荐模型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1 | 1 | 0 | 1 | 4 | L2 | GPT-6.1 Terra |

- 评分依据: 单模块，已有实现，常规逻辑，无依赖，单元测试
- Risk: 低
- Uncertainty: 低
- 推荐理由: 常规参数检查与查询
- Model Tier: L2 常规
"""
DETAILS = """### Objective

实现查询行为

### References

- Spec: 查询契约
- Design: 查询设计
- Depends on: 无

### Target Files

- query.py

### Implementation Strategy

复用查询方法

### Constraints

无

### Verification

- 验证方法：运行 pytest
"""
PLAN = f"""# Implementation Plan

## 1.1 校验

{DETAILS}- 验收条件：非法输入返回 400

{ASSESSMENT}
## 1.2 查询

{DETAILS}- 验收条件：命中时返回一条记录

{ASSESSMENT}"""
TASKS = """# Tasks

## 1. 查询

- [X] 1.1 校验；验收条件：非法输入返回 400
- [ ] 1.2 查询；验收条件：命中时返回一条记录

## Workflow follow-up

- 归档
"""


@pytest.fixture
def change(tmp_path):
    root = tmp_path / "openspec"
    path = root / "changes/sample"
    path.mkdir(parents=True)
    shutil.copy(ROOT / "openspec/config.yaml", root)
    shutil.copytree(ROOT / "openspec/schemas/plan-then-tasks", root / "schemas/plan-then-tasks")
    (path / ".openspec.yaml").write_text("schema: plan-then-tasks\nskip_specs: true\n")
    (path / "proposal.md").write_text("# Proposal")
    (path / "design.md").write_text(DESIGN)
    (path / "implementation.md").write_text(PLAN)
    (path / "tasks.md").write_text(TASKS)
    return path


@pytest.mark.parametrize(
    ("score", "level", "tier", "model"),
    [
        (0, "L1", "轻量", "GPT-6 Luna"),
        (3, "L1", "轻量", "GPT-6 Luna"),
        (4, "L2", "常规", "GPT-6.1 Terra"),
        (6, "L2", "常规", "GPT-6.1 Terra"),
        (7, "L3", "高能力", "GPT-6.2 Sol"),
        (10, "L3", "高能力", "GPT-6.2 Sol"),
        (11, "L4", "旗舰", "GPT-6.3 Astra"),
        (15, "L4", "旗舰", "GPT-6.3 Astra"),
    ],
)
def test_routing_boundaries(change, score, level, tier, model):
    values = [min(3, max(0, score - 3 * i)) for i in range(5)]
    row = " | ".join(map(str, [*values, score, level]))
    assessment = ASSESSMENT.replace("1 | 1 | 1 | 0 | 1 | 4 | L2", row).replace("L2 常规", f"{level} {tier}")
    assessment = assessment.replace("GPT-6.1 Terra", model)
    (change / "implementation.md").write_text(PLAN.replace(ASSESSMENT, assessment, 1))
    assert validate_change(change) == []


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("| 1 | 1 | 1 | 0 | 1 |", "| -1 | 1 | 1 | 0 | 1 |", "上下文范围"),
        ("| 1 | 1 | 1 | 0 | 1 |", "| 1 | 4 | 1 | 0 | 1 |", "实现不确定性"),
        ("| 1 | 1 | 1 | 0 | 1 |", "| 1 | 1 | 1.5 | 0 | 1 |", "推理难度"),
        ("| 1 | 1 | 1 | 0 | 1 |", "| 1 | 1 | 1 |  | 1 |", "依赖复杂度"),
        ("| 1 | 1 | 1 | 0 | 1 |", "| 1 | 1 | 1 | 0 | A |", "验证难度"),
        ("| 4 | L2 |", "| 3 | L1 |", "总分应为 4"),
        ("| 4 | L2 |", "| 4 | L3 |", "复杂度等级应为 L2"),
        ("Model Tier: L2 常规", "Model Tier: L3 高能力", "Model Tier 应为 L2 常规"),
        ("Model Tier: L2 常规", "Model Tier: L2 旗舰", "Model Tier 应为 L2 常规"),
        ("Model Tier: L2 常规", "Model Tier: <!-- L2 -->", "须填写唯一的 Model Tier"),
        ("Model Tier: L2 常规", "", "须填写唯一的 Model Tier"),
        ("Model Tier: L2 常规", "Model Tier: L2\n- Model Tier: L2", "须填写唯一的 Model Tier"),
        ("| 4 | L2 |", "|  | L2 |", "总分应为 4"),
        ("| 4 | L2 |", "| 4 | |", "复杂度等级应为 L2"),
        ("推理难度", "其他维度", "五维评分"),
        ("GPT-6.1 Terra", "GPT-6.3 Astra", "L2 的 OpenAI 推荐模型"),
        ("GPT-6.1 Terra", "", "L2 的 OpenAI 推荐模型"),
        ("OpenAI 推荐模型", "其他模型", "OpenAI 推荐模型"),
        ("GPT-6.1 Terra", "GPT-6.1 Terra、GPT-6 Luna", "L2 的 OpenAI 推荐模型"),
        (ASSESSMENT, "", "唯一的 Complexity Assessment"),
        (ASSESSMENT, ASSESSMENT + "\n" + ASSESSMENT, "唯一的 Complexity Assessment"),
    ],
)
def test_invalid_assessment_is_scoped_to_unit(change, old, new, message):
    (change / "implementation.md").write_text(PLAN.replace(old, new, 1))
    errors = validate_change(change)
    assert any("任务 1.1" in error and message in error for error in errors)
    assert all("任务 1.2" not in error for error in errors)


def test_existing_work_session_model(change):
    plan = PLAN.replace("1 | 1 | 1 | 0 | 1 | 4 | L2", "2 | 2 | 1 | 1 | 1 | 7 | L3")
    plan = plan.replace("L2 常规", "L3 高能力").replace("GPT-6.1 Terra", "GPT‑6.2 Sol Work")
    (change / "implementation.md").write_text(plan)
    assert validate_change(change) == []


def test_project_config_controls_routing(change):
    config = change.parents[1] / "config.yaml"
    config.write_text(
        config.read_text().replace("max_score: 3", "max_score: 4").replace("min_score: 4", "min_score: 5")
    )
    with pytest.raises(ValueError, match="--sync-rules"):
        load_routes(config)
    load_routes(config, sync=True)
    errors = validate_change(change)
    assert any("复杂度等级应为 L1" in error for error in errors)
    assert any("Model Tier 应为 L1 轻量" in error for error in errors)


def test_placeholders_in_real_templates_do_not_count(change):
    templates = ROOT / "openspec/schemas/plan-then-tasks/templates"
    for name in ("implementation.md", "tasks.md", "design.md"):
        (change / name).write_text((templates / name).read_text())
    errors = validate_change(change)
    for name in ("implementation.md", "tasks.md", "design.md"):
        assert any(name in error for error in errors)


def test_same_comment_is_not_acceptance(change):
    for name in ("implementation.md", "tasks.md"):
        path = change / name
        path.write_text(path.read_text().replace("非法输入返回 400", "<!-- 验收条件 -->"))
    errors = validate_change(change)
    for name in ("implementation.md", "tasks.md"):
        assert any(name in error and "1.1" in error and "验收条件" in error for error in errors)


def test_complete_plan(change):
    assert validate_change(change) == []


@pytest.fixture
def task_change(change):
    schemas = change.parents[1] / "schemas"
    shutil.copytree(ROOT / "openspec/schemas/tasks-then-plan", schemas / "tasks-then-plan")
    (change / ".openspec.yaml").write_text("schema: tasks-then-plan\nskip_specs: true\n")
    (change / "implementation.md").unlink()
    (change / "design.md").write_text(
        DESIGN
        + """
## Global Design Review

- Coverage: 1.1 验证非法输入，1.2 验证有效查询结果
- Contracts: 1.2 使用 1.1 校验后的参数
- Scheduling: 1.1 和 1.2 都写 query.py，按依赖串行
- Verdict: 通过
"""
    )
    tasks = change / "tasks.md"
    tasks.write_text(TASKS.replace("校验；", "校验；前置：无；").replace("查询；", "查询；前置：1.1；"))
    plans = change / "implementations"
    plans.mkdir()
    first, second = PLAN.replace("### Target Files", "- Read: query.py 的查询入口\n\n### Target Files").split("## 1.2")
    first = first.replace("- Read:", "- Inputs: 原始查询请求\n- Read:")
    second = second.replace("- Read:", "- Inputs: 1.1 校验后的参数\n- Read:")
    (plans / "T1.1.md").write_text(first)
    second = second.replace("Depends on: 无", "Depends on: 1.1")
    (plans / "T1.2.md").write_text("# Implementation Plan\n\n## 1.2" + second)
    return change


def test_tasks_then_plan_requires_one_matching_plan_per_task(task_change):
    change = task_change
    plans = change / "implementations"
    query = plans / "T1.2.md"
    original = query.read_text()
    query.unlink()
    assert any("T1.2.md" in error for error in validate_change(change))
    query.write_text(original.replace("Depends on: 1.1", "Depends on: 无"))
    assert any("前置编号" in error for error in validate_change(change))
    query.write_text(original)
    assert validate_change(change) == []
    query.rename(plans / "T1.3.md")
    assert any("文件名" in error for error in validate_change(change))


@pytest.mark.parametrize(
    ("file", "old", "replacement", "error"),
    [
        ("design.md", "## Global Design Review", "## Notes", "Global Design Review"),
        ("design.md", "Coverage:", "Notes:", "Coverage"),
        ("design.md", "1.2 使用 1.1 校验后的参数", "<!-- 接口 -->", "Contracts"),
        ("design.md", "Scheduling:", "Notes:", "Scheduling"),
        ("design.md", "Verdict: 通过", "Verdict: 待修订", "全局设计审查尚未通过"),
        ("implementations/T1.2.md", "1.1 校验后的参数", "<!-- 输入 -->", "Inputs"),
        ("implementations/T1.2.md", "Read:", "Notes:", "Read"),
    ],
)
def test_tasks_then_plan_review_and_handoff(task_change, file, old, replacement, error):
    path = task_change / file
    path.write_text(path.read_text().replace(old, replacement))
    assert any(error in message for message in validate_change(task_change))


@pytest.mark.parametrize(
    ("view", "title", "reason"),
    [
        ("类图", "Class Diagram", "职责、接口与依赖均未变化"),
        ("序列图", "Sequence Diagram", "调用和消息契约均未变化"),
        ("活动图", "Activity Diagram", "控制流未变化"),
    ],
)
def test_missing_view_requires_individual_reason(change, view, title, reason):
    path = change / "design.md"
    missing = DESIGN.replace(f"### {title}", "### Other")
    path.write_text(missing)
    assert any(view in error for error in validate_change(change))
    omitted = missing.replace(f"绘制 | {title}", f"省略 | 变更：仅修改文案；核对：query.py；依据：{reason}")
    path.write_text(omitted)
    assert validate_change(change) == []
    path.write_text(omitted.replace(reason, "不适用"))
    assert any(view in error and "省略依据" in error for error in validate_change(change))


def test_link_requires_matching_anchor_and_diagram(change):
    target = change / "../other/design.md"
    target.parent.mkdir()
    target.write_text(DESIGN)
    path = change / "design.md"
    linked = DESIGN.replace("绘制 | Class Diagram", "绘制 | [结构](../other/design.md#class-diagram) 查询服务")
    path.write_text(linked.replace("~~~mermaid\nclassDiagram\nclass Query\n~~~", ""))
    assert validate_change(change) == []
    target.write_text(DESIGN.replace("class Query", ""))
    assert any("类图" in error for error in validate_change(change))
    target.write_text(DESIGN)
    path.write_text(linked.replace("#class-diagram", "#sequence-diagram"))
    assert any("类图" in error for error in validate_change(change))


def test_plantuml_and_commented_examples(change):
    try:
        plantuml_command()
    except ValueError:
        pytest.skip("PlantUML unavailable")
    path = change / "design.md"
    plant = DESIGN.replace("mermaid\nclassDiagram\nclass Query", "plantuml\n@startuml\nclass Query\n@enduml")
    path.write_text(plant)
    assert validate_change(change) == []
    path.write_text(plant.replace("class Query", "class Query\ninvalid text"))
    errors = validate_change(change)
    assert any("类图" in error for error in errors)
    assert any("PlantUML 语法错误" in error for error in errors)
    path.write_text(plant.replace("~~~plantuml", "<!--\n~~~plantuml").replace("@enduml\n~~~", "@enduml\n~~~\n-->"))
    assert any("类图" in error for error in validate_change(change))


@pytest.mark.parametrize(
    ("file", "old", "new", "message"),
    [
        ("tasks.md", "1.2 查询", "1.1 查询", "编号 1.1 重复"),
        ("implementation.md", "1.2 查询", "1.1 查询", "编号 1.1 重复"),
        ("tasks.md", "1.2 查询", "2.2 查询", "缺少任务 1.2"),
        ("implementation.md", "1.2 查询", "2.2 查询", "缺少任务 1.2"),
        ("tasks.md", "1.2 查询", "查询", "X.Y"),
        ("tasks.md", "返回 400", "返回 403", "1.1 验收条件不一致"),
        ("implementation.md", "返回 400", "返回 403", "1.1 验收条件不一致"),
        ("tasks.md", "；验收条件：非法输入返回 400", "", "1.1 缺少验收条件"),
        ("implementation.md", "验收条件：非法输入返回 400", "检查返回码", "1.1 缺少验收条件"),
        ("implementation.md", "### Verification", "### Objective", "1.1 缺少验收条件"),
        ("design.md", "类图 | 结构", "组件图 | 结构", "缺少类图"),
        ("design.md", "class Query", "", "类图缺少对应图"),
        ("design.md", "class Query", "%% class Query", "类图缺少对应图"),
        ("design.md", "绘制 | Class Diagram", "绘制 | [图](missing.md)", "类图缺少对应图"),
        ("design.md", "绘制 | Class Diagram", "省略 | 变更：文案；核对：<!-- 路径 -->；依据：职责未变", "类图省略依据"),
        ("design.md", "绘制 | Class Diagram", "省略 | 仅改文案", "类图省略依据"),
    ],
)
def test_invalid_artifacts(change, file, old, new, message):
    path = change / file
    path.write_text(path.read_text().replace(old, new, 1))
    assert any(message in error for error in validate_change(change))


def test_cli_filters_legacy_changes_and_reports_failure(change):
    for name in ("legacy", "archive"):
        (change.parent / name).mkdir()
    (change.parent / "legacy/.openspec.yaml").write_text("schema: spec-driven\n")

    def run(*args):
        return subprocess.run(
            [sys.executable, ROOT / "scripts/validate_agent_driven.py", *args],
            cwd=change.parents[2],
            capture_output=True,
            text=True,
        )

    result = run("--all")
    assert result.returncode == 0
    assert "1 个变更" in result.stdout
    (change / "implementation.md").unlink()
    result = run("--change", "sample")
    assert result.returncode == 1
    assert "implementation" in result.stderr
    assert run("--change", "unknown").returncode == 1


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        ("1.1", "无", "自依赖"),
        ("2.9", "无", "依赖不存在的任务 2.9"),
        ("1.2", "1.1", "循环依赖"),
        ("1.2", "无", "尚未完成"),
        ("1.2", "无", "须排在前置任务 1.2 之后"),
        ("无", "1.1, 1.1", "不重复"),
        ("无", "unknown", "X.Y"),
    ],
)
def test_invalid_dependencies(change, first, second, message):
    plan = PLAN.replace("Depends on: 无", f"Depends on: {second}")
    plan = plan.replace(f"Depends on: {second}", f"Depends on: {first}", 1)
    (change / "implementation.md").write_text(plan)
    assert any(message in error for error in validate_change(change))


def test_dependency_order_in_tasks(change):
    (change / "implementation.md").write_text(
        PLAN.replace(
            "## 1.2 查询\n\n" + DETAILS, "## 1.2 查询\n\n" + DETAILS.replace("Depends on: 无", "Depends on: 1.1")
        )
    )
    assert validate_change(change) == []
    tasks = TASKS.splitlines()
    tasks[4], tasks[5] = tasks[5], tasks[4]
    (change / "tasks.md").write_text("\n".join(tasks))
    assert any("tasks.md" in error and "前置任务" in error for error in validate_change(change))


@pytest.mark.parametrize(
    ("old", "replacement", "message"),
    [
        ("实现查询行为", "<!-- 目标 -->", "Objective"),
        ("Spec: 查询契约", "Spec: ", "Spec"),
        ("Design: 查询设计", "Design: ", "Design"),
        ("Depends on: 无", "", "Depends on"),
        ("- query.py", "", "Target Files"),
        ("复用查询方法", "", "Implementation Strategy"),
        ("### Constraints", "### Other", "Constraints"),
        ("- 验证方法：运行 pytest", "", "验证方法"),
        ("- Risk: 低", "- Risk: 未知", "Risk"),
        ("- Uncertainty: 低", "", "Uncertainty"),
        ("- 评分依据: 单模块，已有实现，常规逻辑，无依赖，单元测试", "", "评分依据"),
        ("- 推荐理由: 常规参数检查与查询", "", "推荐理由"),
    ],
)
def test_required_plan_fields(change, old, replacement, message):
    (change / "implementation.md").write_text(PLAN.replace(old, replacement, 1))
    assert any("任务 1.1" in error and message in error for error in validate_change(change))


@pytest.mark.parametrize("name", ["proposal", "specs"])
def test_missing_prerequisite_blocks_project_validation(change, name):
    if name == "proposal":
        (change / "proposal.md").unlink()
    else:
        (change / ".openspec.yaml").write_text("schema: plan-then-tasks\n")
    assert any("缺少工件" in error and name in error for error in validate_change(change))


def test_openspec_task_parser_includes_examples_and_continuations(change):
    path = change / "tasks.md"
    path.write_text(TASKS + "\n~~~md\n- [ ] 9.9 示例任务\n~~~\n")
    assert any("9.9" in error for error in validate_change(change))
    path.write_text(TASKS.replace("返回一条记录", "返回一条记录\n  同时要求返回 404"))
    assert any("验收条件不一致" in error for error in validate_change(change))


def test_mermaid_front_matter_and_activation(change):
    path = change / "design.md"
    path.write_text(
        DESIGN.replace("classDiagram", "---\ntitle: Query\n---\nclassDiagram").replace(
            "Client->>Query: 请求", "Client->>+Query: 请求\nQuery-->>-Client: 响应"
        )
    )
    assert validate_change(change) == []
    path.write_text(DESIGN.replace("class Query", "class Query\nQuery -->"))
    errors = validate_change(change)
    assert any("类图" in error for error in errors)
    assert any("Mermaid 语法错误" in error and "design.md:" in error for error in errors)


def test_omission_placeholders_rejected(change):
    doc = DESIGN.split("### Class Diagram")[0]
    for title in ("Class Diagram", "Sequence Diagram", "Activity Diagram"):
        doc = doc.replace(
            f"绘制 | {title}", "省略 | 变更：具体事实；核对：代码或契约位置；依据：满足该图例外条件的理由"
        )
    (change / "design.md").write_text(doc)
    assert sum("省略依据" in error for error in validate_change(change)) == 3


@pytest.mark.parametrize("bad", ["min_score: 5", "min_score: 3", "min_score: true"])
def test_invalid_policy_ranges(change, bad):
    config = change.parents[1] / "config.yaml"
    config.write_text(config.read_text().replace("min_score: 4", bad))
    with pytest.raises(ValueError, match="区间"):
        load_routes(config)
