from __future__ import annotations
import functools
import http.client
import json, ssl, threading, time, urllib.error, urllib.parse, urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from .http_pool import ConnectionPool, PooledHTTPResponse
from .models import ProviderConfig

import re as _re

try:
    import certifi
except Exception:  # 未安装/未打进包时回退系统默认 CA 库
    certifi = None

def _make_ssl_context(verify: bool):
    """按配置构造 SSL 上下文：verify=False 跳过证书校验（本地网关/自签名）；
    verify=True 优先使用 certifi 的 CA 包（PyInstaller 需 --collect-all certifi）。

    构造结果按 ``verify`` 缓存：SSLContext 建好后只读复用是安全的，而
    ``create_default_context(cafile=...)`` 每次新建实测要 ~0.5 s（certifi 加载，
    2026-10-14 本机实测）——截图翻译/视觉问答这种"点一下就等"的短调用不该
    每次都付这笔钱。
    """
    if not verify:
        return ssl._create_unverified_context()
    return _verified_ssl_context()


@functools.lru_cache(maxsize=1)
def _verified_ssl_context():
    try:
        if certifi is not None:
            return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    return ssl.create_default_context()

def _is_cert_verify_error(reason) -> bool:
    text = str(reason).lower()
    return 'ssl' in text or 'certificate' in text or 'tls' in text

_CERT_HINT = '；如为代理/梯子拦截或自签名证书，可在 AI 设置中勾选"跳过 SSL 证书验证"后重试'

_ORIGINAL_URLOPEN = urllib.request.urlopen


def _origin_of(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or '').lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == 'https' else 80 if scheme == 'http' else None
    return scheme, host, port


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_scheme, old_host, old_port = _origin_of(req.full_url)
        new_scheme, new_host, new_port = _origin_of(newurl)
        if (old_scheme not in ('http', 'https')
                or new_scheme != old_scheme
                or new_host != old_host
                or new_port != old_port):
            raise urllib.error.HTTPError(
                req.full_url, code,
                f'拒绝重定向到非受信或降级地址：{newurl}', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _urlopen(req, timeout, context):
    if urllib.request.urlopen is not _ORIGINAL_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout, context=context)
    handlers = [_SameOriginRedirectHandler()]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(req, timeout=timeout)


_HTTP_POOL = ConnectionPool()


class _PoolFallback(Exception):
    """连接池路径不可用/失败/遇到重定向，回退到原 urllib 路径。"""


def close_http_pool() -> None:
    _HTTP_POOL.close_all()


def _proxy_applies_to(url: str) -> bool:
    """该 URL 按 urllib 语义是否应走系统/环境代理。"""
    try:
        parts = urllib.parse.urlsplit(url)
        scheme = (parts.scheme or '').lower()
        host = (parts.hostname or '').lower()
        proxies = urllib.request.getproxies() or {}
    except Exception:
        return True
    proxy = None
    for key, value in proxies.items():
        if str(key).lower() == scheme and value:
            proxy = value
            break
    if not proxy:
        return False
    if host:
        try:
            if urllib.request.proxy_bypass(host):
                return False
        except Exception:
            return True
    return True


def _pool_eligible(endpoint: str) -> bool:
    if urllib.request.urlopen is not _ORIGINAL_URLOPEN:
        return False
    try:
        parts = urllib.parse.urlsplit(endpoint)
        scheme = (parts.scheme or '').lower()
        host = parts.hostname
        if scheme not in ('http', 'https') or not host:
            return False
        port = parts.port
        if port is not None and not (0 < port < 65536):
            return False
    except ValueError:
        return False
    return not _proxy_applies_to(endpoint)


def build_browser_headers(extra: dict | None = None) -> dict[str, str]:
    """构造带浏览器特征的请求头，降低 Cloudflare 等 WAF 的机器人误判。

    urllib 默认 User-Agent 是 Python-urllib/3.x，容易被识别为脚本机器人
    （如 Cloudflare error 1010）。这里提供常见浏览器头，业务头经 extra 覆盖。
    """
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache',
    }
    if extra:
        headers.update(extra)
    return headers


def test_connection(config, timeout: float = 10.0):
    """发送一个最小的非流式请求验证端点连通性（含 TLS 校验）。
    返回 (ok: bool, message: str)，供设置界面"测试连接"使用，不写入任何状态。
    不带 thinking / reasoning_effort（严格校验或推理服务会 400），max_tokens 用 8
    （部分服务拒绝 1 token 的请求）。"""
    try:
        endpoint = normalize_chat_endpoint(config.base_url, config.chat_path)
        payload = {'model': config.model, 'messages': [{'role': 'user', 'content': 'ping'}], 'max_tokens': 8, 'stream': False}
        headers = build_browser_headers({'Content-Type': 'application/json'})
        if config.api_key: headers['Authorization'] = f'Bearer {config.api_key}'
        req = urllib.request.Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'), headers=headers, method='POST')
        with _urlopen(req, timeout=timeout, context=_make_ssl_context(config.verify_ssl)) as resp:
            resp.read(4096)
            return True, f'连接成功（HTTP {resp.status}）'
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(2048).decode('utf-8', 'replace')
        except Exception:
            detail = ''
        reason = str(getattr(exc, 'reason', '') or '')
        msg = _safe_error_detail(detail) if detail.strip() else (reason or 'Provider 请求失败')
        msg = redact_config_secrets(msg, config)
        if exc.code in (401, 403): return False, f'认证失败（HTTP {exc.code}）：{msg}'
        return False, f'请求失败（HTTP {exc.code}）：{msg}'
    except urllib.error.URLError as exc:
        reason = redact_config_secrets(exc.reason, config)
        hint = _CERT_HINT if _is_cert_verify_error(reason) else ''
        return False, f'网络连接失败：{reason}{hint}'
    except ValueError as exc:
        return False, f'API 地址无效：{redact_config_secrets(exc, config)}'
    except (http.client.HTTPException, OSError) as exc:
        return False, f'网络请求失败：{redact_config_secrets(exc, config)}'
    except Exception as exc:
        return False, f'请求失败：{redact_config_secrets(exc, config)}'

def normalize_chat_endpoint(base_url,chat_path='/v1/chat/completions'):
    base=str(base_url or '').strip().rstrip('/'); path=str(chat_path or '/v1/chat/completions').strip(); path=path if path.startswith('/') else '/'+path
    if base.endswith('/chat/completions'): return base
    # base 已带版本段（/v1、/v4 等 OpenAI 兼容路径，如智谱 /api/paas/v4）→ 只补 /chat/completions
    if path=='/v1/chat/completions' and _re.search(r'/v\d+$',base): return base+'/chat/completions'
    return base+path


# OpenAI 兼容 /models 发现：短超时 + 固定响应上限，避免慢接口或超大响应拖垮设置页。
MODELS_TIMEOUT = 10.0
MODELS_MAX_BYTES = 2 * 1024 * 1024
MODELS_MAX_COUNT = 500

_NON_CHAT_TOKENS = frozenset({
    'embed', 'embedding', 'embeddings', 'tts', 'asr', 'whisper', 'audio', 'speech',
    'voice', 'rerank', 'reranker', 'moderation', 'image', 'images', 'video', 'music',
    'realtime', 'transcribe', 'transcription', 'sora', 'seedance', 'cogvideo', 'suno',
    'bge', 'm3e', 'gte', 'dalle', 'imagen', 'dall',
})
_NON_CHAT_SUBSTRINGS = (
    'embedding', 'dall-e', 'stable-diffusion', 'sdxl', 'midjourney', 'upscal',
    'text-similarity', 'text-search', 'flux-', 'qwen-image', 'gpt-image',
    'seedream', 'wanx', 'kling', 'audio-preview',
)
_VISION_TOKENS = frozenset({
    'vl', 'vlm', 'vision', 'omni', 'multimodal', 'llava', 'pixtral', 'internvl',
    'gemini', 'claude', 'moondream', 'minicpm', 'o1', 'o3', 'o4',
})
_VISION_SUBSTRINGS = (
    'vision', '-vl', 'vl-', 'vlm', 'llava', 'pixtral', 'internvl', 'minicpm-v',
    'moondream', 'gpt-4o', 'gpt-4.1', 'gpt-4.5', 'gpt-5', 'gemini', 'claude',
    'glm-4v', 'glm-4.1v', 'glm-4.5v', 'glm-4.6v', 'qwen-vl', 'qwen2-vl',
    'qwen2.5-vl', 'qwen3-vl', 'kimi-vl', 'step-1v', 'doubao-vision', 'doubao-seed',
    'grok-4',
)


class _ModelsResponseError(Exception):
    """模型列表响应本身不可用（过大/非 JSON/缺 data）。"""


@dataclass
class ModelListResult:
    """模型列表拉取结果；error 为中文可读原因，永不包含 API Key。"""

    ok: bool
    models: list[str] = field(default_factory=list)
    error: str = ''
    capability: str = 'chat'


def normalize_models_endpoint(base_url) -> str:
    """把 API 基础地址归一成 OpenAI 兼容的 ``{base}/models``。"""
    base = str(base_url or '').strip().rstrip('/')
    if not base:
        return ''
    if base.endswith('/chat/completions'):
        base = base[:-len('/chat/completions')].rstrip('/')
    if base.endswith('/models'):
        return base
    return base + '/models'


def _redact_secret(text, secret) -> str:
    value = str(text or '')
    if secret and len(str(secret)) >= 3:
        value = value.replace(str(secret), '***')
    return _re.sub(r'(?i)(bearer\s+)[A-Za-z0-9._\-]{6,}', r'\1***', value)


def _config_secret_values(config) -> list[str]:
    """当前配置下需要从任何对外文本里抹掉的凭据（LLM key + 联网搜索 key）。"""
    values: list[str] = []
    key = str(getattr(config, 'api_key', '') or '').strip()
    if key:
        values.append(key)
    web = getattr(config, 'web_search', None)
    if web is not None:
        try:
            resolver = getattr(web, 'resolve_api_key', None)
            web_key = str(resolver() or '') if callable(resolver) else ''
        except Exception:
            web_key = ''
        if not web_key:
            web_key = str(getattr(web, 'api_key', '') or '')
        web_key = web_key.strip()
        if web_key:
            values.append(web_key)
    return values


def redact_config_secrets(text, config) -> str:
    """防御纵深：任何 surfaced 给用户的错误文本都不得包含凭据。"""
    value = str(text or '')
    for secret in _config_secret_values(config):
        value = _redact_secret(value, secret)
    return _redact_secret(value, '')


def _friendly_http_message(code, detail: str = '', *, reason: str = '') -> str:
    """把常见 HTTP 状态映射成可执行的中文前缀，保留状态码与脱敏后的细节。"""
    detail = str(detail or '').strip()
    reason = str(reason or '').strip()
    if '拒绝重定向' in reason:
        return ('API 地址要求重定向到其他主机或降级协议，已拒绝发送 API Key；'
                '请直接填写最终 API 地址')
    try:
        status = int(code or 0)
    except (TypeError, ValueError):
        status = 0
    if status in (401, 403):
        base = f'API Key 无效或无权限（HTTP {status}），请检查「模型与 API」的密钥'
    elif status == 429:
        base = '请求过于频繁或额度不足（HTTP 429），请稍后重试'
    elif status >= 500:
        base = f'模型服务暂时不可用（HTTP {status}），请稍后重试'
    else:
        base = f'请求失败（HTTP {status}）' if status else 'Provider 请求失败'
    if detail and detail not in base:
        return f'{base}：{detail}'
    if not detail and reason and reason not in base:
        return f'{base}：{reason}'
    return base


def _header_value(headers, name: str) -> str:
    if headers is None:
        return ''
    try:
        getter = getattr(headers, 'getheader', None)
        if callable(getter):
            value = getter(name)
            if value:
                return str(value)
    except Exception:
        pass
    try:
        value = headers.get(name)
        if value:
            return str(value)
    except Exception:
        pass
    try:
        lowered = str(name).lower()
        for key, value in headers.items():
            if str(key).lower() == lowered:
                return str(value)
    except Exception:
        pass
    return ''


def _parse_retry_after(headers) -> float | None:
    raw = _header_value(headers, 'Retry-After').strip()
    if not raw:
        return None
    try:
        return max(0.0, min(3.0, float(raw)))
    except (TypeError, ValueError):
        return None


def _model_id_of(item) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in ('id', 'name', 'model'):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ''


def _model_vision_metadata(item) -> bool | None:
    """从返回项的可选元数据判断是否支持视觉；没有元数据返回 None。"""
    if not isinstance(item, dict):
        return None
    for key in ('vision', 'supports_vision', 'supports_image_input'):
        value = item.get(key)
        if isinstance(value, bool):
            return value
    caps = item.get('capabilities')
    if isinstance(caps, dict):
        for key in ('vision', 'image_input', 'image', 'multimodal'):
            value = caps.get(key)
            if isinstance(value, bool):
                return value
    elif isinstance(caps, list):
        lowered = {str(x).lower() for x in caps}
        if lowered & {'vision', 'image_input', 'image', 'multimodal', 'vl'}:
            return True
        if lowered and lowered <= {'chat', 'text', 'completion', 'completions'}:
            return False
    arch = item.get('architecture')
    modality = None
    if isinstance(arch, dict):
        modality = arch.get('modality') or arch.get('input_modalities')
    if modality is None:
        modality = item.get('modalities') or item.get('input_modalities')
    if isinstance(modality, dict):
        modality = modality.get('input')
    if isinstance(modality, str):
        low = modality.lower()
        if 'image' in low or 'vision' in low or 'multimodal' in low:
            return True
        if 'text' in low:
            return False
    if isinstance(modality, (list, tuple)):
        values = [str(x).lower() for x in modality]
        if any('image' in value or 'vision' in value for value in values):
            return True
        if values and all('text' in value for value in values):
            return False
    return None


def _model_is_non_chat(item, model_id: str) -> bool:
    if isinstance(item, dict):
        for key in ('type', 'model_type', 'task'):
            value = str(item.get(key) or '').strip().lower()
            if value in ('embedding', 'embeddings', 'tts', 'asr', 'audio', 'image',
                         'images', 'video', 'moderation', 'rerank', 'transcription',
                         'speech'):
                return True
        caps = item.get('capabilities')
        if isinstance(caps, list):
            lowered = {str(x).lower() for x in caps}
            non_chat = {'embedding', 'embeddings', 'tts', 'asr', 'audio', 'image',
                        'video', 'moderation', 'rerank', 'transcription', 'speech'}
            if lowered and lowered <= non_chat:
                return True
    low = model_id.lower()
    tokens = {token for token in _re.split(r'[^a-z0-9]+', low) if token}
    if tokens & _NON_CHAT_TOKENS:
        return True
    return any(sub in low for sub in _NON_CHAT_SUBSTRINGS)


def _is_vision_model_id(model_id: str) -> bool:
    low = model_id.lower()
    tokens = {token for token in _re.split(r'[^a-z0-9]+', low) if token}
    if tokens & _VISION_TOKENS:
        return True
    for token in tokens:
        if len(token) >= 2 and token.endswith('v') and token[:-1].replace('.', '').isdigit():
            return True
    return any(sub in low for sub in _VISION_SUBSTRINGS)


def parse_models_payload(payload, capability: str = 'chat') -> list[str]:
    """解析 /models 响应并按能力过滤（chat=对话可用模型，vision=支持视觉的模型）。"""
    if isinstance(payload, dict):
        items = None
        for key in ('data', 'models'):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
        if items is None:
            raise _ModelsResponseError('模型列表返回格式异常：缺少 data 数组')
    elif isinstance(payload, list):
        items = payload
    else:
        raise _ModelsResponseError('模型列表返回格式异常：缺少 data 数组')
    want_vision = str(capability or '').strip().lower() == 'vision'
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        model_id = _model_id_of(item)
        if not model_id:
            continue
        key = model_id.lower()
        if key in seen:
            continue
        if _model_is_non_chat(item, model_id):
            continue
        if want_vision:
            metadata = _model_vision_metadata(item)
            if metadata is False:
                continue
            if metadata is not True and not _is_vision_model_id(model_id):
                continue
        seen.add(key)
        out.append(model_id)
        if len(out) >= MODELS_MAX_COUNT:
            break
    return out


def filter_models(models, capability: str = 'chat') -> list[str]:
    """按能力过滤模型 ID 列表（供 UI/测试直接使用）。"""
    return parse_models_payload(list(models or []), capability)


def _read_models_body(response) -> bytes:
    try:
        body = response.read(MODELS_MAX_BYTES + 1)
    except TypeError:
        body = response.read()
    if not isinstance(body, (bytes, bytearray)):
        body = str(body).encode('utf-8')
    body = bytes(body)
    if len(body) > MODELS_MAX_BYTES:
        limit_mb = MODELS_MAX_BYTES // (1024 * 1024)
        raise _ModelsResponseError(f'模型列表响应过大（超过 {limit_mb}MB），请更换 API 地址')
    return body


def _models_http_error(status: int) -> str:
    if status in (401, 403):
        return f'API Key 无效或无权限（HTTP {status}），请检查 API Key 是否正确'
    if status == 404:
        return '该 API 地址不支持模型列表（HTTP 404），请检查 API 地址是否正确'
    if status == 429:
        return '请求过于频繁（HTTP 429），请稍后再试'
    if status >= 500:
        return f'服务商暂时不可用（HTTP {status}），请稍后重试'
    return f'获取模型列表失败（HTTP {status}），请检查 API 地址与密钥'


def _models_timeout_error(timeout: float) -> str:
    return f'获取模型列表超时（{timeout:g} 秒），请检查网络或 API 地址'


def _is_timeout_reason(exc) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, 'reason', exc)
    if isinstance(reason, TimeoutError):
        return True
    text = str(reason).lower()
    return 'timed out' in text or 'timeout' in text


def fetch_model_list(config, *, capability: str = 'chat', timeout: float = MODELS_TIMEOUT) -> ModelListResult:
    """用当前配置（可来自设置页草稿）GET ``{base_url}/models``，不写任何配置、不打印 Key。"""
    capability = 'vision' if str(capability or '').strip().lower() == 'vision' else 'chat'
    base_url = str(getattr(config, 'base_url', '') or '').strip()
    api_key = str(getattr(config, 'api_key', '') or '').strip()
    if not api_key:
        return ModelListResult(False, [], '未配置 API Key：请先填写 API Key 再获取模型列表', capability)
    endpoint = normalize_models_endpoint(base_url)
    if not endpoint:
        return ModelListResult(False, [], 'API 地址无效：请先填写 API 地址', capability)
    try:
        parts = urllib.parse.urlsplit(endpoint)
        if (parts.scheme or '').lower() not in ('http', 'https') or not parts.hostname:
            return ModelListResult(
                False, [], 'API 地址无效：请填写以 http:// 或 https:// 开头的完整地址', capability)
    except ValueError:
        return ModelListResult(
            False, [], 'API 地址无效：请填写以 http:// 或 https:// 开头的完整地址', capability)
    try:
        timeout_value = float(timeout if timeout is not None else MODELS_TIMEOUT)
    except (TypeError, ValueError):
        timeout_value = MODELS_TIMEOUT
    if timeout_value <= 0:
        timeout_value = MODELS_TIMEOUT

    headers = build_browser_headers({'Accept': 'application/json'})
    headers['Authorization'] = f'Bearer {api_key}'
    req = urllib.request.Request(endpoint, headers=headers, method='GET')
    context = _make_ssl_context(bool(getattr(config, 'verify_ssl', True)))
    try:
        with _urlopen(req, timeout=timeout_value, context=context) as resp:
            status = int(getattr(resp, 'status', 200) or 200)
            body = _read_models_body(resp)
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:
            pass
        reason = str(getattr(exc, 'reason', '') or '')
        if int(getattr(exc, 'code', 0) or 0) in (301, 302, 303, 307, 308) or '拒绝重定向' in reason:
            msg = 'API 地址要求重定向到其他主机或降级协议，已拒绝发送 API Key；请直接填写最终 API 地址'
        else:
            msg = _models_http_error(int(getattr(exc, 'code', 0) or 0))
        return ModelListResult(False, [], _redact_secret(msg, api_key), capability)
    except _ModelsResponseError as exc:
        return ModelListResult(False, [], _redact_secret(str(exc), api_key), capability)
    except (TimeoutError, urllib.error.URLError) as exc:
        if _is_timeout_reason(exc):
            return ModelListResult(False, [], _models_timeout_error(timeout_value), capability)
        reason = getattr(exc, 'reason', exc)
        hint = _CERT_HINT if _is_cert_verify_error(reason) else ''
        msg = f'无法连接 API 地址，请检查网络与地址是否正确{hint}'
        return ModelListResult(False, [], _redact_secret(msg, api_key), capability)
    except ValueError as exc:
        return ModelListResult(
            False, [], f'API 地址无效：{_redact_secret(exc, api_key)}', capability)
    except (http.client.HTTPException, OSError) as exc:
        return ModelListResult(
            False, [], f'网络请求失败：{_redact_secret(exc, api_key)}', capability)
    except Exception as exc:
        return ModelListResult(
            False, [], f'获取模型列表失败：{_redact_secret(exc, api_key)}', capability)
    if status >= 400:
        return ModelListResult(False, [], _models_http_error(status), capability)
    try:
        payload = json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return ModelListResult(False, [], '模型列表返回格式异常：不是有效 JSON', capability)
    if isinstance(payload, dict) and payload.get('error'):
        err = payload['error']
        detail = err.get('message', '获取模型列表失败') if isinstance(err, dict) else str(err)
        return ModelListResult(
            False, [], f'获取模型列表失败：{_redact_secret(detail, api_key)}', capability)
    try:
        models = parse_models_payload(payload, capability)
    except _ModelsResponseError as exc:
        return ModelListResult(False, [], str(exc), capability)
    return ModelListResult(True, models, '', capability)

class ProviderError(RuntimeError):
    def __init__(self,message,status=None,retry_after=None):
        self.status=status
        self.retry_after=retry_after
        super().__init__(f'HTTP {status}: {message}' if status else message)

_SSE_EVENT_BOUNDARY = _re.compile(
    rb'\r\n\r\n|\r\n\n|\r\n\r|\n\r\n|\r\r\n|\n\n|\n\r|\r\r')


def _usage_int(value, default=0):
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        try:
            return int(value)
        except (ValueError, OverflowError):
            return default
    if isinstance(value, str):
        try:
            return int(float(value))
        except (ValueError, OverflowError):
            return default
    return default


def normalize_usage(raw) -> dict | None:
    """把 OpenAI / DeepSeek 的 usage 归一为稳定键集合的 dict。

    稳定键：prompt_tokens / completion_tokens / total_tokens / cached_tokens；
    附加键（reasoning_tokens 等）按存在情况保留。无有效 usage 返回 None。
    """
    if not isinstance(raw, dict) or not raw:
        return None
    details = raw.get('prompt_tokens_details')
    completion_details = raw.get('completion_tokens_details')
    hit = raw.get('prompt_cache_hit_tokens')
    miss = raw.get('prompt_cache_miss_tokens')
    prompt = raw.get('prompt_tokens')
    if prompt is None and (hit is not None or miss is not None):
        prompt = _usage_int(hit) + _usage_int(miss)
    completion = raw.get('completion_tokens')
    total = raw.get('total_tokens')
    if total is None and (prompt is not None or completion is not None):
        total = _usage_int(prompt) + _usage_int(completion)
    cached = None
    if isinstance(details, dict):
        cached = details.get('cached_tokens')
    if cached is None:
        cached = hit
    normalized = {
        'prompt_tokens': _usage_int(prompt),
        'completion_tokens': _usage_int(completion),
        'total_tokens': _usage_int(total),
        'cached_tokens': _usage_int(cached),
    }
    if isinstance(completion_details, dict) and completion_details.get('reasoning_tokens') is not None:
        normalized['reasoning_tokens'] = _usage_int(completion_details.get('reasoning_tokens'))
    elif raw.get('reasoning_tokens') is not None:
        normalized['reasoning_tokens'] = _usage_int(raw.get('reasoning_tokens'))
    for key, value in raw.items():
        if key in ('prompt_tokens', 'completion_tokens', 'total_tokens',
                   'prompt_tokens_details', 'completion_tokens_details', 'reasoning_tokens'):
            continue
        if key not in normalized:
            normalized[key] = value
    return normalized


class SSEParser:
    def __init__(self): self._buffer=b''; self.done=False; self.finish_reason=None; self.usage=None
    def feed_events(self,chunk:bytes):
        self._buffer+=chunk
        if len(self._buffer)>1024*1024: raise ProviderError('SSE 缓冲超过 1MB 上限（服务端未按事件分隔）')  # 审查 GLM-M5：防异常 provider 无界堆积
        out=[]
        while True:
            match=_SSE_EVENT_BOUNDARY.search(self._buffer)
            if not match: break
            event=self._buffer[:match.start()]; self._buffer=self._buffer[match.end():]; data=[]
            normalized=event.replace(b'\r\n',b'\n').replace(b'\r',b'\n')
            for line in normalized.split(b'\n'):
                if line and not line.startswith(b':') and line.startswith(b'data:'): data.append(line[5:].lstrip().decode('utf-8','replace'))
            if not data: continue
            payload_text='\n'.join(data).strip()
            if not payload_text: continue  # 空 data: 心跳行（部分 OpenAI 兼容服务用作 keepalive），跳过不解析——否则 json.loads('') 中止整条流（审查 DS-L20）
            if payload_text=='[DONE]': self.done=True; continue
            try: payload=json.loads(payload_text)
            except json.JSONDecodeError as exc: raise ProviderError('Provider 返回了无效 JSON') from exc
            if isinstance(payload,dict) and payload.get('error'):
                err=payload['error']; msg=err.get('message','Provider 返回错误') if isinstance(err,dict) else str(err); raise ProviderError(str(msg))
            if isinstance(payload,dict):
                raw_usage=payload.get('usage')
                if isinstance(raw_usage,dict) and raw_usage:
                    normalized=normalize_usage(raw_usage)
                    if normalized is not None: self.usage=normalized
            choices=payload.get('choices',[]) if isinstance(payload,dict) else []
            if choices and isinstance(choices[0],dict):
                delta=choices[0].get('delta',{}) or {}
                if not isinstance(delta,dict): delta={}
                # reasoning_content：DeepSeek/智谱等思考模型的思维链；reasoning：OpenRouter 等网关的同义字段
                reasoning=delta.get('reasoning_content') or delta.get('reasoning')
                event={'content':str(delta.get('content') or ''),'reasoning':reasoning if isinstance(reasoning,str) else '','finish_reason':choices[0].get('finish_reason')}
                if event['finish_reason']: self.finish_reason=event['finish_reason']
                if event['content'] or event['reasoning'] or event['finish_reason']: out.append(event)
        return out
    def feed(self,chunk:bytes):
        """兼容旧接口：只返回正文增量。"""
        return [e['content'] for e in self.feed_events(chunk) if e['content']]

@dataclass(frozen=True)
class StreamEvent:
    """流中的非正文事件：kind='reasoning' 思考过程增量；kind='status' 联网等进度提示。
    正文增量仍以 str 产出，旧调用方（只拼接 str）不受影响。"""
    kind: str
    text: str


_WEEKDAYS='一二三四五六日'

def _today_text():
    now=datetime.now(); return f"{now:%Y-%m-%d} 星期{_WEEKDAYS[now.weekday()]} {now:%H:%M}"

def _sends_thinking_param(config) -> bool:
    """auto 模式下仅对 DeepSeek 官方地址发送 thinking 参数，避免严格校验参数的服务报错。"""
    return getattr(config,'thinking','auto')!='auto' or 'deepseek.com' in str(config.base_url or '').lower()


_STREAM_USAGE_HOSTS=('deepseek.com','openai.com','openai.azure.com')

def _supports_stream_usage(config) -> bool:
    """仅对确认支持的官方主机发送 stream_options.include_usage，避免严格网关 400。"""
    try:
        endpoint=normalize_chat_endpoint(config.base_url,config.chat_path)
        host=(urllib.parse.urlsplit(endpoint).hostname or '').lower()
    except Exception:
        return False
    if not host: return False
    return any(host==suffix or host.endswith('.'+suffix) for suffix in _STREAM_USAGE_HOSTS)

def thinking_payload(config, *, force_disable=False) -> dict[str,Any]:
    """DeepSeek V4 格式：thinking={'type':enabled/disabled}，reasoning_effort=low/high/max。"""
    mode=getattr(config,'thinking','auto')
    if force_disable:
        return {'thinking':{'type':'disabled'}} if _sends_thinking_param(config) else {}
    if mode=='enabled':
        return {'thinking':{'type':'enabled'},'reasoning_effort':getattr(config,'reasoning_effort','high') or 'high'}
    if mode=='disabled':
        return {'thinking':{'type':'disabled'}}
    return {}

_WEB_TOOLS=[
    {'type':'function','function':{'name':'web_search','description':'用搜索引擎联网搜索，获取最新/实时信息。返回若干条标题、链接和摘要。','parameters':{'type':'object','properties':{'query':{'type':'string','description':'精炼的搜索关键词'}},'required':['query']}}},
    {'type':'function','function':{'name':'fetch_url','description':'读取指定网页的正文内容，用于搜索摘要不够详细时深入阅读。','parameters':{'type':'object','properties':{'url':{'type':'string','description':'要读取的网页地址（http/https）'}},'required':['url']}}},
]
_PLANNER_PROMPT=("你是联网检索助手，当前时间：{today}。请判断：回答用户最后一条消息，是否需要联网获取最新、实时或你不确定的事实信息"
    "（新闻、天气、价格、版本、赛事、政策、具体数据、某个人/产品/事件的现状等）。\n"
    "- 需要：调用 web_search 搜索，关键词要精炼，必要时换角度多搜几次；摘要信息不足时，可调用 fetch_url 阅读最相关的网页。\n"
    "- 不需要（闲聊、常识、写作、翻译、代码、情感陪伴等）：不要调用任何工具，直接回复「无需搜索」。\n"
    "你只负责收集资料，不要直接回答用户的问题。")
_CONTEXT_PROMPT=("【联网搜索结果】（当前时间：{today}；以下资料是刚刚联网获取的）\n\n{notes}\n\n"
    "请结合以上资料回答用户最新的问题：优先采用资料中的最新信息；资料与你已有知识冲突时以资料为准；资料不足以回答时如实说明。"
    "如果引用了资料，在回答末尾用「参考来源」简短列出对应链接。")
_MAX_RESEARCH_ROUNDS=3
_MAX_CALLS_PER_ROUND=4
_MAX_NOTES_CHARS=24000
#: 非流式规划请求的短超时（秒）：用户等很久才发现"要不要搜"太慢。
_PLANNER_TIMEOUT_CAP=12.0
#: 整个检索阶段（多轮工具调用）的总墙钟预算（秒）。
_RESEARCH_BUDGET_SECONDS=25.0
#: 规划阶段单次检索/读网页工具的网络超时上限。
_RESEARCH_NET_TIMEOUT_CAP=20.0

_CLOCK_QUERY_PATTERNS=(
    _re.compile(r'(?:请问|那)?(?:现在|当前|目前)?(?:是)?(?:几点|几点钟|几点几分)(?:了|啦|呀|呢|啊)?'),
    _re.compile(r'(?:现在|当前|目前)(?:是)?(?:什么)?(?:时间|日期)(?:了|啦|呢|啊)?'),
    _re.compile(r'(?:今天|今日)(?:是)?(?:几号|几日|几月几[号日]|星期几|周几|礼拜几|什么日期|什么日子|哪天)(?:了|啦|呀|呢|啊)?'),
    _re.compile(r'(?:今天|今日)?(?:是)?(?:星期几|周几|礼拜几)(?:了|啦|呀|呢|啊)?'),
    _re.compile(r'(?:今天|今日)(?:是)?(?:星期|周|礼拜)[一二三四五六日天1-7]'),
    _re.compile(r'(?:hello[, ]*)?what time is it(?: now)?'),
    _re.compile(r"(?:hello[, ]*)?what(?:'s| is) the time(?: now)?"),
    _re.compile(r'(?:the )?current (?:time|date)'),
    _re.compile(r"(?:what(?:'s| is) )?today's (?:date|day)"),
    _re.compile(r"what(?:'s| is) (?:the )?date(?: today| is it| is today)?"),
    _re.compile(r"what(?:'s| is) (?:the )?day(?: today| is it| is today)?"),
    _re.compile(r'what (?:date|day) is (?:it|today)'),
    _re.compile(r'(?:time|date) now'),
)
_EXTERNAL_INFO_KEYWORDS=('天气','气温','温度','预报','新闻','股市','股价','汇率','比分','赛程','油价','金价','航班','weather','forecast','news','stock','price','exchange')


def _is_local_clock_query(text) -> bool:
    """纯询问当前时间/日期/星期的问题：本地时间已注入，跳过联网规划。

    保守匹配：出现天气/新闻/股价等外部信息词，或句子不像纯时钟日历问答，一律
    返回 False，让它照常走检索。
    """
    raw=str(text or '').strip().lower()
    if not raw or len(raw)>40:
        return False
    if any(word in raw for word in _EXTERNAL_INFO_KEYWORDS):
        return False
    normalized=raw.rstrip('？?。.!！,，~～ ')
    if not normalized:
        return False
    return any(pattern.fullmatch(normalized) for pattern in _CLOCK_QUERY_PATTERNS)


def _last_user_text(messages) -> str:
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get('role') == 'user':
            text = _text_of(message.get('content'))
            # PromptBuilder 会把 <memory_context>（当前时间/记忆）与 <external_memory>
            # 追加在用户原文后面；语音对话还会追加 <time_context>。判断「纯时间/日期
            # 问题」只看用户原话部分。
            for marker in ('<memory_context>', '<external_memory>', '<time_context>',
                           '<external_content'):
                index = text.find(marker)
                if index >= 0:
                    text = text[:index]
            return text.strip()
    return ''


def _is_transient_provider_error(exc) -> bool:
    status=getattr(exc,'status',None)
    if status in (429,502,503,504):
        return True
    if status is not None:
        return False
    text=str(exc).lower()
    return ('网络连接失败' in text or '网络请求失败' in text or 'timed out' in text
            or 'timeout' in text or 'connection reset' in text)


def _retry_delay(exc, attempt: int) -> float:
    retry_after=getattr(exc,'retry_after',None) if exc is not None else None
    if retry_after is not None:
        try:
            return max(0.0,min(3.0,float(retry_after)))
        except (TypeError,ValueError):
            pass
    return (0.5,1.2)[min(max(0,attempt),1)]


def _with_timeout(config, timeout: float):
    try:
        return replace(config,timeout=float(timeout))
    except Exception:
        return config


def _parse_json_completion(raw: bytes, config, usage_holder=None):
    """非 SSE 的 Chat Completions JSON 响应 → 流式事件序列。

    逐项产出 ``(yield_item, is_content, is_reasoning)``，让 ``_stream_answer``
    复用同一套正文/思考/错误处理逻辑。"""
    try:
        data=json.loads(raw.decode('utf-8','replace'))
    except (ValueError,UnicodeError) as exc:
        raise ProviderError('Provider 返回了无效 JSON') from exc
    if isinstance(data,dict) and data.get('error'):
        err=data['error']
        msg=str(err.get('message','Provider 返回错误') if isinstance(err,dict) else err)
        raise ProviderError(redact_config_secrets(msg,config))
    if not isinstance(data,dict):
        raise ProviderError('Provider 返回格式不符合 Chat Completions')
    raw_usage=data.get('usage')
    if usage_holder is not None and isinstance(raw_usage,dict) and raw_usage:
        normalized=normalize_usage(raw_usage)
        if normalized is not None:
            usage_holder.append(normalized)
    choices=data.get('choices') or []
    if not choices or not isinstance(choices[0],dict):
        raise ProviderError('Provider 返回格式不符合 Chat Completions')
    message=choices[0].get('message') or {}
    if not isinstance(message,dict):
        message={}
    reasoning=message.get('reasoning_content') or message.get('reasoning') or ''
    if isinstance(reasoning,str) and reasoning:
        yield StreamEvent('reasoning',reasoning),False,True
    content=message.get('content')
    if isinstance(content,list):
        content=_text_of(content)
    if content:
        yield str(content),True,False

def _text_of(content) -> str:
    if isinstance(content,str): return content
    if isinstance(content,list):
        parts=[]
        for item in content:
            if isinstance(item,dict) and item.get('type')=='text': parts.append(str(item.get('text','')))
            elif isinstance(item,dict) and item.get('type')=='image_url': parts.append('[图片]')
        return '\n'.join(parts)
    return str(content or '')

def _recent_dialogue(messages, limit=6, max_chars=2000):
    out=[]
    for m in messages:
        if not isinstance(m,dict) or m.get('role') not in ('user','assistant'): continue
        text=_text_of(m.get('content')).strip()
        if text: out.append({'role':m['role'],'content':text[-max_chars:]})
    out=out[-limit:]
    while out and out[0]['role']!='user': out.pop(0)
    return out

def inject_search_context(messages, notes: str):
    """把检索资料并入首条 system 消息（无 system 时插到最前），不改动原列表。"""
    block=_CONTEXT_PROMPT.format(today=_today_text(),notes=notes)
    messages=[dict(m) if isinstance(m,dict) else m for m in messages]
    if messages and isinstance(messages[0],dict) and messages[0].get('role')=='system' and isinstance(messages[0].get('content'),str):
        messages[0]['content']=(messages[0]['content'].rstrip()+'\n\n'+block).strip()
    else:
        messages.insert(0,{'role':'system','content':block})
    return messages


class OpenAICompatibleProvider:
    def __init__(self, pool=None):
        self._pool = pool if pool is not None else _HTTP_POOL

    def close(self):
        try: self._pool.close_all()
        except Exception: pass

    def shutdown(self):
        self.close()

    @staticmethod
    def _provider_error_from_http(code, reason, raw_body, api_key='', retry_after=None,
                                  extra_secrets=()):
        detail = raw_body.decode('utf-8','replace') if isinstance(raw_body, (bytes, bytearray)) else str(raw_body or '')
        detail = _safe_error_detail(detail) if detail.strip() else str(reason or 'Provider 请求失败')
        detail = _redact_secret(detail, api_key)
        for secret in extra_secrets or ():
            detail = _redact_secret(detail, secret)
        msg = _friendly_http_message(code, detail, reason=str(reason or ''))
        msg = _redact_secret(msg, api_key)
        for secret in extra_secrets or ():
            msg = _redact_secret(msg, secret)
        return ProviderError(msg, code, retry_after=retry_after)

    def _open_pooled(self, endpoint, body, headers, config, context, ssl_key):
        parts=urllib.parse.urlsplit(endpoint)
        scheme=(parts.scheme or '').lower()
        host=parts.hostname
        port=parts.port or (443 if scheme=='https' else 80)
        path=parts.path or '/'
        if parts.query: path += '?' + parts.query
        pool=self._pool
        timeout=config.timeout

        def _checkout(reuse):
            return pool.checkout(scheme, host, port, ssl_context=context, timeout=timeout, ssl_key=ssl_key, reuse=reuse)

        def _send(pooled):
            pooled.conn.request('POST', path, body=body, headers=headers)
            return pooled.conn.getresponse()

        try:
            pooled=_checkout(True)
        except (http.client.HTTPException, OSError):
            raise _PoolFallback
        reused=pooled.reused
        try:
            raw=_send(pooled)
        except (http.client.HTTPException, OSError):
            pooled.close()
            if not reused:
                raise _PoolFallback
            try:
                pooled=_checkout(False)
            except (http.client.HTTPException, OSError):
                raise _PoolFallback
            try:
                raw=_send(pooled)
            except (http.client.HTTPException, OSError):
                pooled.close()
                raise _PoolFallback
        except Exception:
            pooled.close()
            raise
        status=getattr(raw,'status',None)
        if status is not None and 300 <= status < 400:
            try: raw.close()
            except Exception: pass
            pooled.close()
            raise _PoolFallback
        if status is not None and status >= 400:
            raw_body=b''
            try: raw_body=raw.read(2048)
            except Exception: pass
            retry_after=_parse_retry_after(getattr(raw,'headers',None))
            try: raw.close()
            except Exception: pass
            pooled.close()
            raise self._provider_error_from_http(
                status, getattr(raw,'reason',''), raw_body,
                api_key=str(getattr(config,'api_key','') or ''),
                retry_after=retry_after,
                extra_secrets=_config_secret_values(config))
        return PooledHTTPResponse(pooled, raw, url=endpoint)

    def warmup(self, config, *, timeout=None) -> bool:
        """后台预热一条到端点的连接（TCP + TLS 握手）并放回空闲池。

        代理/不可池化场景或任何异常返回 False，不抛出。
        """
        try:
            endpoint=normalize_chat_endpoint(config.base_url,config.chat_path)
            if not _pool_eligible(endpoint):
                return False
            parts=urllib.parse.urlsplit(endpoint)
            scheme=(parts.scheme or '').lower()
            host=parts.hostname
            if scheme not in ('http','https') or not host:
                return False
            port=parts.port or (443 if scheme=='https' else 80)
            context=_make_ssl_context(config.verify_ssl) if scheme=='https' else None
            wait=timeout if timeout is not None else getattr(config,'timeout',60.0)
            pooled=self._pool.checkout(scheme, host, port, ssl_context=context,
                                       timeout=wait, ssl_key=bool(config.verify_ssl), reuse=True)
            if getattr(pooled.conn, 'sock', None) is None:
                pooled.close()
                return False
            return bool(pooled.release())
        except Exception:
            return False

    def _open(self,payload,config,accept):
        endpoint=normalize_chat_endpoint(config.base_url,config.chat_path)
        headers=build_browser_headers({'Content-Type':'application/json','Accept':accept})
        if config.api_key: headers['Authorization']=f'Bearer {config.api_key}'
        body=json.dumps(payload,ensure_ascii=False).encode('utf-8')
        req=urllib.request.Request(endpoint,data=body,headers=headers,method='POST')
        context=_make_ssl_context(config.verify_ssl)
        if _pool_eligible(endpoint):
            try:
                return self._open_pooled(endpoint,body,headers,config,context,bool(config.verify_ssl))
            except _PoolFallback:
                pass
        try: return _urlopen(req,timeout=config.timeout,context=context)
        except urllib.error.HTTPError as exc:
            try: detail=exc.read(2048).decode('utf-8','replace')
            except Exception: detail=''
            reason=str(getattr(exc,'reason','') or '')
            retry_after=_parse_retry_after(getattr(exc,'headers',None))
            msg_detail=_safe_error_detail(detail) if detail.strip() else (reason or 'Provider 请求失败')
            msg=_friendly_http_message(getattr(exc,'code',0),msg_detail,reason=reason)
            msg=redact_config_secrets(msg,config)
            raise ProviderError(msg,getattr(exc,'code',None),retry_after=retry_after) from exc
        except urllib.error.URLError as exc:
            reason=exc.reason; hint=_CERT_HINT if _is_cert_verify_error(reason) else ''
            msg=redact_config_secrets(f'网络连接失败：{reason}{hint}',config)
            raise ProviderError(msg) from exc
        except ValueError as exc:
            raise ProviderError(redact_config_secrets(f'API 地址无效：{exc}',config)) from exc
        except (http.client.HTTPException, OSError) as exc:
            raise ProviderError(redact_config_secrets(f'网络请求失败：{exc}',config)) from exc

    def stream(self,messages:list[dict[str,Any]],config:ProviderConfig,cancel_event:threading.Event,response_holder:list|None=None,usage_holder:list|None=None)->Iterator[str]:
        web=getattr(config,'web_search',None)
        if web is not None and getattr(web,'enabled',False) and not cancel_event.is_set():
            if not _is_local_clock_query(_last_user_text(messages)):
                notes=yield from self._research(messages,config,cancel_event,response_holder)
                if cancel_event.is_set(): return
                if notes:
                    messages=inject_search_context(messages,notes)
                    yield StreamEvent('status','已获取联网资料，正在组织回答…')
        yield from self._stream_answer(messages,config,cancel_event,response_holder,usage_holder)

    def _stream_answer(self,messages,config,cancel_event,response_holder,usage_holder=None):
        payload:dict[str,Any]={'model':config.model,'messages':messages,'stream':True,'temperature':config.temperature,'max_tokens':config.max_tokens}
        payload.update(thinking_payload(config))
        if _supports_stream_usage(config):
            payload['stream_options']={'include_usage':True}
        max_attempts=3
        for attempt in range(max_attempts):
            if cancel_event.is_set(): return
            emitted=False
            response=None
            try:
                response=self._open(payload,config,'text/event-stream')
                if response_holder is not None:
                    response_holder.append(response)
                try:
                    for item in self._consume_stream(response,config,cancel_event,usage_holder):
                        emitted=True
                        yield item
                finally:
                    try: response.close()
                    except Exception: pass
                return
            except ProviderError as exc:
                if cancel_event.is_set(): return
                if emitted or attempt>=max_attempts-1 or not _is_transient_provider_error(exc):
                    raise
                delay=_retry_delay(exc,attempt)
                if cancel_event.wait(delay): return
            except (OSError,http.client.HTTPException,TimeoutError) as exc:
                if cancel_event.is_set(): return
                if emitted or attempt>=max_attempts-1:
                    raise ProviderError(redact_config_secrets(f'网络请求失败：{exc}',config)) from exc
                if cancel_event.wait(_retry_delay(None,attempt)): return

    def _consume_stream(self,response,config,cancel_event,usage_holder):
        json_mode=False
        parser=SSEParser(); got_content=False; got_reasoning=False
        json_buffer=bytearray()
        while not cancel_event.is_set():
            chunk=response.read(4096)
            if not chunk: break
            if json_mode:
                json_buffer.extend(chunk)
                if len(json_buffer)>8*1024*1024:
                    raise ProviderError('Provider 响应过大')
                continue
            if not got_content and not got_reasoning and not parser._buffer:
                stripped=bytes(chunk).lstrip()
                if not stripped:
                    continue
                if stripped[:1] in (b'{', b'['):
                    json_mode=True
                    json_buffer.extend(chunk)
                    continue
            try:
                events=parser.feed_events(chunk)
            except ProviderError as exc:
                raise ProviderError(redact_config_secrets(str(exc),config),getattr(exc,'status',None)) from exc
            for event in events:
                if cancel_event.is_set(): return
                if event['reasoning']:
                    got_reasoning=True; yield StreamEvent('reasoning',event['reasoning'])
                if event['content']:
                    got_content=True; yield event['content']
            if parser.done: break
        if json_mode:
            if cancel_event.is_set(): return
            for item,is_content,is_reasoning in _parse_json_completion(bytes(json_buffer),config,usage_holder):
                if cancel_event.is_set(): return
                if is_content: got_content=True
                if is_reasoning: got_reasoning=True
                yield item
        if got_reasoning and not got_content and parser.finish_reason=='length' and not cancel_event.is_set():
            raise ProviderError(f'深度思考用完了「最大输出 Token」（当前 {config.max_tokens}），还没来得及给出回答。请在 AI 设置 → 生成参数里调大（建议 8192 以上）。')
        if usage_holder is not None and parser.usage is not None and not cancel_event.is_set():
            usage_holder.append(dict(parser.usage))

    def _complete_json(self,payload,config,response_holder):
        response=self._open(payload,config,'application/json')
        if response_holder is not None: response_holder.append(response)
        try: raw=response.read(4*1024*1024)
        finally:
            try: response.close()
            except Exception: pass
        try: data=json.loads(raw.decode('utf-8','replace'))
        except ValueError as exc: raise ProviderError('Provider 返回了无效 JSON') from exc
        if isinstance(data,dict) and data.get('error'):
            err=data['error']; msg=str(err.get('message','Provider 返回错误') if isinstance(err,dict) else err)
            raise ProviderError(redact_config_secrets(msg,config))
        try:
            choice=data['choices'][0]
            message=choice['message'] or {}
        except (KeyError,IndexError,TypeError) as exc: raise ProviderError('Provider 返回格式不符合 Chat Completions') from exc
        finish_reason=choice.get('finish_reason') if isinstance(choice,dict) else None
        if finish_reason and isinstance(message,dict):
            message={**message,'finish_reason':finish_reason}
        return message

    def _run_tool(self,name,args,web,config,timeout):
        """执行一次工具调用 → (给模型的结果文本, 是否成功, 状态提示列表)。"""
        from . import web_search as ws_mod
        if name=='web_search':
            query=str(args.get('query','')).strip()
            status=[f'🔍 正在搜索：{query}']
            try:
                results=ws_mod.search(query,web,timeout=timeout,verify_ssl=config.verify_ssl)
            except ws_mod.WebSearchError as exc:
                text=f'搜索「{query}」失败：{exc}'; return text,False,status+['　'+text]
            return ws_mod.format_results(query,results),bool(results),status+[f'　找到 {len(results)} 条结果']
        if name=='fetch_url':
            url=str(args.get('url','')).strip()
            status=[f'📄 正在阅读：{url}']
            try:
                text=ws_mod.fetch_page_text(url,timeout=timeout,verify_ssl=config.verify_ssl)
            except ws_mod.WebSearchError as exc:
                text=f'读取网页 {url} 失败：{exc}'; return text,False,status+['　'+text]
            return f'网页 {url} 的内容：\n{text}',True,status
        return f'未知工具：{name}',False,[]

    def _research(self,messages,config,cancel_event,response_holder):
        """检索阶段：非思考模式 + 工具调用，让模型决定搜什么；返回整理好的资料文本（不需要搜索时为空串）。

        单独走一轮非思考请求，而不是在正式回答里挂 tools：DeepSeek 思考模式带 tools 时
        要求回传历史所有轮次的 reasoning_content（缺失即 400），而会话历史并不保存思维链。"""
        web=config.web_search
        dialogue=_recent_dialogue(messages)
        if not dialogue: return ''
        tools=_WEB_TOOLS if getattr(web,'fetch_pages',True) else _WEB_TOOLS[:1]
        planner=[{'role':'system','content':_PLANNER_PROMPT.format(today=_today_text())},*dialogue]
        notes=[]; used=0; searched=False
        deadline=time.monotonic()+_RESEARCH_BUDGET_SECONDS
        base_timeout=max(1.0,float(config.timeout))
        net_timeout=max(5.0,min(base_timeout,_RESEARCH_NET_TIMEOUT_CAP))
        yield StreamEvent('status','正在判断是否需要联网…')
        for round_no in range(_MAX_RESEARCH_ROUNDS):
            if cancel_event.is_set(): return ''
            remaining=deadline-time.monotonic()
            if remaining<=0.5:
                break
            planner_timeout=max(1.0,min(base_timeout,_PLANNER_TIMEOUT_CAP,remaining))
            planner_config=_with_timeout(config,planner_timeout)
            payload={'model':config.model,'messages':planner,'tools':tools,'tool_choice':'auto','stream':False,'max_tokens':1024,'temperature':0.3}
            payload.update(thinking_payload(config,force_disable=True))
            try: msg=self._complete_json(payload,planner_config,response_holder)
            except ProviderError as exc:
                if cancel_event.is_set(): return ''
                if round_no==0:
                    detail=redact_config_secrets(str(exc),config)
                    yield StreamEvent('status',f'联网检索不可用（{detail}），将直接回答')
                    return ''
                break
            calls=[c for c in (msg.get('tool_calls') or []) if isinstance(c,dict) and isinstance(c.get('function'),dict)][:_MAX_CALLS_PER_ROUND]
            if not calls: break
            searched=True
            assistant={'role':'assistant','content':msg.get('content') or '','tool_calls':calls}
            if msg.get('reasoning_content'): assistant['reasoning_content']=msg['reasoning_content']
            planner.append(assistant)
            for call in calls:
                if cancel_event.is_set(): return ''
                remaining=deadline-time.monotonic()
                if remaining<=0.5: break
                fn=call['function']
                try: args=json.loads(fn.get('arguments') or '{}')
                except ValueError: args={}
                tool_timeout=max(1.0,min(net_timeout,remaining))
                text,ok,status=self._run_tool(str(fn.get('name','')),args if isinstance(args,dict) else {},web,config,tool_timeout)
                for line in status: yield StreamEvent('status',line)
                if ok and used<_MAX_NOTES_CHARS:
                    notes.append(text[:_MAX_NOTES_CHARS-used]); used+=len(notes[-1])
                planner.append({'role':'tool','tool_call_id':str(call.get('id','')),'content':text})
            if deadline-time.monotonic()<=0.5:
                break
        if not searched:
            yield StreamEvent('status','无需联网，直接回答')
        return '\n\n---\n\n'.join(notes)

def _safe_error_detail(raw):
    try:
        data=json.loads(raw)
        if isinstance(data,dict) and isinstance(data.get('error'),dict): return str(data['error'].get('message','Provider 请求失败'))
    except Exception: pass
    return ' '.join(raw.split())[:300] or 'Provider 请求失败'
