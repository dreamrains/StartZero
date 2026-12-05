"""AST 导入守卫：真实包通过门禁，并用最小片段证明守卫拦得住越界。"""

from import_guard import check_package, check_source

RUNTIME = ("data_kratos", "runtime", "api")
READ = ("data_kratos", "read", "api")


def test_production_packages_respect_boundaries():
    assert check_package() == []


def test_allowed_import_passes():
    assert check_source("from data_kratos.storage.api import write_request", RUNTIME) == []
    assert check_source("from data_kratos.storage import _engine", ("data_kratos", "storage", "api")) == []


def test_function_level_reverse_dependency_is_reported_with_location():
    source = "def run():\n    from data_kratos.clients import web\n    return web\n"
    [problem] = check_source(source, RUNTIME)
    assert "runtime -> data_kratos.clients" in problem and "runtime.api:2" in problem


def test_private_imports_are_rejected():
    assert "越过公开入口" in check_source("from data_kratos.storage import _engine", RUNTIME)[0]
    assert "私有导入 _engine" in check_source("from data_kratos.storage.api import _engine", RUNTIME)[0]
    assert "不在 storage.api" in check_source("from data_kratos.storage.api import not_exported", RUNTIME)[0]


def test_reader_cannot_import_write_entries():
    assert "read 不允许依赖 evidence.write_api" in check_source(
        "from data_kratos.evidence.write_api import register_result", READ)[0]
    assert "read 无权使用存储操作 write_request" in check_source(
        "from data_kratos.storage.api import write_request", READ)[0]


def test_relative_plain_and_dynamic_cross_package_imports_are_rejected():
    assert "越过公开入口" in check_source("from ..storage import _engine", ("data_kratos", "runtime", "loop"))[0]
    assert "按名导入" in check_source("import data_kratos.storage.api as storage", RUNTIME)[0]
    assert "不允许依赖 storage._engine" in check_source(
        "import importlib\nimportlib.import_module('data_kratos.storage._engine')", RUNTIME)[0]


def test_contracts_stay_stdlib_only_and_app_is_not_imported_backwards():
    assert "contracts 只能用标准库" in check_source("import httpx", ("data_kratos", "contracts", "ids"))[0]
    assert "反向导入启动入口" in check_source("from data_kratos.app import create_app", RUNTIME)[0]
    assert check_source("from data_kratos.app import run_cli", ("data_kratos", "__main__")) == []
