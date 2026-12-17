"""Metadata-driven runtime Skill registry and on-demand loader.

Separates runtime business skills (``scope: runtime``) from dev-time engineering
skills (``scope: dev``) so only relevant, explicitly scoped skills enter the
agent prompt as a single source of truth.
"""
from dataclasses import dataclass
from pathlib import Path
import re


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = PROJECT_ROOT / ".codex" / "skills"

_CONTAINER_START_EXPLICIT_RE = re.compile(
    r"container[\s_-]*start|容器启动|启动\s*container|批量建箱|新建容器|创建容器",
    re.I,
)
_CONTAINER_START_ACTION_RE = re.compile(
    r"(?:生成|创建|新建|启动|开工|投产|下发|批量|建箱|\bstart\b|\bcreate\b|\bgenerate\b).{0,16}"
    r"(?:序列号|自动编号|\bcontainer\b|容器)"
    r"|(?:序列号|自动编号|\bcontainer\b|容器).{0,16}"
    r"(?:生成|创建|新建|启动|开工|投产|下发|建箱|\bstart\b|\bcreate\b|\bgenerate\b)",
    re.I,
)

_EQUIPMENT_MAINT_RE = re.compile(
    r"(?:设备|资源|机台).{0,16}(?:保养|维护要求|点检|维修|报修|故障|停机|复机|可用性|状态模型|换型)"
    r"|(?:保养|维护要求|点检|维修|报修|停机|复机).{0,16}(?:设备|资源|机台|要求|工单|记录|状态|历史|阶段)"
    r"|预防保养|设备点检|故障停机|维修交接|复机登记|maintenance_req|resource_repair|resource_activation|resource_setup",
    re.I,
)
_EQUIPMENT_MAINT_TOOLS = frozenset({
    "get_resource_operational_state",
    "get_resource_throughput_history",
    "get_resource_collection_history",
    "get_maintenance_class_activation",
    "prepare_resource_activation",
    "prepare_resource_maintenance_completion",
    "prepare_resource_collection",
    "prepare_resource_repair",
    "prepare_resource_setup",
    "prepare_resource_class_activation",
    "execute_resource_change",
    "reconcile_resource_change",
})


@dataclass(frozen=True)
class SkillSpec:
    name: str
    scope: str
    description: str
    path: Path
    body: str


_CACHE: dict[Path, tuple[float, SkillSpec]] = {}


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    text = raw.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text.strip()
    lines = text.splitlines()
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
    if end is None:
        return {}, text.strip()
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip().strip('"').strip("'")
        if key:
            meta[key] = value
    body = "\n".join(lines[end + 1:]).strip()
    return meta, body


def _load_skill(skill_file: Path) -> SkillSpec | None:
    try:
        mtime = skill_file.stat().st_mtime
    except OSError:
        return None
    cached = _CACHE.get(skill_file)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        raw = skill_file.read_text(encoding="utf-8")
    except OSError:
        return None
    meta, body = _parse_frontmatter(raw)
    name = meta.get("name") or skill_file.parent.name
    # Fail closed: untagged skills are treated as dev-only and never injected at runtime.
    scope = meta.get("scope", "dev").strip().lower() or "dev"
    description = meta.get("description", "")
    spec = SkillSpec(name=name, scope=scope, description=description, path=skill_file, body=body)
    _CACHE[skill_file] = (mtime, spec)
    return spec


def discover_skills(scope: str | None = None, root: Path | None = None) -> list[SkillSpec]:
    base = root if root is not None else SKILLS_ROOT
    if not base.is_dir():
        return []
    specs: list[SkillSpec] = []
    for skill_file in sorted(base.glob("*/SKILL.md")):
        spec = _load_skill(skill_file)
        if spec is None:
            continue
        if scope is not None and spec.scope != scope:
            continue
        specs.append(spec)
    return specs


def is_container_start_context(message: str, tool_names: set[str] | None = None) -> bool:
    tools = tool_names or set()
    if "container_start" in tools:
        return True
    text = message or ""
    return bool(_CONTAINER_START_EXPLICIT_RE.search(text) or _CONTAINER_START_ACTION_RE.search(text))


def is_equipment_maintenance_context(message: str, tool_names: set[str] | None = None) -> bool:
    tools = tool_names or set()
    if tools & _EQUIPMENT_MAINT_TOOLS:
        return True
    return bool(_EQUIPMENT_MAINT_RE.search(message or ""))


def _matches_runtime_skill(spec: SkillSpec, message: str, tool_names: set[str]) -> bool:
    if spec.scope != "runtime":
        return False
    if spec.name == "camstar-container-start":
        return is_container_start_context(message, tool_names)
    if spec.name == "camstar-equipment-maintenance":
        return is_equipment_maintenance_context(message, tool_names)
    return False


def _read_reference(skill_dir: Path, filename: str) -> str:
    try:
        return (skill_dir / "references" / filename).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _render_skill_content(spec: SkillSpec) -> str:
    if spec.name == "camstar-container-start":
        contract = _read_reference(spec.path.parent, "start-contract.md")
        failures = _read_reference(spec.path.parent, "known-failures.md")
        if contract or failures:
            return (
                "The following project rules are verified Container Start "
                "knowledge. Follow them over generic assumptions:\n"
                f"{contract}\n{failures}"
            ).strip()
    if spec.body:
        return f"[Runtime Skill: {spec.name}]\n{spec.body}"
    return ""


def select_runtime_skills(
    message: str,
    tool_names: set[str] | None = None,
    root: Path | None = None,
) -> list[SkillSpec]:
    tools = tool_names or set()
    return [
        spec
        for spec in discover_skills(scope="runtime", root=root)
        if _matches_runtime_skill(spec, message, tools)
    ]


def render_runtime_skills(
    message: str,
    tool_names: set[str] | None = None,
    root: Path | None = None,
) -> str:
    blocks = [
        rendered
        for spec in select_runtime_skills(message, tool_names, root=root)
        if (rendered := _render_skill_content(spec))
    ]
    return "\n\n".join(blocks)
