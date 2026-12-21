"""T02：干净目录首次接入、配置优先级、测试失败保旧、留空沿用 Key、记录无明文。"""

import json

import pytest

from data_kratos.llm._wire import HttpStatusError, TransportError
from data_kratos.llm.api import (PRESET, ScriptedTransport, Unconfigured, resolve_config, settings_status, sse)
from data_kratos.llm.api import test_and_save as save_settings
from conftest import KEY

URL = PRESET["base_url"]
OK = lambda body: sse(text="OK")
DRAFT = {"base_url": URL, "model": "glm-5.3-flash", "api_key": KEY, "reasoning_effort": ""}


def save(config_dir, **changes):
    transport = ScriptedTransport([changes.pop("step", OK)])
    return (*save_settings(config_dir, {**DRAFT, **changes}, transport), transport)


def test_clean_config_dir_shows_preset_and_is_unconfigured(config_dir):
    status = settings_status(config_dir)
    assert status["configured"] is False and status["source"] == "preset"
    assert status["preset"]["model"] == "glm-5.3-flash" and status["reason"] == "not_configured"
    with pytest.raises(Unconfigured) as caught:
        resolve_config(config_dir)
    assert caught.value.reason == "not_configured"


def test_test_and_save_then_reopen_uses_saved_connection(config_dir):
    ok, message, config, transport = save(config_dir)
    assert ok and config.source == "saved" and (config.config_version, config.credential) == ("local-v1", KEY)
    sent = transport.sent[0]["body"]
    assert sent["messages"] == [{"role": "user", "content": "连接测试，请只回复 OK"}]
    assert "tools" not in sent and "reasoning_effort" not in sent
    reopened = resolve_config(config_dir)
    assert (reopened.model, reopened.credential_version) == ("glm-5.3-flash", config.credential_version)
    assert KEY not in (config_dir / "settings.json").read_text("utf-8")
    assert KEY not in json.dumps(settings_status(config_dir))
    assert json.loads((config_dir / "credentials.json").read_text("utf-8"))[config.credential_version] == KEY


@pytest.mark.parametrize(("failure", "reason"), [
    pytest.param(HttpStatusError(401, "auth_rejected", "bad key"), "auth_rejected", id="authentication"),
    pytest.param(TransportError("timeout"), "timeout", id="timeout"),
])
def test_failed_first_test_leaves_nothing_saved(config_dir, failure, reason):
    ok, message, config, transport = save(config_dir, step=lambda body: failure)
    assert len(transport.sent) == 1 and not ok and config is None and reason in message
    assert not (config_dir / "settings.json").exists()
    assert not (config_dir / "credentials.json").exists()


def test_invalid_drafts_are_rejected_before_any_dispatch(config_dir):
    transport = ScriptedTransport([OK])
    drafts = [
        {**DRAFT, "base_url": "http://plain.test/v4"},
        {**DRAFT, "reasoning_effort": "ultra"},
        {**DRAFT, "model": " "},
        {**DRAFT, "api_key": ""},
    ]
    for draft in drafts:
        ok, message, _ = save_settings(config_dir, draft, transport)
        assert not ok and message, draft
    assert transport.sent == []


def test_failed_retest_keeps_previous_valid_settings(config_dir):
    _, _, first, _ = save(config_dir)
    ok, message, _, _ = save(config_dir, api_key="sk-wrong-key", step=lambda body: HttpStatusError(401, "auth_rejected"))
    assert not ok
    current = resolve_config(config_dir)
    assert (current.config_version, current.credential) == ("local-v1", KEY)
    assert first.credential == KEY


def test_blank_key_reuses_saved_key_and_only_effort_changes(config_dir):
    save(config_dir)
    ok, message, second, _ = save(config_dir, api_key="", reasoning_effort="high")
    assert ok and second.reasoning_effort == "high"
    assert (second.config_version, second.credential) == ("local-v2", KEY)


def test_changed_connection_requires_its_own_key(config_dir):
    transport = save(config_dir)[3]
    sends = len(transport.sent)
    ok, message, _, unused = save(config_dir, api_key="", base_url="https://api.z.ai/api/paas/v4")
    assert not ok and "API Key" in message and len(unused.sent) == 0 and sends == 1


def test_explicit_source_wins_and_never_splices_keys(config_dir, tmp_path):
    save(config_dir)
    legacy = tmp_path / "old.env"
    legacy.write_text("MODEL_ID=openai/GLM-5.3-Flash\nAPI_BASE=https://api.z.ai/api/paas/v4\nAPI_KEY=legacy-key\n",
                      encoding="utf-8")
    explicit = resolve_config(config_dir, legacy)
    assert (explicit.source, explicit.credential, explicit.model) == ("explicit", "legacy-key", "GLM-5.3-Flash")
    assert explicit.base_url == "https://api.z.ai/api/paas/v4"
    incomplete = tmp_path / "incomplete.env"
    incomplete.write_text("MODEL_ID=openai/GLM-5.3-Flash\nAPI_BASE=https://api.z.ai/api/paas/v4\n", encoding="utf-8")
    with pytest.raises(Unconfigured) as caught:
        resolve_config(config_dir, incomplete)
    assert caught.value.reason == "explicit_incomplete" and "API_KEY" in caught.value.detail
    assert resolve_config(config_dir).source == "saved", "无显式选择时不读取旧 .env"


def test_status_reports_the_effective_explicit_source_without_the_key(config_dir, tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"MODEL_ID=glm-5.3-flash\nAPI_BASE={URL}\nAPI_KEY={KEY}\n", encoding="utf-8")
    save(config_dir)  # 已有保存配置时，显式开发来源仍然优先，界面如实显示
    status = settings_status(config_dir, env)
    assert (status["configured"], status["source"], status["model"]) == (True, "explicit", "glm-5.3-flash")
    assert KEY not in json.dumps(status)
    broken = settings_status(config_dir, tmp_path / "missing.env")
    assert (broken["configured"], broken["source"], broken["reason"]) == (False, "explicit", "explicit_missing_file")
