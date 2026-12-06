"""本机模型配置：内置预设、已保存连接、显式开发来源，以及测试并保存。"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from data_kratos.contracts.errors import KratosError

PROTOCOL = "openai-chat-completions"
LEGACY_FIELDS = ("MODEL_ID", "API_BASE", "API_KEY")  # 显式开发来源只读这三项


@dataclass(frozen=True)
class ModelProfile:
    """模型资料：限制取官方或已实测的值，未知保持 ``None``。"""

    display_name: str
    context_tokens: int | None
    max_output_tokens: int | None
    reasoning_levels: tuple[str, ...]
    review_reasoning_default: str | None
    output_limits: dict[str, int]
    tokenizer: str | None


GLM_5_3_FLASH = ModelProfile(
    display_name="GLM-5.3-Flash", context_tokens=1_000_000, max_output_tokens=128_000,
    reasoning_levels=("low", "high", "max"), review_reasoning_default="low",
    output_limits={"analysis": 4096, "review": 4096, "connection_test": 1024},
    tokenizer="glm-5.3-flash",
)

PRESET = {"provider": "zhipu", "protocol": PROTOCOL,
          "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5.3-flash"}
PROFILES = {"glm-5.3-flash": GLM_5_3_FLASH}


def profile_for(model: str) -> ModelProfile:
    return PROFILES.get(model.casefold()) or ModelProfile(
        display_name=model, context_tokens=None, max_output_tokens=None, reasoning_levels=(),
        review_reasoning_default=None, output_limits={"analysis": 4096, "review": 4096,
                                                      "connection_test": 1024},
        tokenizer=None)


class Unconfigured(KratosError):
    """派发前反馈的配置缺失或无效。"""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class ResolvedConfig:
    """一次请求固定的连接、模型、设置与版本标识。``credential`` 是实际 Key，不进入任何记录。"""

    source: str
    provider: str
    protocol: str
    base_url: str
    model: str
    reasoning_effort: str
    credential: str = field(repr=False)
    config_version: str
    credential_version: str
    profile: ModelProfile

    @property
    def endpoint(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"

    def output_limit(self, purpose: str) -> int:
        return self.profile.output_limits[purpose]

    def effective_reasoning(self, purpose: str) -> str | None:
        """显式合法值优先；否则审核用已核的用途默认；再否则省略字段。"""
        if self.reasoning_effort:
            return self.reasoning_effort
        if purpose == "review":
            return self.profile.review_reasoning_default
        return None


def default_config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "data_kratos"


def _settings_path(config_dir: Path) -> Path:
    return config_dir / "settings.json"


def _credentials_path(config_dir: Path) -> Path:
    return config_dir / "credentials.json"


def _check_url(base_url: str) -> str:
    parsed = urlsplit(base_url.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise Unconfigured("invalid_base_url", "服务地址须为不含查询串的 https 地址")
    return base_url.strip().rstrip("/")


def _check_reasoning(model: str, value: str) -> str:
    value = (value or "").strip()
    levels = profile_for(model).reasoning_levels
    if value and value not in levels:
        raise Unconfigured("invalid_reasoning", f"模型 {model} 不支持推理档位 {value!r}，可用：{', '.join(levels) or '无'}")
    return value


def read_legacy_env(path: Path) -> dict:
    """只读旧项目 ``.env`` 已获准的三项联调字段，不插值、不回写；文件里的其他字段即使存在也不读。"""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        if name in LEGACY_FIELDS:
            values[name] = value.strip().strip('"').strip("'")
    return values


def _key_version(key: str) -> str:
    return "explicit:" + sha256(key.encode()).hexdigest()[:12]


def resolve_config(config_dir: Path, legacy_env: Path | None = None) -> ResolvedConfig:
    """显式开发来源 > 本机已保存连接 > 内置预设。选中的来源缺项时直接反馈，不拼接其他来源。"""
    if legacy_env is not None:
        if not legacy_env.exists():
            raise Unconfigured("explicit_missing_file", f"显式开发来源不存在：{legacy_env}")
        env = read_legacy_env(legacy_env)
        missing = [name for name in LEGACY_FIELDS if not env.get(name)]
        if missing:
            raise Unconfigured("explicit_incomplete", f"显式开发来源缺：{', '.join(missing)}")
        model = env["MODEL_ID"].removeprefix("openai/")
        return ResolvedConfig(
            "explicit", "zhipu", PROTOCOL, _check_url(env["API_BASE"]), model, "", env["API_KEY"],
            "explicit:" + sha256(f"{env['API_BASE']}|{model}".encode()).hexdigest()[:12],
            _key_version(env["API_KEY"]), profile_for(model))

    settings_path = _settings_path(config_dir)
    if settings_path.exists():
        try:
            saved = json.loads(settings_path.read_text(encoding="utf-8"))
            base_url = _check_url(saved["base_url"])
            model = saved["model"]
            effort = _check_reasoning(model, saved.get("reasoning_effort", ""))
            credentials = json.loads(_credentials_path(config_dir).read_text(encoding="utf-8"))
            key = credentials[saved["credential_ref"]]
        except (KeyError, ValueError, Unconfigured) as error:
            raise Unconfigured("saved_invalid", f"本机已保存连接不可用：{error}") from error
        if not key:
            raise Unconfigured("saved_invalid", "本机已保存连接的凭据为空")
        return ResolvedConfig("saved", saved.get("provider", "zhipu"), saved.get("protocol", PROTOCOL),
                              base_url, model, effort, key, f"local-v{saved['version']}",
                              saved["credential_ref"], profile_for(model))

    raise Unconfigured("not_configured", "尚未配置模型连接，请在设置页测试并保存")


def describe(config: ResolvedConfig) -> dict:
    """请求开始时固定的连接、模型、推理设置与版本标识，不含凭据。"""
    return {"source": config.source, "provider": config.provider, "protocol": config.protocol,
            "base_url": config.base_url, "model": config.model, "reasoning_effort": config.reasoning_effort,
            "config_version": config.config_version, "credential_version": config.credential_version,
            "profile": asdict(config.profile)}


def restore(descriptor: dict, config_dir: Path, legacy_env: Path | None) -> ResolvedConfig:
    """按请求开始时的固定记录重建配置；凭据按原引用重新取得。

    原凭据已不可取得或已被更换时反馈凭据不可用，不在同一请求里换用新 Key 或别的连接。
    """
    saved = descriptor["source"] == "saved"
    version = descriptor["credential_version"]
    key = _stored_credential(config_dir, version) if saved else _explicit_credential(legacy_env)
    if not key or (not saved and _key_version(key) != version):
        raise Unconfigured("credential_unavailable", "该请求固定的凭据已不可取得，未换用其他凭据")
    return ResolvedConfig(descriptor["source"], descriptor["provider"], descriptor["protocol"],
                          descriptor["base_url"], descriptor["model"], descriptor["reasoning_effort"], key,
                          descriptor["config_version"], version, _profile(descriptor["profile"]))


def _profile(data: dict) -> ModelProfile:
    return ModelProfile(**{**data, "reasoning_levels": tuple(data["reasoning_levels"])})


def _stored_credential(config_dir: Path, credential_ref: str) -> str:
    path = _credentials_path(config_dir)
    try:
        return json.loads(path.read_text(encoding="utf-8")).get(credential_ref) or ""
    except (OSError, ValueError):
        return ""


def _explicit_credential(legacy_env: Path | None) -> str:
    if legacy_env is None or not legacy_env.exists():
        return ""
    try:
        return read_legacy_env(legacy_env).get("API_KEY") or ""
    except (OSError, ValueError):
        return ""


def settings_status(config_dir: Path, legacy_env: Path | None = None) -> dict:
    """界面读回：按实际生效来源给出状态与版本引用，不含 Key。"""
    try:
        config = resolve_config(config_dir, legacy_env)
    except Unconfigured as error:
        preset_profile = profile_for(PRESET["model"])
        return {"configured": False, "source": "explicit" if legacy_env is not None else "preset",
                "reason": error.reason, "detail": error.detail,
                "preset": {**PRESET, "display_name": preset_profile.display_name,
                           "reasoning_levels": list(preset_profile.reasoning_levels)}}
    return {"configured": True, "source": config.source, "provider": config.provider,
            "base_url": config.base_url, "model": config.model,
            "display_name": config.profile.display_name, "reasoning_effort": config.reasoning_effort,
            "reasoning_levels": list(config.profile.reasoning_levels),
            "credential_configured": True, "config_version": config.config_version,
            "credential_version": config.credential_version}


def test_and_save(config_dir: Path, draft: dict, transport=None) -> tuple[bool, str, ResolvedConfig | None]:
    """用当前草稿发一次固定文本的最小请求；协议完整响应后才保存并切换生效版本。"""
    from data_kratos.llm.api import ModelRequest, stream_request

    try:
        base_url = _check_url(draft.get("base_url", ""))
        model = (draft.get("model") or "").strip()
        if not model:
            raise Unconfigured("invalid_model", "模型 ID 不能为空")
        effort = _check_reasoning(model, draft.get("reasoning_effort", ""))
        key = (draft.get("api_key") or "").strip()
        if not key:
            key = _saved_key_for(config_dir, base_url)
            if not key:
                raise Unconfigured("missing_key", "连接地址变化或尚无凭据，请填写 API Key")
    except Unconfigured as error:
        return False, error.detail, None

    candidate = ResolvedConfig("draft", "zhipu", PROTOCOL, base_url, model, effort, key,
                               "draft", "draft", profile_for(model))
    reply = stream_request(ModelRequest(
        purpose="connection_test", max_tokens=candidate.output_limit("connection_test"),
        reasoning_effort=candidate.effective_reasoning("analysis"),
        messages=[{"role": "user", "content": "连接测试，请只回复 OK"}]), candidate, transport)
    if not reply.ok or not reply.text.strip():
        return False, f"测试未通过（{reply.termination}）：{reply.detail or '未收到完整回复'}", None

    config_dir.mkdir(parents=True, exist_ok=True)
    credential_ref = "cred-" + secrets.token_hex(6)
    credentials_path = _credentials_path(config_dir)
    credentials = json.loads(credentials_path.read_text(encoding="utf-8")) if credentials_path.exists() else {}
    credentials[credential_ref] = key
    credentials_path.write_text(json.dumps(credentials, indent=2), encoding="utf-8")
    version = _next_version(config_dir)
    settings = {"version": version, **{k: PRESET[k] for k in ("provider", "protocol")},
                "base_url": base_url, "model": model, "reasoning_effort": effort,
                "credential_ref": credential_ref, "saved_at": _timestamp()}
    settings_path = _settings_path(config_dir)
    temp = settings_path.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, settings_path)
    except OSError:
        temp.unlink(missing_ok=True)
        del credentials[credential_ref]
        credentials_path.write_text(json.dumps(credentials, indent=2), encoding="utf-8")
        return False, "测试通过但本地保存失败，继续使用原有效版本", None
    return True, "测试通过并已保存", resolve_config(config_dir)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _next_version(config_dir: Path) -> int:
    path = _settings_path(config_dir)
    if not path.exists():
        return 1
    try:
        return int(json.loads(path.read_text(encoding="utf-8")).get("version", 0)) + 1
    except ValueError:
        return 1


def _saved_key_for(config_dir: Path, base_url: str) -> str:
    """留空 Key 时只沿用同一连接地址下已保存的凭据。"""
    path = _settings_path(config_dir)
    if not path.exists():
        return ""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("base_url", "").rstrip("/") != base_url:
            return ""
        return json.loads(_credentials_path(config_dir).read_text(encoding="utf-8")).get(
            saved.get("credential_ref", ""), "")
    except ValueError:
        return ""
