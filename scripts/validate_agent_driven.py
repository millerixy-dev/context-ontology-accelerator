"""Validate plan-then-tasks and tasks-then-plan planning artifacts before implementation or archive."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

import yaml
from markdown_it import MarkdownIt
from markdown_it.token import Token

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {"plan-then-tasks", "tasks-then-plan"}
MARKDOWN = MarkdownIt("commonmark").enable("table")
DIMENSIONS = ("上下文范围", "实现不确定性", "推理难度", "依赖复杂度", "验证难度")

TIER = re.compile(r"(?:-\s*)?Model Tier\s*[:：]\s*(.*)", re.IGNORECASE)
VIEWS = {"类图": "Class Diagram", "序列图": "Sequence Diagram", "活动图": "Activity Diagram"}
UNIT = re.compile(r"(\d+\.\d+)\s+(.+)")
CHECKBOX = re.compile(r"^\s*(?:[-+*]|\d{1,9}[.)])\s*\[\s*[^\]\s]?\s*\](?![([])\s*(.*)")
ACCEPTANCE = re.compile(r"验收条件\s*[:：]\s*(.+)")
OMISSION = re.compile(r"变更[:：]\s*(.+?)[；;]\s*核对[:：]\s*(.+?)[；;]\s*依据[:：]\s*(.+)")
PLACEHOLDERS = {"", "-", "无", "不适用", "略", "待补充", "待定", "同上", "n/a", "todo", "tbd"}


def filled(text: str) -> bool:
    visible = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).strip()
    return visible.lower() not in PLACEHOLDERS and visible not in {
        "具体事实",
        "代码或契约位置",
        "满足该图例外条件的理由",
        "具体通过条件",
        "工程目标",
    }


def parse(path: Path) -> list[Token]:
    return MARKDOWN.parse(path.read_text(encoding="utf-8"))


def heading_id(title: str) -> str:
    return re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", title.lower())).strip("-")


@lru_cache(maxsize=32)
def mermaid_types(sources: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    result = subprocess.run(
        ["node", ROOT / "scripts/parse_agent_diagrams.mjs"],
        input=json.dumps(sources),
        text=True,
        capture_output=True,
        timeout=30,
    )
    if result.returncode:
        raise ValueError(f"Mermaid 解析器运行失败 {result.stderr}")
    return tuple((item.get("diagramType", ""), item.get("error", "")) for item in json.loads(result.stdout))


def plantuml_command() -> list[str]:
    if shutil.which("plantuml"):
        return ["plantuml"]
    jar = Path(
        os.environ.get(
            "PLANTUML_JAR",
            Path.home() / ".m2/repository/net/sourceforge/plantuml/plantuml/1.2025.4/plantuml-1.2025.4.jar",
        )
    )
    if not jar.is_file():
        raise ValueError("PlantUML 语法检查需要 plantuml 或 PLANTUML_JAR，亦可用 Maven 安装 PlantUML 1.2025.4")
    java = Path(os.environ["JAVA_HOME"]) / "bin/java" if "JAVA_HOME" in os.environ else "java"
    if java == "java" and shutil.which("mise"):
        installed = subprocess.run(["mise", "which", "java"], cwd=ROOT, text=True, capture_output=True, timeout=10)
        if installed.returncode == 0:
            java = installed.stdout.strip()
    return [str(java), "-jar", str(jar)]


def plantuml_type(source: str) -> str:
    result = subprocess.run(
        [*plantuml_command(), "-syntax"],
        input=source,
        text=True,
        capture_output=True,
        timeout=30,
        env={**os.environ, "PLANTUML_SECURITY_PROFILE": "SANDBOX"},
    )
    if result.returncode or not result.stdout or result.stdout.startswith("ERROR"):
        return ""
    return result.stdout.splitlines()[0].lower()


def diagrams(path: Path, tokens: list[Token], errors: list[str]) -> set[tuple[str, str]]:
    """Validate syntax with the diagram parsers and associate each type with its heading."""
    found = set()
    anchor = ""
    mermaid = []
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            anchor = heading_id(tokens[index + 1].content)
        if token.type != "fence":
            continue
        language = token.info.strip().lower()
        body = token.content.strip()
        if language == "mermaid":
            mermaid.append((anchor, body, token.map[0] + 1))
        elif language in {"plantuml", "puml"} and body.startswith("@startuml") and body.endswith("@enduml"):
            diagram_type = plantuml_type(body)
            view = {"class": "类图", "sequence": "序列图", "activity": "活动图"}.get(diagram_type)
            if view:
                found.add((view, anchor))
            elif not diagram_type:
                errors.append(f"{path}:{token.map[0] + 1} PlantUML 语法错误")
    if mermaid:
        types = mermaid_types(tuple(body for _, body, _ in mermaid))
        for (anchor, body, line), (kind, error) in zip(mermaid, types, strict=True):
            if error:
                errors.append(f"{path}:{line} Mermaid 语法错误 {error}")
                continue
            visible = re.sub(r"(?m)^\s*%%.*$", "", body)
            if kind in {"class", "classDiagram"}:
                found.add(("类图", anchor))
            elif kind == "sequence" and re.search(r"-+(?:>>?|x|\))", visible):
                found.add(("序列图", anchor))
            elif kind in {"flowchart", "flowchart-v2"} and re.search(r"-->|==>|-\.->", visible):
                found.add(("活动图", anchor))
    return found


def has_diagram(path: Path, view: str, detail: str, local: set[tuple[str, str]], errors: list[str]) -> bool:
    link = re.search(r"\[[^\]]+\]\(([^)#]*)#([^)]+)\)", detail)
    if not link:
        if "](" in detail:
            return False
        return (view, heading_id(VIEWS[view])) in local or (view, heading_id(view)) in local
    filename, anchor = map(unquote, link.groups())
    if not filename:
        return (view, anchor) in local
    target = (path.parent / filename).resolve()
    if target.suffix != ".md" or not target.is_relative_to(path.parents[2]) or not target.is_file():
        return False
    return (view, anchor) in diagrams(target, parse(target), errors)


def row_cells(tokens: list[Token], index: int) -> list[str]:
    cells = []
    for token in tokens[index + 1 :]:
        if token.type == "tr_close":
            break
        if token.type == "inline":
            cells.append(token.content.strip())
    return cells


def validate_design(path: Path, errors: list[str], *, require_review: bool = False) -> None:
    tokens = parse(path)
    if require_review:
        reviews = sections(tokens, heading="h2").get("Global Design Review", [])
        if len(reviews) != 1:
            errors.append(f"{path} 须包含唯一的 Global Design Review 章节")
        else:
            for label in ("Coverage", "Contracts", "Scheduling"):
                field(reviews[0], label, str(path), errors)
            if field(reviews[0], "Verdict", str(path), errors) != "通过":
                errors.append(f"{path} 全局设计审查尚未通过")
    local = diagrams(path, tokens, errors)
    rows: dict[str, tuple[int, list[str]]] = {}
    in_uml = False
    for index, token in enumerate(tokens):
        if token.type == "heading_open" and token.tag == "h2":
            in_uml = tokens[index + 1].content.strip() == "UML"
        if not in_uml or token.type != "tr_open" or not token.map:
            continue
        cells = row_cells(tokens, index)
        if not cells or cells[0] not in VIEWS:
            continue
        view = cells[0]
        if view in rows:
            errors.append(f"{path}:{token.map[0] + 1} {view}重复填写")
        rows[view] = token.map[0] + 1, cells

    for view in VIEWS:
        if view not in rows:
            errors.append(f"{path} UML 选择表缺少{view}")
            continue
        line, cells = rows[view]
        location = f"{path}:{line} {view}"
        if len(cells) != 4 or cells[2] not in {"绘制", "省略"}:
            errors.append(f"{location}须明确选择绘制或省略")
            continue
        detail = cells[3]
        if cells[2] == "绘制":
            if not filled(detail) or not has_diagram(path, view, detail, local, errors):
                errors.append(f"{location}缺少对应图，或图的链接、章节、类型不匹配")
        else:
            reason = OMISSION.fullmatch(detail)
            if not reason or not all(map(filled, reason.groups())):
                errors.append(f"{location}省略依据须逐项填写变更、核对位置和依据")


class Route(NamedTuple):
    level: str
    tier: str
    models: tuple[str, ...]


def load_routes(config: Path, *, sync: bool = False) -> dict[int, Route]:
    """Use structured policy as the source for both validation and OpenSpec instructions."""
    text = config.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("complexity"), dict):
        raise ValueError(f"{config} 缺少 complexity 配置")
    levels = data["complexity"].get("levels", {})
    if not isinstance(levels, dict) or set(levels) != {"L1", "L2", "L3", "L4"}:
        raise ValueError(f"{config} complexity.levels 必须包含 L1–L4")
    routes: dict[int, Route] = {}
    guidance = []
    for level in sorted(levels):
        entry = levels[level]
        if not isinstance(entry, dict) or not isinstance(entry.get("models"), dict):
            raise ValueError(f"{config} {level} 路由配置格式错误")
        start, end = entry.get("min_score"), entry.get("max_score")
        if type(start) is not int or type(end) is not int or start != len(routes) or not start <= end <= 15:
            raise ValueError(f"{config} {level} 分数区间必须连续覆盖 0–15 分")
        tier = entry.get("tier")
        models = entry.get("models", {})
        openai, other = models.get("openai"), models.get("other")
        if not isinstance(tier, str) or not tier.strip():
            raise ValueError(f"{config} {level} 缺少档位")
        for names in (openai, other):
            if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
                raise ValueError(f"{config} {level} 模型名单须为非空字符串列表")
        route = Route(level, tier, tuple(openai))
        for score in range(start, end + 1):
            routes[score] = route
        guidance.append(f"{level} {start}-{end} 分：{tier}（{'、'.join(other)}） OpenAI：{'、'.join(openai)}")
    if len(routes) != 16:
        raise ValueError(f"{config} 模型路由必须连续覆盖 0–15 分")
    if sync:
        before, marker, rest = text.partition("      # BEGIN generated complexity rules\n")
        _, closing, after = rest.partition("      # END generated complexity rules\n")
        if not marker or not closing:
            raise ValueError(f"{config} 缺少生成规则的边界标记")
        content = before + marker + "".join(f"      {line}\n" for line in guidance) + closing + after
        if content != text:
            config.write_text(content, encoding="utf-8")
    elif not any("\n".join(guidance) in rule for rule in data.get("rules", {}).get("implementation", [])):
        raise ValueError(f"{config} 路由指令与策略不一致，请运行 --sync-rules")
    return routes


def validate_assessment(tokens: list[Token], location: str, routes: dict[int, Route], errors: list[str]) -> None:
    rows = [row_cells(tokens, i) for i, token in enumerate(tokens) if token.type == "tr_open"]
    tiers = [match[1].strip() for t in tokens if t.type == "inline" and (match := TIER.fullmatch(t.content.strip()))]
    missing_tier = len(tiers) != 1 or not filled(tiers[0])
    if missing_tier:
        errors.append(f"{location} 须填写唯一的 Model Tier 推荐模型档位")
    columns = [*DIMENSIONS, "总分", "等级", "OpenAI 推荐模型"]
    if len(rows) != 2 or rows[0] != columns or len(rows[1]) != len(columns):
        errors.append(f"{location} Complexity Assessment 须包含五维评分、总分、等级、OpenAI 推荐模型及唯一数据行")
        return

    scores = []
    for name, value in zip(DIMENSIONS, rows[1][:5], strict=True):
        if not re.fullmatch(r"[0-3]", value):
            errors.append(f"{location} {name}须为 0–3 的整数，实际为 {value!r}")
        else:
            scores.append(int(value))
    if len(scores) != len(DIMENSIONS):
        return

    total = sum(scores)
    reported, grade, model = rows[1][-3:]
    if reported != str(total):
        errors.append(f"{location} 总分应为 {total}，实际为 {reported!r}")
    level, tier, models = routes[total]
    if grade not in {level, f"{level} {tier}"}:
        errors.append(f"{location} 复杂度等级应为 {level}，实际为 {grade!r}")
    model = re.sub(r"[‑–—]", "-", model)
    if model not in models:
        errors.append(f"{location} {level} 的 OpenAI 推荐模型应为 {'、'.join(models)}，实际为 {model!r}")
    if not missing_tier and tiers[0] not in {level, tier, f"{level} {tier}"}:
        errors.append(f"{location} Model Tier 应为 {level} {tier}，实际为 {tiers[0]!r}")


def sections(tokens: list[Token], *, heading: str = "h3") -> dict[str, list[list[Token]]]:
    headings = [i for i, t in enumerate(tokens) if t.type == "heading_open" and t.tag == heading]
    result: dict[str, list[list[Token]]] = {}
    for start, end in zip(headings, headings[1:] + [len(tokens)], strict=True):
        title = tokens[start + 1].content.strip()
        result.setdefault(title, []).append(tokens[start + 3 : end])
    return result


def field(tokens: list[Token], label: str, location: str, errors: list[str]) -> str:
    pattern = re.compile(rf"{re.escape(label)}\s*[:：]\s*(.*)")
    values = [
        match[1].strip() for t in tokens if t.type == "inline" and (match := pattern.fullmatch(t.content.strip()))
    ]
    if len(values) == 1 and label == "Depends on" and values[0] == "无":
        return "无"
    if len(values) != 1 or not filled(values[0]):
        errors.append(f"{location} 须填写唯一的 {label}")
        return ""
    return values[0]


def collect_plan(
    path: Path, errors: list[str], routes: dict[int, Route], *, per_task: bool = False
) -> tuple[dict[str, str], dict[str, list[str]]]:
    tokens = parse(path)
    units = [i for i, t in enumerate(tokens) if t.type == "heading_open" and t.tag == "h2"]
    criteria = {}
    dependencies = {}
    required = (
        "Objective",
        "References",
        "Target Files",
        "Implementation Strategy",
        "Constraints",
        "Verification",
        "Complexity Assessment",
    )
    for start, end in zip(units, units[1:] + [len(tokens)], strict=True):
        location = f"{path}:{tokens[start].map[0] + 1}"
        match = UNIT.fullmatch(tokens[start + 1].content.strip())
        if not match or not filled(match[2]):
            errors.append(f"{location}实现单元标题须为 ## X.Y 目标")
            continue
        number = match[1]
        location += f" 任务 {number}"
        if number in criteria:
            errors.append(f"{location} 任务编号 {number} 重复")
            continue
        parts = sections(tokens[start + 3 : end])
        content = {}
        for title in required:
            group = parts.get(title, [])
            if len(group) != 1:
                errors.append(f"{location} 须包含唯一的 {title} 章节")
                continue
            content[title] = group[0]
            if title == "Constraints" and any(t.content.strip() == "无" for t in group[0]):
                continue
            if not any(filled(t.content) for t in group[0] if t.type in {"inline", "fence", "code_block"}):
                errors.append(f"{location} {title} 内容为空")
        refs = content.get("References", [])
        for label in ("Spec", "Design"):
            field(refs, label, location, errors)
        if per_task:
            for label in ("Inputs", "Read"):
                field(refs, label, location, errors)
        depends = field(refs, "Depends on", location, errors)
        items = [] if depends in {"", "无"} else re.split(r"\s*[,，]\s*", depends)
        if any(not re.fullmatch(r"\d+\.\d+", item) for item in items) or len(set(items)) != len(items):
            errors.append(f"{location} Depends on 须列出不重复的 X.Y 编号或填写无")
        dependencies[number] = items
        verify = content.get("Verification", [])
        field(verify, "验证方法", location, errors)
        criteria[number] = " ".join(field(verify, "验收条件", location, errors).split())
        if not criteria[number]:
            errors.append(f"{location} 缺少验收条件")
        if "Complexity Assessment" in content:
            assessment = content["Complexity Assessment"]
            validate_assessment(assessment, location, routes, errors)
            for label in ("Risk", "Uncertainty"):
                value = field(assessment, label, location, errors)
                if value and value not in {"低", "中", "高"}:
                    errors.append(f"{location} {label} 须为低、中或高")
            for label in ("评分依据", "推荐理由"):
                field(assessment, label, location, errors)
    if not criteria:
        errors.append(f"{path}缺少任务编号")
    return criteria, dependencies


def apply_instructions(change: Path) -> dict:
    """OpenSpec owns checkbox parsing, continuation lines and completion state."""
    result = subprocess.run(
        [ROOT / "node_modules/.bin/openspec", "instructions", "apply", "--change", change.name, "--json"],
        cwd=change.parents[2],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "OPENSPEC_TELEMETRY": "0"},
    )
    if result.returncode:
        raise ValueError(f"{change} OpenSpec apply 读取失败：{result.stderr or result.stdout}")
    data = json.loads(result.stdout)
    if data.get("schemaName") not in SCHEMAS or data.get("state") not in {"ready", "all_done", "blocked"}:
        raise ValueError(f"{change} OpenSpec 返回了无效的实施状态")
    return data


def collect_tasks(path: Path, data: dict, errors: list[str]) -> tuple[dict[str, str], set[str], dict[str, list[str]]]:
    tasks = {}
    done = set()
    dependencies = {}
    if len(data["tasks"]) != data["progress"]["total"]:
        errors.append(f"{path} OpenSpec 发现空白任务，请补齐任务描述")
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    list_lines = {t.map[0] + 1 for t in MARKDOWN.parse(source) if t.type == "list_item_open" and t.map}
    for task in data["tasks"]:
        line = task["line"]
        location = f"{path}:{line}"
        if Path(task["sourcePath"]).resolve() != path.resolve() or not 1 <= line <= len(lines):
            errors.append(f"{location} OpenSpec 任务来源无效")
            continue
        if line not in list_lines:
            errors.append(f"{location} OpenSpec 识别到列表之外的复选框，请移除示例或注释中的任务")
        match = UNIT.fullmatch(task["description"])
        if not match:
            errors.append(f"{location}任务须使用 X.Y 编号和目标")
            continue
        number, description = match.groups()
        if number in tasks:
            errors.append(f"{location}任务编号 {number} 重复")
            continue
        objective, separator, criterion = description.partition("；验收条件")
        if data["schemaName"] == "tasks-then-plan":
            objective, marker, depends = objective.partition("；前置：")
            if not marker or not depends.strip():
                errors.append(f"{location}任务 {number} 缺少前置编号或无")
            dependencies[number] = [] if depends.strip() == "无" else re.split(r"\s*[,，]\s*", depends.strip())
        if not filled(objective):
            errors.append(f"{location}任务 {number} 缺少目标")
        condition = ACCEPTANCE.fullmatch("验收条件" + criterion) if separator else None
        tasks[number] = " ".join(condition[1].split()) if condition and filled(condition[1]) else ""
        if not tasks[number]:
            errors.append(f"{location}任务 {number} 缺少验收条件")
        if task["done"]:
            done.add(number)
    if not tasks:
        errors.append(f"{path}缺少任务编号")
    return tasks, done, dependencies


def validate_dependencies(
    path: Path, graph: dict[str, list[str]], tasks: dict[str, str], done: set[str], errors: list[str]
) -> None:
    plan_order = {unit: i for i, unit in enumerate(graph)}
    task_order = {unit: i for i, unit in enumerate(tasks)}
    for unit, dependencies in graph.items():
        for dep in dependencies:
            if dep == unit:
                errors.append(f"{path} 任务 {unit} 自依赖")
            elif dep not in graph:
                errors.append(f"{path} 任务 {unit} 依赖不存在的任务 {dep}")
            else:
                if path.is_file() and plan_order[dep] > plan_order[unit]:
                    errors.append(f"{path} 任务 {unit} 须排在前置任务 {dep} 之后")
                if dep in task_order and unit in task_order and task_order[dep] > task_order[unit]:
                    errors.append(f"tasks.md 任务 {unit} 须排在前置任务 {dep} 之后")
                if unit in done and dep not in done:
                    errors.append(f"tasks.md 已完成任务 {unit} 的前置任务 {dep} 尚未完成")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as error:
        errors.append(f"{path} 循环依赖 {' → '.join(error.args[1])}")


def validate_change(change: Path) -> list[str]:
    errors: list[str] = []
    design, tasks = change / "design.md", change / "tasks.md"
    data = apply_instructions(change)
    if data["state"] == "blocked":
        for artifact in data.get("missingArtifacts", []):
            errors.append(f"{change} 缺少工件 {artifact}")
        errors.append(f"{change} OpenSpec 阻止实施，缺少工件或任务不可用 {data['instruction']}")
    per_task = data["schemaName"] == "tasks-then-plan"
    if design.is_file():
        validate_design(design, errors, require_review=per_task)
    actual, done, dependencies = collect_tasks(tasks, data, errors) if tasks.is_file() else ({}, set(), {})
    plan = change / ("implementations" if per_task else "implementation.md")
    paths = sorted(plan.glob("T*.md")) if per_task else [plan]
    routes = load_routes(change.parents[1] / "config.yaml")
    expected = {}
    graph = {}
    for path in paths:
        if not path.is_file():
            continue
        criteria, units = collect_plan(path, errors, routes, per_task=per_task)
        if per_task and list(units) != [path.stem[1:]]:
            errors.append(f"{path} 须仅包含与文件名对应的任务")
        expected.update(criteria)
        graph.update(units)
    validate_dependencies(plan, graph, actual, done, errors)
    for number in sorted(expected.keys() | actual.keys()):
        source = plan / f"T{number}.md" if per_task else plan
        if number not in actual:
            errors.append(f"{tasks} 缺少任务 {number}")
            continue
        if number not in expected:
            errors.append(f"{source} 缺少任务 {number}")
            continue
        if number in dependencies and dependencies[number] != graph[number]:
            errors.append(f"{tasks} 任务 {number} 前置编号与 {source} 不一致")
        if expected[number] and actual[number] and expected[number] != actual[number]:
            errors.append(
                f"{tasks} 任务 {number} 验收条件不一致，{source.name} 为 {expected[number]!r}"
                f"，tasks.md 为 {actual[number]!r}"
            )
    return errors


def schema(path: Path) -> str | None:
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("schema"), str) or not data["schema"].strip():
        raise ValueError(f"{path} 缺少有效 schema")
    return data["schema"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--change", help="OpenSpec change name")
    target.add_argument("--all", action="store_true", help="Check active changes using either project schema")
    target.add_argument("--sync-rules", action="store_true", help="Regenerate OpenSpec routing guidance")
    args = parser.parse_args()
    root = Path.cwd() / "openspec"
    if args.sync_rules:
        load_routes(root / "config.yaml", sync=True)
        return 0
    changes = root / "changes"
    if args.all:
        load_routes(root / "config.yaml")
    if args.change and (Path(args.change).name != args.change or args.change in {".", "..", "archive"}):
        parser.error("无效的变更名称")
    candidates = [changes / args.change] if args.change else sorted(changes.iterdir())
    default = schema(root / "config.yaml") or "spec-driven"
    errors = []
    checked = 0
    for change in candidates:
        if not change.is_dir() or change.name == "archive" or change.name.startswith("."):
            if args.change:
                errors.append(f"{change} 找不到活动变更")
            continue
        if (schema(change / ".openspec.yaml") or default) not in SCHEMAS:
            continue
        checked += 1
        errors.extend(validate_change(change))
    for error in errors:
        print(error, file=sys.stderr)
    print(f"plan-then-tasks / tasks-then-plan 检查 {checked} 个变更，{len(errors)} 个错误")
    return int(bool(errors))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, yaml.YAMLError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
