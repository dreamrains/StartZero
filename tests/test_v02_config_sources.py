"""独立配置的逐字段来源、探针复用和脱敏回归。"""

import json
import sys
from pathlib import Path

from data_kratos.llm.api import ScriptedTransport, settings_status, sse


def test_effective_field_sources_distinguish_overrides_defaults_and_credentials(app, tmp_path):
    path = tmp_path / "项目配置.env"
    key = "offline-probe-key-123456"
    path.write_text(f"DATA_KRATOS_API_BASE=https://project.example/v1\nDATA_KRATOS_API_KEY={key}\n"
                    "DATA_KRATOS_MODEL_ID=glm-5.3-flash\nDATA_KRATOS_MAX_OUTPUT_TOKENS=4096\n", encoding="utf-8")
    status = settings_status(app.config_dir, env_file=path)
    fields = status["fields"]
    assert fields["api_key"] == {"value": True, "source": "env_file"}
    assert fields["base_url"] == {"value": "https://project.example/v1", "source": "env_file"}
    assert fields["context_tokens"] == {"value": 1000000, "source": "model_profile"}
    assert fields["max_input_tokens"] == {"value": None, "source": "window"}
    assert fields["max_output_tokens"] == {"value": 4096, "source": "env_file"}
    assert fields["analysis_reasoning"] == {"value": None, "source": "omitted"}
    assert fields["review_reasoning"] == {"value": "low", "source": "purpose_default"}
    assert key not in json.dumps(status)


def test_probe_records_every_series_without_certifying_only_the_first(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from freeze_record import chart_data

    first = {"x": ["a]b"], "y": [2], "name": "daily"}
    second = {"x": ["a]b"], "y": [None], "name": "other"}
    def parse(series):
        return chart_data('Plotly.newPlot("kratos-chart", ' + json.dumps(series) + ', {})')
    assert parse([first])["points"] == [["a]b"], [2]]
    assert parse([first, second]) == {"series": [first, second], "points": None}


def test_probe_uses_project_file_and_never_exports_the_credential(app, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from real_probe import main

    times = iter([0.0, 415.5])
    monkeypatch.setattr("real_probe.monotonic", lambda: next(times))

    path, out = tmp_path / "project.env", tmp_path / "probe.json"
    key = "offline-probe-credential-654321"
    path.write_text(f"DATA_KRATOS_API_BASE=https://project.example/v1\nDATA_KRATOS_API_KEY={key}\n"
                    "DATA_KRATOS_MODEL_ID=glm-5.3-flash\n", encoding="utf-8")
    transport = ScriptedTransport([lambda body: sse(text="概念回答。\n<!--claims:none-->")])
    before = sys.argv[:]
    assert main(["--env-file", str(path), "--out", str(out), "--workdir", str(tmp_path / "probe"),
                 "--question", "只解释统计概念"], transport=transport) == 0
    receipt = out.read_text(encoding="utf-8")
    assert key not in receipt and sys.argv == before
    report = json.loads(receipt)
    assert report["timing"] == {"submit_to_return_s": 415.5, "reference_s": 300, "over_reference": True}
    assert report["config"]["source"] == "env_file"
    assert report["outcome"]["state"] == "committed"
    assert [item["url"] for item in transport.sent] == ["https://project.example/v1/chat/completions"]
