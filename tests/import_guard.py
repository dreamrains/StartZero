"""AST 导入守卫。覆盖绝对、相对与函数内导入，并拒绝越过公开入口访问内部实现。"""

import ast
import sys
from pathlib import Path

from import_rules import ALL, ALLOWED

ROOT = "data_kratos"
SRC = Path(__file__).resolve().parents[1] / "src"


def module_of(file: Path, src: Path = SRC) -> tuple[str, ...]:
    parts = file.relative_to(src).with_suffix("").parts
    return parts[:-1] if parts[-1] == "__init__" else parts


def importer_of(module: tuple[str, ...]) -> str | None:
    """发起方包。根 ``__init__`` 为 None，``__main__`` 只能导入启动入口。"""
    if len(module) == 1:
        return None
    return module[1]


def _public_all(target: tuple[str, ...], src: Path) -> set[str]:
    file = src.joinpath(ROOT, *target[1:]).with_suffix(".py")
    if not file.exists():
        return set()
    for node in ast.parse(file.read_text("utf-8")).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
            return {elt.value for elt in node.value.elts if isinstance(elt, ast.Constant)}
    return set()


def _target(node: ast.ImportFrom, module: tuple[str, ...]) -> tuple[str, ...] | None:
    """把绝对或相对导入解析为完整模块路径；非本项目模块返回 None。"""
    if node.level == 0:
        parts = tuple((node.module or "").split("."))
    else:
        base = module[:-1][:len(module[:-1]) - (node.level - 1)]
        parts = base + tuple(node.module.split(".")) if node.module else base
    return parts if parts[:1] == (ROOT,) else None


def check_tree(tree: ast.AST, module: tuple[str, ...], src: Path = SRC) -> list[str]:
    importer = importer_of(module)
    where = ".".join(module)
    problems: list[str] = []

    def report(node, target, names, reason):
        problems.append(f"{where}:{node.lineno}: {importer or where} -> {'.'.join(target)}"
                        f"{' (' + ', '.join(names) + ')' if names else ''}: {reason}")

    def check(node, target, names, plain=False):
        if len(target) >= 2 and target[1] == importer:
            return  # 同包内部实现可自由使用
        if importer == "__main__":
            if target == (ROOT, "app"):
                return
            return report(node, target, names, "命令行入口只能导入启动入口 app")
        if importer is None:
            return report(node, target, names, "根包不得被导入或导入其他包")
        if len(target) == 1 or target[1] == "app":
            return report(node, target, names, "业务包不得反向导入启动入口或根包")
        if len(target) == 2:
            return report(node, target, names, f"越过公开入口导入包内部，须从 {target[1]}.<entry> 按名导入")
        entry = f"{target[1]}.{target[2]}"
        if target[1] == "contracts":
            bad = [n for n in names if n.startswith("_")]
            return report(node, target, names, "私有导入") if bad else None
        allowed = ALLOWED.get(importer, {})
        if entry not in allowed:
            return report(node, target, names, f"{importer} 不允许依赖 {entry}")
        if plain:
            return report(node, target, names, "跨包须从公开入口按名导入操作")
        exported = _public_all(target, src)
        for name in names:
            if name.startswith("_"):
                report(node, target, names, f"私有导入 {name}")
            elif name not in exported:
                report(node, target, names, f"{name} 不在 {entry} 的 __all__")
            elif allowed[entry] is not ALL and name not in allowed[entry]:
                report(node, target, names, f"{importer} 无权使用存储操作 {name}（按职责限制）")

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            target = _target(node, module)
            names = [alias.name for alias in node.names]
            if target is None:
                if importer == "contracts" and node.module and node.module.split(".")[0] not in sys.stdlib_module_names:
                    report(node, (node.module or "",), names, "contracts 只能用标准库")
            else:
                check(node, target, names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top == ROOT:
                    check(node, tuple(alias.name.split(".")), [], plain=True)
                elif importer == "contracts" and top not in sys.stdlib_module_names:
                    report(node, (alias.name,), [], "contracts 只能用标准库")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr == "import_module" and node.args
              and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
              and node.args[0].value.startswith(ROOT)):
            check(node, tuple(node.args[0].value.split(".")), [], plain=True)
    return problems


def check_source(source: str, module: tuple[str, ...], src: Path = SRC) -> list[str]:
    return check_tree(ast.parse(source), module, src)


def check_package(src: Path = SRC) -> list[str]:
    problems: list[str] = []
    for file in sorted(src.rglob("*.py")):
        if file.name == "__init__" and file.parent == src:
            continue
        problems += check_source(file.read_text("utf-8"), module_of(file, src), src)
    return problems
