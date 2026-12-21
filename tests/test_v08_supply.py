"""Condition-specific repair must not reinterpret the requested population."""
import pandas as pd
import pytest

from data_kratos.analysis import _methods
from data_kratos.contracts.errors import Invalid


def test_funnel_signature_and_mixed_population_feedback():
    method = _methods.get("analyze.funnel@1")
    frames = {"t": pd.DataFrame({"event": ["A", "B"], "n": [4, 2], "u": [1, 2]})}
    modes = method.signature()["params"]["mode"]["description"]
    for bad in [dict(mode="counts", count="n"), dict(count="n", entity="u", event="event"),
                dict(mode="events", event="event", count="n"), dict(mode="counts", rates=["n"])]:
        with pytest.raises(Invalid) as error:
            method.validate(dict(input="t", **bad), frames)
        assert modes in str(error.value)
    args = method.validate(dict(input="t", event="event", count="n"), frames)
    assert args["mode"] == "counts"
    assert method.run(args, frames["t"], {"ref":"source:t:v1"}).stats["output_rows"] == 2


@pytest.mark.parametrize("bad", [dict(op="SIZE"), dict(op="COUNT", column="x"), "n"])
def test_ratio_cannot_consume_its_sibling_output(bad):
    fn = _methods.get("aggregate.groups@1")
    args = dict(input="t", group_by=[], aggregations=[dict(op="SIZE", name="n"),
                dict(op="RATIO_OF_SUMS", column="x", denominator=bad)])
    with pytest.raises(Invalid, match="SUM 和 SIZE"):
        fn.validate(args, {"t": pd.DataFrame(dict(x=[4, None]))})

