# -*- coding: utf-8 -*-
"""语音对话启动服务编排器 + 右下角逐项进度弹窗的数据源。

固定五步各自独立检查（只读现有 status API，不启动/不杀任何外部进程）：
① 语音模块/开关 ② LLM+豆包密钥 ③ 语音识别服务（云=密钥；本地=manager.status）
④ TTS 后端（云=密钥；本地=目录/exe/api_v2 + manager.status）
⑤ 显卡探测（hw_cache_ready，在飞=探测中）。

轮询：``scheduler``（宿主注入 QTimer 适配器 / 测试注入 fake）每 500ms 触发，
直到全部步骤进入终态（ok|warn|fail|skip）或超过 ``timeout_ms``（默认 90s；
本地 Qwen3-ASR / GPT-SoVITS 模型冷加载可能超过 20s）。终态结果逐项缓存，
不重复打 status。

收尾：
- 全部终态且无 fail/warn → 写 config ``voice_chat_startup_dialog_seen=True`` 并调用
  ``dismiss``（宿主关闭右下角弹窗，弹窗自动消失）；
- 语音模块未激活/语音对话未开启导致全 skip → 不写首启标记、不视为成功，仍调用
  ``dismiss`` 让宿主清理（宿主据此不展示「全部就绪」）；
- 有 fail/warn → 不 dismiss、不置首启标记；每步 ``action="settings"``，宿主把
  ``on_click`` / ``open_settings`` 挂到通知点击上（复用 system_notify on_click），
  文案统一带「缺少 X：去设置安装/配置」。

仅首启：``should_show()`` 在未见标记时为 True；已见标记后仅在有 fail/warn 时重新
给出可见提示（全 ok 不再弹）；语音模块未激活/未开启时始终不展示。
"""
from __future__ import annotations

import logging
import os
import time

from . import feature_activation as feature_activation_mod
from . import tts_secrets
from . import voice_factory

log = logging.getLogger(__name__)

STEP_IDS = ("voice", "keys", "asr", "tts", "gpu")
STEP_LABELS = {
    "voice": "语音对话开关",
    "keys": "模型与语音密钥",
    "asr": "语音识别服务",
    "tts": "语音合成服务",
    "gpu": "显卡探测",
}
TERMINAL_STATES = frozenset({"ok", "warn", "fail", "skip"})
SETTINGS_ACTION = "settings"
MISSING_SUFFIX = "去设置安装/配置"

POLL_INTERVAL_MS = 500
# 本地 Qwen3-ASR 冷加载实测 12–38 秒（2026-12-19 日志），GPT-SoVITS 约 18 秒；
# 25 秒会在模型仍在加载时误判超时，放宽到 90 秒覆盖冷启动。
TIMEOUT_MS = 90000

#: 启动服务气泡里每一项的短状态标记（与设置页通知的标记同口径）
STEP_STATE_MARKS = {"ok": "✓", "warn": "⚠", "fail": "✗", "pending": "…", "skip": "·"}


def _clip_detail(text: str, limit: int = 42) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)] + "…"


def format_progress_lines(steps) -> list[str]:
    """把编排步骤渲染成启动气泡里的服务清单（跳过项不占行）。"""
    lines: list[str] = []
    for step in steps or ():
        if not isinstance(step, dict):
            continue
        state = str(step.get("state") or "pending")
        if state == "skip":
            continue
        label = str(step.get("label") or step.get("id") or "").strip()
        detail = str(step.get("detail") or "").strip()
        mark = STEP_STATE_MARKS.get(state, "·")
        if state == "ok":
            lines.append(f"{mark} {label}")
        elif state == "pending":
            lines.append(f"{mark} {label}：{_clip_detail(detail or '正在启动…')}")
        else:
            lines.append(f"{mark} {label}：{_clip_detail(detail or state, 52)}")
    return lines


def format_progress_summary(steps) -> str:
    """启动气泡进度行：正在启动的服务数 / 待处理数 / 全部就绪。"""
    relevant = [
        step for step in (steps or ())
        if isinstance(step, dict) and str(step.get("state") or "") != "skip"
    ]
    if not relevant:
        return ""
    pending = sum(1 for s in relevant if s.get("state") == "pending")
    problems = sum(1 for s in relevant if s.get("state") in ("fail", "warn"))
    done = sum(1 for s in relevant if s.get("state") == "ok")
    if problems:
        return f"有 {problems} 项需要处理，点击打开设置"
    if pending:
        return f"正在启动语音服务（{done}/{len(relevant)} 项已完成）"
    return "✓ 全部服务已就绪"

_SECRET_LLM = "voice_chat/llm_key"
_SECRET_DOUBAO = "voice_chat/doubao_key"

_VOICE_SERVICE_UNSET = object()


class _QtPollScheduler:
    """默认 QTimer 轮询适配器（宿主未注入 scheduler 时使用）。"""

    def __init__(self):
        self._timer = None

    def start(self, interval_ms, callback):
        self.stop()
        from PySide6.QtCore import QTimer

        timer = QTimer()
        timer.timeout.connect(callback)
        timer.start(int(interval_ms))
        self._timer = timer

    def stop(self):
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.stop()


class StartupOrchestrator:
    """启动步骤编排器：开始即检查一次，未终态则按 scheduler 轮询到终态/超时。"""

    def __init__(
        self,
        config,
        *,
        tts_manager=None,
        asr_manager=None,
        voice_service=_VOICE_SERVICE_UNSET,
        voice_error="",
        notify=None,
        open_settings=None,
        scheduler=None,
        dismiss=None,
        poll_interval_ms: int = POLL_INTERVAL_MS,
        timeout_ms: int = TIMEOUT_MS,
        clock=None,
        secrets=None,
    ):
        self.config = config
        self._tts_manager = tts_manager
        self._asr_manager = asr_manager
        self._voice_service = voice_service
        self._voice_error = str(voice_error or "")
        self._notify = notify
        self._open_settings = open_settings
        self._dismiss = dismiss
        self._scheduler = scheduler if scheduler is not None else _QtPollScheduler()
        self._poll_interval_ms = max(1, int(poll_interval_ms))
        self._timeout_ms = max(1, int(timeout_ms))
        self._clock = clock if callable(clock) else time.monotonic
        self._secrets = secrets if secrets is not None else tts_secrets

        self.steps = [
            {
                "id": sid,
                "label": STEP_LABELS[sid],
                "state": "pending",
                "detail": "",
                "action": None,
            }
            for sid in STEP_IDS
        ]
        self._terminal = {}
        self._last_notified = {}
        self._notify_handle = None
        self._started = False
        self._stopped = False
        self._finished = False
        self._succeeded = False
        self._dismissed = False
        self._started_at = None
        self._polls = 0

    # ------------------------------------------------------------ 对外契约
    def start(self):
        """开始编排：立即检查一次；未完成则启动 500ms 轮询并返回当前快照。"""
        if self._started:
            return self.snapshot()
        self._started = True
        self._started_at = float(self._clock())
        self._tick()
        if not self._finished:
            self._apply_visibility_hint()
            self._start_scheduler()
        return self.snapshot()

    def poll(self):
        """手动推进一次（测试/宿主显式驱动；定时器回调走同一 _tick）。"""
        self._tick()
        return self.snapshot()

    def stop(self):
        """停止轮询定时器（退出/取消时调用；重复调用安全）。"""
        self._stopped = True
        self._stop_scheduler()

    def snapshot(self):
        return {
            "steps": [dict(step) for step in self.steps],
            "finished": self._finished,
            "succeeded": self._succeeded,
            "needs_attention": self.needs_attention(),
            "should_show": self.should_show(),
        }

    def needs_attention(self):
        """是否存在 fail/warn（需要保留汇总弹窗并给「去设置」出路）。"""
        return any(step["state"] in ("fail", "warn") for step in self.steps)

    def all_skipped(self):
        """是否所有步骤都因语音未启用/模块未激活而跳过（无任何检查项）。"""
        return all(step["state"] == "skip" for step in self.steps)

    def is_finished(self):
        return self._finished

    def should_show(self):
        """是否应展示启动进度气泡。

        语音模块激活且语音对话开启时：启动检查期间**每次都展示**（列清哪些服务
        正在启动，全部就绪后由宿主收起）；收尾成功后返回 False；存在 fail/warn
        时终态仍为 True，让气泡保留汇总可点击去设置。模块未激活/语音关闭
        （全 skip）时不展示。
        """
        if self._enabled_gate():
            return False
        if self._finished:
            return self.needs_attention()
        return True

    def summary_text(self):
        """失败/警告汇总文案（供持久通知正文或行内展示）。"""
        lines = [
            step["detail"] or step["label"]
            for step in self.steps
            if step["state"] in ("fail", "warn")
        ]
        return "；".join(lines)

    def failure_items(self):
        """失败/警告步骤明细（供主动配置弹窗收集缺项）。"""
        return [
            dict(step) for step in self.steps
            if step["state"] in ("fail", "warn")
        ]

    def open_settings(self):
        """「去设置」出路：调用宿主注入的 open_settings（点击通知/汇总动作）。"""
        if not callable(self._open_settings):
            return False
        try:
            self._open_settings()
            return True
        except Exception:
            log.exception("打开语音对话设置失败")
            return False

    def on_click(self):
        """通知点击回调别名（宿主接到 system_notify on_click / 弹窗点击）。"""
        return self.open_settings()

    def dismiss(self):
        """手动关闭通知（宿主退出清理时可用）。"""
        self._dismiss_toast()

    # ------------------------------------------------------------ 轮询/状态机
    def _start_scheduler(self):
        try:
            self._scheduler.start(self._poll_interval_ms, self._on_timer)
        except Exception:
            log.exception("启动进度轮询定时器失败")

    def _stop_scheduler(self):
        try:
            self._scheduler.stop()
        except Exception:
            log.exception("停止进度轮询定时器失败")

    def _apply_visibility_hint(self):
        """首启但全部待定（如本地服务启动中）时先发一次当前进度，让弹窗有内容。"""
        for step in self.steps:
            if step["state"] == "pending" and step["id"] not in self._last_notified:
                self._emit(step)

    def _on_timer(self):
        try:
            self._tick()
        except Exception:
            log.exception("启动进度轮询异常")

    def _tick(self):
        if self._finished or self._stopped:
            return
        self._polls += 1
        now = float(self._clock())
        elapsed_ms = 0.0 if self._started_at is None else max(0.0, (now - self._started_at) * 1000.0)
        timed_out = elapsed_ms >= self._timeout_ms
        for step in self.steps:
            sid = step["id"]
            if sid in self._terminal:
                continue
            if timed_out:
                result = (
                    "fail",
                    f"启动超时：{step['detail'] or step['label']}（{MISSING_SUFFIX}）",
                    SETTINGS_ACTION,
                )
            else:
                try:
                    result = self._evaluate(sid)
                except Exception as exc:  # noqa: BLE001 - 单步异常降级为失败不崩
                    log.exception("启动检查步骤 %s 异常", sid)
                    result = (
                        "fail",
                        f"检查失败：{type(exc).__name__}: {exc}（{MISSING_SUFFIX}）",
                        SETTINGS_ACTION,
                    )
            self._apply(sid, result)
        if all(step["state"] in TERMINAL_STATES for step in self.steps):
            self._finalize()

    def _apply(self, sid, result):
        state, detail, action = result
        if state not in TERMINAL_STATES and state != "pending":
            state = "fail"
        detail = str(detail or "")
        if state != "pending":
            action = action if action in (SETTINGS_ACTION, None) else SETTINGS_ACTION
        else:
            action = None
        step = self._step(sid)
        changed = (step["state"], step["detail"], step["action"]) != (state, detail, action)
        step["state"] = state
        step["detail"] = detail
        step["action"] = action
        if state in TERMINAL_STATES:
            self._terminal[sid] = (state, detail, action)
        if changed:
            self._emit(step)

    def _emit(self, step):
        if not self.should_show():
            return
        key = (step["state"], step["detail"])
        if self._last_notified.get(step["id"]) == key:
            return
        self._last_notified[step["id"]] = key
        if not callable(self._notify):
            return
        try:
            handle = self._notify(step["label"], step["state"], step["detail"])
        except Exception:  # noqa: BLE001 - 通知失败不影响编排
            log.exception("发送启动进度通知失败")
            return
        if handle is not None and callable(getattr(handle, "dismiss", None)):
            self._notify_handle = handle

    def _finalize(self):
        self._finished = True
        self._stop_scheduler()
        if self.needs_attention():
            self._succeeded = False
            return
        if self.all_skipped():
            # 语音未启用/模块未激活：不算成功、不写首启标记，仅收掉宿主弹窗。
            self._succeeded = False
            self._dismiss_toast()
            return
        self._succeeded = True
        self._mark_seen()
        self._dismiss_toast()

    def _mark_seen(self):
        try:
            if bool(self.config.get("voice_chat_startup_dialog_seen", False)):
                return
            setter = getattr(self.config, "set", None)
            if callable(setter):
                setter("voice_chat_startup_dialog_seen", True)
            saver = getattr(self.config, "save", None)
            if callable(saver):
                saver()
        except Exception:
            log.exception("写入启动弹窗首启标记失败")

    def _dismiss_toast(self):
        if self._dismissed:
            return
        self._dismissed = True
        if callable(self._dismiss):
            try:
                self._dismiss()
            except Exception:
                log.exception("关闭启动进度通知失败")
            return
        handle = self._notify_handle
        self._notify_handle = None
        if handle is not None:
            try:
                handle.dismiss()
            except Exception:
                log.exception("关闭启动进度通知句柄失败")

    def _step(self, sid):
        for step in self.steps:
            if step["id"] == sid:
                return step
        raise KeyError(sid)

    # ------------------------------------------------------------ 步骤检查
    def _evaluate(self, sid):
        if sid == "voice":
            return self._check_voice()
        if sid == "keys":
            return self._check_keys()
        if sid == "asr":
            return self._check_asr()
        if sid == "tts":
            return self._check_tts()
        if sid == "gpu":
            return self._check_gpu()
        return ("skip", "未知步骤", None)

    def _module_active(self):
        try:
            return bool(feature_activation_mod.is_active("voice_chat"))
        except Exception:
            log.exception("查询语音对话模块激活状态失败")
            return False

    def _enabled_gate(self):
        if not self._module_active():
            return "语音对话模块未启用"
        try:
            enabled = bool(self.config.get("voice_chat_enabled", False))
        except Exception:
            enabled = False
        if not enabled:
            return "语音对话未开启"
        return ""

    def _check_voice(self):
        gate = self._enabled_gate()
        if gate:
            return ("skip", gate, None)
        if self._voice_service is _VOICE_SERVICE_UNSET:
            return ("ok", "语音对话已开启", None)
        if self._voice_service is None:
            reason = self._voice_error.strip()
            if reason:
                if reason.startswith("语音对话"):
                    detail = reason
                else:
                    detail = f"语音对话服务启动失败：{reason}"
                return ("fail", f"{detail}（{MISSING_SUFFIX}）", SETTINGS_ACTION)
            return ("fail", f"语音对话服务未启动：{MISSING_SUFFIX}", SETTINGS_ACTION)
        service = self._voice_service
        status = {}
        getter = getattr(service, "status", None)
        if callable(getter):
            try:
                data = getter()
                if isinstance(data, dict):
                    status = data
            except Exception as exc:  # noqa: BLE001 - 状态查询失败降级为失败
                return (
                    "fail",
                    f"语音对话服务状态查询失败：{type(exc).__name__}: {exc}（{MISSING_SUFFIX}）",
                    SETTINGS_ACTION,
                )
        state = str(status.get("state") or getattr(service, "state", "") or "").strip().lower()
        last_error = str(status.get("last_error") or "").strip()
        if last_error:
            return (
                "fail",
                f"语音对话服务启动失败：{last_error}（{MISSING_SUFFIX}）",
                SETTINGS_ACTION,
            )
        if state in ("idle", "stopped", "failed", "error"):
            return (
                "fail",
                f"语音对话服务未启动（{state}）：{MISSING_SUFFIX}",
                SETTINGS_ACTION,
            )
        return ("ok", "语音对话已开启", None)

    def _secret(self, key):
        try:
            return str(self._secrets.get(key) or "").strip()
        except Exception:
            log.exception("读取密钥失败")
            return ""

    def _resolve_backend(self):
        try:
            backend = voice_factory.resolve_tts_backend(
                self.config, log=lambda *_args: None)
        except Exception:
            log.exception("解析合成后端失败")
            backend = self.config.get("voice_chat_tts_backend") or "doubao_cloud"
        backend = str(backend or "").strip().lower()
        return backend or "doubao_cloud"

    def _asr_backend(self):
        try:
            backend = voice_factory.resolve_asr_backend(
                self.config, log=lambda *_args: None)
        except Exception:
            log.exception("解析识别后端失败")
            try:
                backend = self.config.get("voice_chat_asr_backend") or "doubao_cloud"
            except Exception:
                backend = "doubao_cloud"
        backend = str(backend or "").strip().lower()
        return backend or "doubao_cloud"

    def _llm_key(self):
        try:
            return voice_factory.resolve_llm_key(self.config, secrets=self._secrets)
        except Exception:
            log.exception("解析模型密钥失败")
            return self._secret(_SECRET_LLM)

    def _check_keys(self):
        gate = self._enabled_gate()
        if gate:
            return ("skip", gate, None)
        missing = []
        if not self._llm_key():
            missing.append(" LLM 密钥")
        needs_doubao = (
            self._asr_backend() == "doubao_cloud"
            or self._resolve_backend() == "doubao_cloud"
        )
        if needs_doubao and not self._secret(_SECRET_DOUBAO):
            missing.append("豆包云密钥")
        if missing:
            detail = "；".join(f"缺少{name}：{MISSING_SUFFIX}" for name in missing)
            return ("fail", detail, SETTINGS_ACTION)
        return ("ok", "密钥已配置", None)

    def _check_asr(self):
        gate = self._enabled_gate()
        if gate:
            return ("skip", gate, None)
        backend = self._asr_backend()
        if backend == "doubao_cloud":
            if not self._secret(_SECRET_DOUBAO):
                return ("fail", f"缺少豆包云密钥：{MISSING_SUFFIX}", SETTINGS_ACTION)
            return ("ok", "豆包云识别已配置", None)
        manager = self._asr_manager_for()
        if manager is None:
            return ("fail", f"本地语音识别服务不可用：{MISSING_SUFFIX}", SETTINGS_ACTION)
        try:
            status = manager.status()
        except Exception as exc:  # noqa: BLE001 - 状态查询失败降级为失败
            return (
                "fail",
                f"本地语音识别服务状态查询失败：{type(exc).__name__}: {exc}（{MISSING_SUFFIX}）",
                SETTINGS_ACTION,
            )
        status = status if isinstance(status, dict) else {}
        state = str(status.get("state") or "").strip().lower()
        if state == "running":
            return ("ok", "本地语音识别服务已就绪", None)
        if state == "starting":
            return ("pending", "正在启动本地语音识别服务…", None)
        reason = str(status.get("reason") or "").strip()
        if state in ("not_installed", "model_missing", "failed", "probe_failed"):
            base = {
                "not_installed": "本地语音识别服务未安装",
                "model_missing": "本地语音识别模型未下载",
                "failed": "本地语音识别服务启动失败",
                "probe_failed": "本地语音识别服务探测失败",
            }[state]
            detail = f"{base}：{reason}" if reason else base
            return ("fail", f"{detail}（{MISSING_SUFFIX}）", SETTINGS_ACTION)
        if state == "stopped":
            base = "本地语音识别服务未启动"
            if reason:
                base = f"{base}：{reason}"
            if bool(self.config.get("voice_chat_asr_autostart", True)):
                return (
                    "fail",
                    f"{base}；去设置安装/启动（{MISSING_SUFFIX}）",
                    SETTINGS_ACTION,
                )
            return (
                "fail",
                f"{base}：{MISSING_SUFFIX}",
                SETTINGS_ACTION,
            )
        return ("pending", "等待本地语音识别服务启动…", None)

    def _asr_manager_for(self):
        if self._asr_manager is not None and getattr(self, "_asr_manager_key", None) is None:
            return self._asr_manager
        try:
            from realtime_voice_chat.asr_service import (
                LocalAsrServiceManager,
                state_file_name_for_backend,
            )

            backend = self._asr_backend()
            service_dir = str(self.config.get("voice_chat_asr_service_dir") or "").strip()
            url = (
                str(self.config.get("voice_chat_asr_url") or "").strip()
                or voice_factory.default_local_asr_url(backend)
            )
            model_dir = str(self.config.get("voice_chat_asr_model_dir") or "").strip()
            device = str(self.config.get("voice_chat_asr_device") or "auto").strip() or "auto"
            base_dir = getattr(self.config, "dir", None)
            status_path = (
                os.path.join(str(base_dir), state_file_name_for_backend(backend))
                if base_dir else ""
            )
            key = (backend, service_dir, url, model_dir, device, status_path)
            if self._asr_manager is not None and getattr(self, "_asr_manager_key", None) == key:
                return self._asr_manager
            self._asr_manager = LocalAsrServiceManager(
                service_dir=service_dir,
                url=url,
                status_path=status_path,
                model_dir=model_dir,
                model="",
                device=device,
                config_dir=str(base_dir) if base_dir else "",
                backend=backend,
                log=lambda *_args: None,
            )
            self._asr_manager_key = key
        except Exception:
            log.exception("构造本地语音识别服务状态管理器失败")
            return None
        return self._asr_manager

    def _check_tts(self):
        gate = self._enabled_gate()
        if gate:
            return ("skip", gate, None)
        backend = self._resolve_backend()
        if backend != "gpt_sovits":
            if not self._secret(_SECRET_DOUBAO):
                return ("fail", f"缺少豆包云密钥：{MISSING_SUFFIX}", SETTINGS_ACTION)
            return ("ok", "豆包云合成已配置", None)

        ref_audio = str(self.config.get("voice_chat_tts_ref_audio") or "").strip()
        if not ref_audio:
            return ("fail", f"缺少参考音频：{MISSING_SUFFIX}", SETTINGS_ACTION)
        manager = self._tts_manager_for()
        if manager is None:
            return ("fail", f"缺少 GPT-SoVITS 安装目录：{MISSING_SUFFIX}", SETTINGS_ACTION)
        try:
            status = manager.status()
        except Exception as exc:  # noqa: BLE001 - 状态查询失败降级为失败
            return (
                "fail",
                f"本地合成服务状态查询失败：{type(exc).__name__}: {exc}（{MISSING_SUFFIX}）",
                SETTINGS_ACTION,
            )
        status = status if isinstance(status, dict) else {}
        state = str(status.get("state") or "").strip().lower()
        if state == "running":
            owned = bool(status.get("owned"))
            detail = ("本地合成服务已就绪（由桌宠启动）" if owned
                      else "本地合成服务已就绪（外部启动，桌宠不会关闭它）")
            return ("ok", detail, None)
        if state == "starting":
            return ("pending", "正在启动本地合成服务…", None)
        problem = self._tts_path_problem()
        if problem:
            return ("fail", f"{problem}：{MISSING_SUFFIX}", SETTINGS_ACTION)
        if state == "failed":
            reason = str(status.get("reason") or "").strip()
            detail = f"本地合成服务启动失败：{reason}" if reason else "本地合成服务启动失败"
            return ("fail", f"{detail}：{MISSING_SUFFIX}", SETTINGS_ACTION)
        if not bool(self.config.get("voice_chat_tts_autostart", True)):
            return ("fail", f"本地合成服务未运行：{MISSING_SUFFIX}", SETTINGS_ACTION)
        return ("pending", "等待本地合成服务启动…", None)

    def _tts_service_dir(self) -> str:
        raw = str(self.config.get("voice_chat_tts_service_dir") or "").strip()
        if raw:
            return raw
        try:
            from .service_pack_host import resolve_tts_service_dir

            return resolve_tts_service_dir(self.config)
        except Exception:
            log.debug("解析本地 TTS 服务包目录失败", exc_info=True)
            return ""

    def _tts_manager_for(self):
        if self._tts_manager is not None:
            return self._tts_manager
        try:
            from realtime_voice_chat.tts_service import GptSovitsServiceManager

            service_dir = self._tts_service_dir()
            url = str(
                self.config.get("voice_chat_tts_url") or "http://127.0.0.1:9880"
            ).strip()
            base_dir = getattr(self.config, "dir", None)
            status_path = (
                str(os.path.join(str(base_dir), "voice-tts-service.json"))
                if base_dir else ""
            )
            self._tts_manager = GptSovitsServiceManager(
                service_dir=service_dir,
                url=url,
                status_path=status_path,
                log=lambda *_args: None,
            )
        except Exception:
            log.exception("构造本地合成服务状态管理器失败")
            return None
        return self._tts_manager

    def _tts_path_problem(self):
        service_dir = self._tts_service_dir()
        if not service_dir or not os.path.isdir(service_dir):
            return "缺少 GPT-SoVITS 安装目录"
        exe_name = "python.exe" if os.name == "nt" else "python"
        exe = os.path.join(service_dir, "runtime", exe_name)
        if not os.path.isfile(exe):
            return "缺少 runtime\\python.exe" if os.name == "nt" else "缺少 runtime/python"
        script = os.path.join(service_dir, "api_v2.py")
        if not os.path.isfile(script):
            return "缺少 api_v2.py"
        return ""

    def _check_gpu(self):
        gate = self._enabled_gate()
        if gate:
            return ("skip", gate, None)
        try:
            ready = bool(voice_factory.hw_cache_ready(self.config))
        except Exception:
            ready = False
        if ready:
            name = str(self.config.get("voice_chat_hw_gpu_name") or "").strip()
            try:
                vram = int(self.config.get("voice_chat_hw_vram_mb", -1))
            except (TypeError, ValueError):
                vram = 0
            if name:
                detail = f"显卡探测完成：{name}"
                if vram > 0:
                    detail += f"（{vram} MB）"
            else:
                detail = "显卡探测完成（未检测到满足条件的 NVIDIA 显卡）"
            return ("ok", detail, None)
        inflight = getattr(voice_factory, "_HW_PROBE_INFLIGHT", ()) or ()
        try:
            active = id(self.config) in inflight
        except Exception:
            active = False
        if active:
            return ("pending", "正在探测显卡…", None)
        return ("skip", "显卡尚未探测（首次启用语音对话时自动探测）", None)
