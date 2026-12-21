"""Selected previews must not narrow the source or widen the review evidence."""
import pytest

from data_kratos.contracts.errors import Invalid, KratosError
from data_kratos.publication.api import _preview_evidence
from data_kratos.runtime import _tools, api
from data_kratos.sources.read_api import inspect_version


def test_column_order_scope_replenishment_version_and_revocation(app):
    sid = api.open_session(app)
    src = api.upload_source(app, sid, "sample.csv", b"id,arm,amount\n1,x,20\n2,y,30\n3,z,40\n")
    ref = src["ref"]
    api.confirm_source_description(app, sid, ref, 0, dict(grain="一行一单，金额须结合组别", columns={
        "amount": dict(meaning="实付", unit="元"), "arm": dict(meaning="组别")}))
    attempt = dict(session_id=sid, facts={})

    def read(columns, version=ref):
        page, seen = _tools.inspect(app, attempt, dict(kind="source", ref=version, columns=columns, offset=1, limit=1))
        assert seen
        return page

    full, _ = inspect_version(app.store, sid, ref, 1, 1)
    part = read(["amount", "id"])
    assert part["columns"] == ["amount", "id"] and part["available_columns"] == full["columns"]
    assert [f["position_1based"] for f in part["dtypes"]] == [3, 1]
    assert part["rows"] == [full["rows"][0][2::-2]] == [[30, 2]]
    assert part["offset"] == 1 and part["next_offset"] == 2
    assert part["description"]["columns"]["amount"]["unit"] == "元"
    assert part["description"]["columns"]["arm"]["meaning"] == "组别"
    assert read(["arm"])["rows"] == [["y"]]
    assert read(["amount", "id"]) == part
    for bad in [None, [], "id", [{}], ["arm", "arm"], ["bad"]]:
        with pytest.raises(Invalid):
            read(bad)
    new = api.replace_source_version(app, sid, "sample", "sample.csv", b"id,arm\n5,z\n6,w\n", 1)
    with pytest.raises(Invalid):
        read(["amount"], new["ref"])
    assert read(["amount", "id"]) == part
    assert inspect_version(app.store, sid, ref, 1, 1)[0] == full
    assert [p["rows"] for p in _preview_evidence(app.store, sid, attempt, 0)] == [
        [dict(amount=30, id=2)], [dict(arm="y")]]
    api.revoke_source(app, sid, ref)
    with pytest.raises(KratosError):
        read(["amount"])
    assert not _preview_evidence(app.store, sid, attempt, 0)
    assert read(["arm"], new["ref"])["rows"] == [["w"]]


def test_duplicate_headers_use_execution_names_and_preview_defaults(app):
    sid = api.open_session(app)
    ref = api.upload_source(app, sid, "duplicate.csv", b"a,a,c\n1,2,3\n")["ref"]
    full = inspect_version(app.store, sid, ref, 1)[0]
    name = full["columns"][1]
    preview, seen = _tools.inspect(app, dict(session_id=sid, facts={}), dict(kind="source", ref=ref, columns=[name]))
    assert seen and preview["requested"] == 10 and preview["rows"] == [[2]]
    assert preview["dtypes"][0]["position_1based"] == 2
    assert preview["dtypes"][0].get("label", name) == "a"

