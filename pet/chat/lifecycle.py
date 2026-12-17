"""聊天窗的收口生命周期：关闭即销毁。

Modern（``widgets.py``）与 Classic（``legacy_widgets.py``）两套聊天窗的布局互不
相干，但「关掉就把窗口树还给系统」这条收口语义必须逐位一致，所以集中在这里。

背景（用户实机反馈「AI 对话窗口关闭后占用的内存不返还」）：两套窗口此前都是
**进程级缓存单例**——``closeEvent`` 只 ``hide()`` 不销毁，``PetInstance`` 一直
持有引用，于是关窗后整棵控件树 + 会话气泡 + ChatService 常驻到进程结束。反复
开关不涨（探针证实不是泄漏），但一次开窗的驻留再也不还。

两条硬约束：

* **不许带着在飞 worker 一起死**：``ChatService`` 的 worker 是 ``QThread``，
  运行中被销毁会让进程直接崩（``service.shutdown`` 的 docstring 记着同款）。
  关闭时先 ``stop()``，仍有余下的 worker 就等它们的 ``finished`` 再删。
* **销毁只排一次**：X / Esc / ``reject`` / ``append_look_sync`` 之外的多条收口
  路径都会走到 ``QDialog.done()``，重复 ``deleteLater`` 虽无害但会让「谁负责
  收口」变模糊，所以用实例标记钉一次。
"""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import Qt

_ISOLATED_WORKERS: set = set()
_ISOLATED_LOCK = threading.Lock()


def _worker_running(worker) -> bool:
    """worker 是否仍在运行；服务/线程对象已销毁时按「不在运行」处理。"""
    is_running = getattr(worker, "isRunning", None)
    if callable(is_running):
        try:
            return bool(is_running())
        except RuntimeError:
            return False
    running = getattr(worker, "running", None)
    try:
        return bool(running() if callable(running) else running)
    except RuntimeError:
        return False


def _has_running_workers(service) -> bool:
    """服务里还有没有没退出的 worker（含已 stop 但线程仍在校尾的）。

    服务对象可能已随窗口销毁（``RuntimeError``），或测试替身没有这个方法——
    两种情形都按「没有在飞 worker」处理，绝不让清理路径抛异常。
    """
    check = getattr(service, "has_running_workers", None)
    if callable(check):
        try:
            return bool(check())
        except RuntimeError:
            return False
    busy = getattr(service, "busy", False)
    try:
        if bool(busy() if callable(busy) else busy):
            return True
    except RuntimeError:
        return False
    workers = getattr(service, "_workers", None)
    if workers is not None:
        return any(_worker_running(worker) for worker in list(workers))
    return False


def _detach_service(service) -> None:
    """销毁前先摘线：worker 已发但未投递的排队信号不许再进即将消失的对象。"""
    detach = getattr(service, "detach", None)
    if callable(detach):
        try:
            detach()
        except RuntimeError:
            pass


def _release_now(window, service) -> None:
    _detach_service(service)
    try:
        window.deleteLater()
    except RuntimeError:
        pass


def _window_released(window) -> bool:
    try:
        return bool(getattr(window, "_released", False))
    except RuntimeError:
        return True


def _maybe_release(window, service) -> None:
    """统一的释放闸门：仍有运行中 worker 就等着，全部退出才真正销毁窗口。"""
    if _window_released(window):
        return
    if _has_running_workers(service):
        return
    try:
        window._released = True
    except RuntimeError:
        return
    _release_now(window, service)


def release_window_when_idle(window, service) -> None:
    """关窗即销毁：没有在飞 worker 立刻 deleteLater，否则等 worker 退出再删。"""
    if getattr(window, "_release_scheduled", False):
        return
    window._release_scheduled = True
    if not _has_running_workers(service):
        _maybe_release(window, service)
        return
    for worker in list(getattr(service, "_workers", None) or ()):
        try:
            worker.finished.connect(
                lambda w=window, s=service: _maybe_release(w, s),
                Qt.ConnectionType.QueuedConnection,
            )
        except (AttributeError, RuntimeError):
            pass
    # 连上之后再复查一次：worker 可能恰好在「判定忙碌」和「建立连接」之间退出，
    # 那时 finished 已经发过了，没人再叫醒我们。
    _maybe_release(window, service)


def _discard_isolated_worker(worker) -> None:
    with _ISOLATED_LOCK:
        _ISOLATED_WORKERS.discard(worker)


def _isolate_worker(service, worker) -> None:
    """把超时仍未退出的 worker 从服务摘出并保活到它自己结束。

    宿主窗口/气泡即将销毁时，QThread 不能随父对象一起被析构（运行中析构直接
    崩进程）。模块级强引用保证 QThread 的 Python 包装对象与 C++ 对象都活到
    ``finished``；摘出 ``service._workers`` 避免服务销毁时连带销毁它。
    """
    with _ISOLATED_LOCK:
        _ISOLATED_WORKERS.add(worker)
    try:
        worker.finished.connect(
            lambda w=worker: _discard_isolated_worker(w),
            Qt.ConnectionType.QueuedConnection,
        )
    except (AttributeError, RuntimeError):
        pass
    workers = getattr(service, "_workers", None)
    if workers is not None:
        try:
            workers.discard(worker)
        except (AttributeError, RuntimeError):
            pass
    if getattr(service, "_worker", None) is worker:
        service._worker = None
        if hasattr(service, "_cancel"):
            service._cancel = None
    if not _worker_running(worker):
        _discard_isolated_worker(worker)


def detach_and_wait_service(service, *, timeout_ms: int = 1500) -> bool:
    """停止并摘线，等待运行中 worker 退出；超时未退出的隔离保活。

    返回 True 表示全部 worker 已退出，False 表示仍有 worker 被隔离等待收尾。
    用于隐藏但可能复用的气泡（``quick_chat``）：关闭时先摘线防止排队信号进
    隐藏对象，再等 worker 退出；确实等不到就交给模块级保活，绝不让 QThread
    随宿主销毁。
    """
    _detach_service(service)
    deadline = time.monotonic() + max(0.0, float(timeout_ms) / 1000.0)
    for worker in list(getattr(service, "_workers", None) or ()):
        if not _worker_running(worker):
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        wait = getattr(worker, "wait", None)
        if callable(wait):
            try:
                wait(max(1, int(remaining * 1000)))
            except (RuntimeError, TypeError):
                pass
    if not _has_running_workers(service):
        return True
    isolated = False
    for worker in list(getattr(service, "_workers", None) or ()):
        if _worker_running(worker):
            _isolate_worker(service, worker)
            isolated = True
    return not isolated and not _has_running_workers(service)


def rearm_service(service) -> None:
    """复用被关闭时摘线的服务：清除旧请求态并恢复信号投递。"""
    if not getattr(service, "_detached", False):
        return
    service._detached = False
    if hasattr(service, "_request_id"):
        service._request_id = None
    worker = getattr(service, "_worker", None)
    if worker is not None and not _worker_running(worker):
        service._worker = None
        if hasattr(service, "_cancel"):
            service._cancel = None
