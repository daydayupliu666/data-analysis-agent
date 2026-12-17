"""工具包入口：导入即完成 5 大核心工具 + 高风险导出扩展工具的注册。"""

from app.tools.registry import (
    BaseTool,
    FunctionTool,
    ToolContext,
    ToolInput,
    ToolRegistry,
    default_registry,
    get_default_registry,
    tool_register,
)

# 导入各工具模块以触发 default_registry 注册（顺序无关）
from app.tools import csv_profiler as _csv_profiler  # noqa: F401,E402
from app.tools import sql_tool as _sql_tool  # noqa: F401,E402
from app.tools import pandas_tool as _pandas_tool  # noqa: F401,E402
from app.tools import chart_tool as _chart_tool  # noqa: F401,E402
from app.tools import calculator_tool as _calculator_tool  # noqa: F401,E402
from app.tools import export_tool as _export_tool  # noqa: F401,E402

CORE_TOOL_NAMES = [
    "csv_profiler",
    "sql_query",
    "pandas_stats",
    "chart_generator",
    "decimal_calculator",
]

__all__ = [
    "BaseTool",
    "FunctionTool",
    "ToolContext",
    "ToolInput",
    "ToolRegistry",
    "default_registry",
    "get_default_registry",
    "tool_register",
    "CORE_TOOL_NAMES",
]