"""Check the definitions actually sent to an author with and without free Python."""
import pytest
from conftest import final

from data_kratos.analysis.api import catalog, standard_method_ids
from data_kratos.runtime import api


@pytest.mark.parametrize("enabled", [False, True])
def test_author_sees_each_available_method_once(app, enabled, monkeypatch):
    monkeypatch.setattr(app, "python_enabled", lambda: enabled)
    app.transport.steps[:] = [lambda _: final("分组计数按组统计行数。<!--claims:none-->")]
    state = api.submit_request(app, api.open_session(app), "只解释什么是分组计数")
    assert state["state"] == "committed" and state["executions"] == 0
    tools = {t["function"]["name"]: t["function"] for t in app.transport.sent[0]["body"]["tools"]}
    desc = tools["inspect"]["description"]
    params = tools["run_analysis"]["parameters"]["properties"]
    assert params["method"]["enum"] == standard_method_ids()
    assert ("python" in params["mode"]["enum"]) == enabled
    assert ("python@1（" in desc) == enabled
    for item in catalog(include_all=True, allow_python=enabled):
        prefix = f"{item['id']}（{item['title']}）："
        assert desc.count(prefix) == 1 and prefix + item["hint"] in desc
    assert "example_args" not in desc and "result_shape" not in desc
