"""受限 Python 统计代码沙箱（docs/02 §7.2）。

- AST 静态校验：拦截危险模块导入、危险属性访问（所有 dunder 属性）、危险函数调用；
- 受限执行命名空间：仅暴露白名单内置函数 + pd/np/df(只读副本)/result；
- 超时控制由 ToolRegistry 通过 asyncio.wait_for + ThreadPoolExecutor 实现（跨平台，不用 SIGALRM）。
"""

from __future__ import annotations

import ast
import importlib
import re
from typing import Any

import numpy as np
import pandas as pd

from app.guardrails.errors import SandboxSecurityError, SandboxSyntaxError

ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {"math", "statistics", "datetime", "decimal", "pandas", "numpy"}
)

EXPLICITLY_FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "shutil",
        "socket",
        "pathlib",
        "urllib",
        "requests",
        "ctypes",
        "pickle",
        "builtins",
        "importlib",
        "io",
        "tempfile",
        "glob",
        "signal",
        "threading",
        "multiprocessing",
        "http",
        "ftplib",
        "telnetlib",
        "webbrowser",
    }
)

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "input",
        "getattr",
        "setattr",
        "delattr",
        "hasattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "breakpoint",
        "memoryview",
        "__import__",
        "__builtins__",
        "__loader__",
        "__spec__",
    }
)

FORBIDDEN_ATTRS: frozenset[str] = frozenset(
    {
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__class__",
        "__import__",
        "__dict__",
        "__bases__",
        "__mro__",
        "__code__",
        "__closure__",
        "__getattribute__",
        "__reduce__",
        "__reduce_ex__",
        "__init_subclass__",
        "__init__",
        "__new__",
        "__del__",
        "__setattr__",
        "__delattr__",
    }
)

# 允许的 pandas / numpy 文件写出类方法的字符串特征（阻止通过 df.to_csv 等落盘）
FILE_WRITE_METHODS = re.compile(
    r"\.(to_csv|to_excel|to_json|to_sql|to_pickle|to_parquet|to_feather|to_hdf|to_xml|to_html|save|savez|savetxt|tofile)\s*\(",
    re.IGNORECASE,
)


def _safe_builtins() -> dict[str, Any]:
    import builtins as _b

    allowed_names = [
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "divmod",
        "enumerate",
        "filter",
        "float",
        "format",
        "frozenset",
        "int",
        "isinstance",
        "len",
        "list",
        "map",
        "max",
        "min",
        "pow",
        "range",
        "reversed",
        "round",
        "set",
        "slice",
        "sorted",
        "str",
        "sum",
        "tuple",
        "zip",
        "Exception",
        "ValueError",
        "TypeError",
        "KeyError",
        "IndexError",
        "ZeroDivisionError",
        "ArithmeticError",
        "RuntimeError",
        "float",
        "print",
    ]
    safe: dict[str, Any] = {name: getattr(_b, name) for name in allowed_names}

    def _safe_import(
        name: str,
        globals_: Any = None,
        locals_: Any = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> Any:
        top = name.split(".")[0]
        if level != 0 or top not in ALLOWED_IMPORTS:
            raise ImportError(f"沙箱禁止导入模块: {name}")
        return importlib.import_module(name)

    safe["__import__"] = _safe_import
    return safe


def validate_code(code: str) -> ast.Module:
    """AST 静态校验；安全违规抛 SandboxSecurityError，语法错误抛 SandboxSyntaxError。"""
    if not isinstance(code, str) or not code.strip():
        raise SandboxSyntaxError(
            "代码不能为空",
            repair_hint="请在 code 字段提供合法的 Python 统计代码，并将结果赋值给 result。",
        )
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise SandboxSyntaxError(
            f"Python 代码语法错误: {exc.msg} (第 {exc.lineno} 行)",
            repair_hint="请修正语法错误后重试；确保代码为合法 Python 表达式并赋值给 result。",
        ) from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in EXPLICITLY_FORBIDDEN_MODULES or top not in ALLOWED_IMPORTS:
                    raise SandboxSecurityError(
                        f"禁止导入模块: {alias.name}",
                        repair_hint=f"沙箱仅允许导入 {sorted(ALLOWED_IMPORTS)}；数据分析可直接使用预置变量 df、pd、np。",
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                raise SandboxSecurityError(
                    "禁止使用相对导入",
                    repair_hint="请仅使用白名单内的绝对导入或直接使用预置的 df / pd / np。",
                )
            module_name = node.module or ""
            top = module_name.split(".")[0]
            if top in EXPLICITLY_FORBIDDEN_MODULES or top not in ALLOWED_IMPORTS:
                raise SandboxSecurityError(
                    f"禁止从模块导入: {module_name or '<unknown>'}",
                    repair_hint=f"沙箱仅允许导入 {sorted(ALLOWED_IMPORTS)}。",
                )
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ATTRS or node.attr.startswith("__"):
                raise SandboxSecurityError(
                    f"禁止访问危险属性: {node.attr}",
                    repair_hint="请勿访问双下划线属性或反射类属性，仅使用常规 DataFrame / Series 方法。",
                )
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or node.id in EXPLICITLY_FORBIDDEN_MODULES:
                raise SandboxSecurityError(
                    f"禁止使用危险名称: {node.id}",
                    repair_hint="沙箱禁止 open/eval/exec/getattr/__import__ 等危险函数与系统模块；请使用 df / pd / np 完成统计。",
                )
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            raise SandboxSecurityError(
                "禁止使用 global / nonlocal 语句",
                repair_hint="请使用普通局部变量与 result 赋值。",
            )

    if FILE_WRITE_METHODS.search(code):
        raise SandboxSecurityError(
            "禁止在沙箱中执行文件写出操作（如 to_csv / to_excel / to_sql）",
            repair_hint="pandas_stats 仅用于计算与统计，禁止读写文件；绘图请使用 chart_generator。",
        )

    return tree


def execute_sandboxed(code: str, df: pd.DataFrame | None = None) -> Any:
    """在受限命名空间中同步执行代码，返回 result 变量。"""
    tree = validate_code(code)
    env: dict[str, Any] = {
        "__builtins__": _safe_builtins(),
        "pd": pd,
        "np": np,
        "df": df.copy(deep=True) if isinstance(df, pd.DataFrame) else pd.DataFrame(),
        "result": None,
    }
    compiled = compile(tree, filename="<sandbox>", mode="exec")
    exec(compiled, env, env)  # noqa: S102 - AST 已静态校验 + 受限命名空间
    return env.get("result")