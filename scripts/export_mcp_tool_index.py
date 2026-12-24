"""Regenerate docs/mcp-tool-index.md from live registered MCP tools and TOOL_POLICIES."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.mcp_discovery import GROUPS
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS, TOOL_POLICIES
from tools import mcp

OUTPUT_PATH = ROOT / "docs" / "mcp-tool-index.md"

_EFFECT_LABELS = (
    ("read", "读取"),
    ("create", "创建"),
    ("update", "更新"),
    ("delete", "删除"),
)


async def _registered_names() -> set[str]:
    return {tool.name for tool in await mcp.list_tools()}


def render(registered_names: set[str] | None = None) -> str:
    """Render docs/mcp-tool-index.md content deterministically."""
    if registered_names is None:
        registered_names = asyncio.run(_registered_names())

    disabled_names = sorted(name for name in registered_names if name in DISABLED_MODELING_PATCH_TOOLS)
    hidden_names = sorted(
        name
        for name in registered_names
        if name not in DISABLED_MODELING_PATCH_TOOLS
        and (name not in TOOL_POLICIES or not TOOL_POLICIES[name].default_visible)
    )
    visible_names = sorted(
        name
        for name in registered_names
        if name not in DISABLED_MODELING_PATCH_TOOLS
        and name in TOOL_POLICIES
        and TOOL_POLICIES[name].default_visible
    )

    by_group: dict[str, dict[str, list[str]]] = {
        group: {effect: [] for effect, _ in _EFFECT_LABELS}
        for group in GROUPS
    }
    for name in visible_names:
        policy = TOOL_POLICIES[name]
        if policy.group not in by_group:
            by_group[policy.group] = {effect: [] for effect, _ in _EFFECT_LABELS}
        effect = policy.effect if policy.effect in by_group[policy.group] else "read"
        by_group[policy.group][effect].append(name)

    lines: list[str] = [
        "# MCP 工具索引",
        "",
        "[业务能力与验收边界](capabilities.md) · [返回 README](../README.md)",
        "",
        (
            f"当前源码注册 {len(registered_names)} 个工具，`get_capabilities()` 默认列出 "
            f"{len(visible_names)} 个。另有 {len(hidden_names)} 个未默认展示的入口和 "
            f"{len(disabled_names)} 个已禁用的兼容入口。数量按工具名统计，不能用于推算业务覆盖率或现场验收率。"
        ),
        "",
        "按名称搜索本页，再用 `get_capabilities(tool_name=\"prepare_object_hold\")` 查询参数与限制。下表按工具策略分类，准备计划可能归入读取，实际提交需要另查执行工具。",
        "",
        "| 分组 | 范围 | 读取 | 创建 | 更新 | 删除 | 默认展示 |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]

    for group, label in GROUPS.items():
        buckets = by_group[group]
        r_cnt = len(buckets["read"])
        c_cnt = len(buckets["create"])
        u_cnt = len(buckets["update"])
        d_cnt = len(buckets["delete"])
        total_group = r_cnt + c_cnt + u_cnt + d_cnt
        lines.append(
            f"| [{group}](#{group}) | {label} | {r_cnt} | {c_cnt} | {u_cnt} | {d_cnt} | {total_group} |"
        )

    for group, label in GROUPS.items():
        buckets = by_group[group]
        lines.extend(["", f"## {group}", "", label])
        for effect, effect_label in _EFFECT_LABELS:
            names = sorted(buckets[effect])
            if not names:
                continue
            lines.extend([
                "",
                f"**{effect_label}（{len(names)}）**",
                "",
                "、".join(f"`{name}`" for name in names),
            ])

    lines.extend([
        "",
        "## 未默认展示的入口",
        "",
        "这些名称可单独查询。调用前需核对具体用途及限制。",
        "",
        "、".join(f"`{name}`" for name in hidden_names),
        "",
        "## 已禁用的兼容入口",
        "",
        "集合 PATCH 可能创建对象或升版。普通字段更新请查询对应的 `update_*` 工具，核实实例 ID 并在提交后回读。",
        "",
        "、".join(f"`{name}`" for name in disabled_names),
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    content = render()
    OUTPUT_PATH.write_text(content, encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH} ({len(content.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
