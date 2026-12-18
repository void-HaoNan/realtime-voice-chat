from __future__ import annotations
import threading
import uuid
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)
from .models import ChatSettings, ProviderConfig, SecretStore
from .providers import test_connection
from .themes import CHAT_UI_STYLE_LABELS, CHAT_UI_VIEW_ASPECT, theme_names
from .utils import _safe_emit

# 本对话框只读写经典风格的 chat_background 键（肥鱼版 DeepSeek 走主设置窗的
# modern_chat_background），所以裁切入口按单一风格标注名称；名字取自 themes 的
# 单一来源，不在本模块重复字面量。
_CLASSIC_STYLE_LABEL = CHAT_UI_STYLE_LABELS['classic']


class ChatSettingsDialog(QDialog):
    """旧版独立 AI 对话设置对话框（legacy / compat）。

    已由 ``ModernSettingsDialog`` 的「AI 与对话」「模型与 API」域取代，不再接入任何菜单/
    托盘入口；类本体保留给既有测试与旧调用方兼容，行为保持不变。

    支持多 Provider / API 列表：可以在一个对话框里维护多套模型服务配置，
    通过下拉框快速切换当前要使用/编辑的 API；保存后 active_provider 会切到
    下拉框当前选中的那一项。

    测试连接在 Python daemon 线程中执行真实请求，通过本对象的 Signal
    排队回主线程更新界面——不用 QThread，避免线程对象被提前销毁导致的
    "Destroyed while thread is still running" 崩溃（多次连续测试时偶发）。
    """
    _test_done = Signal(bool, str)
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.settings = config.chat_settings()
        p = self.settings.active_config
        self._test_thread = None
        self._provider_drafts: dict[str, dict] = {}
        self._provider_dirty_fields: set[str] = set()
        self._deleted_provider_ids: set[str] = set()
        self._added_provider_ids: set[str] = set()
        self._loading_provider = False
        self._prompt_dirty = False
        self._system_notify_dirty = False
        self._bg_dirty = False
        self._test_done.connect(self._on_test_done)
        self.setWindowTitle('AI 对话设置')

        # API 列表：管理多套 Provider，快速切换当前 API
        self.provider_combo = QComboBox()
        self.provider_combo.setMinimumWidth(220)
        for pid, provider in self.settings.providers.items():
            self.provider_combo.addItem(self._provider_label(provider), pid)
        idx = self.provider_combo.findData(self.settings.active_provider)
        if idx >= 0:
            self.provider_combo.setCurrentIndex(idx)
        self.add_provider_btn = QPushButton('添加')
        self.add_provider_btn.setToolTip('复制当前 API 配置为一份新配置，便于填不同的地址/模型/Key')
        self.delete_provider_btn = QPushButton('删除')
        self.delete_provider_btn.setToolTip('删除当前选中的 API 配置；至少保留一个')
        provider_row = QWidget()
        provider_lay = QHBoxLayout(provider_row)
        provider_lay.setContentsMargins(0, 0, 0, 0)
        provider_lay.setSpacing(6)
        provider_lay.addWidget(self.provider_combo, 1)
        provider_lay.addWidget(self.add_provider_btn)
        provider_lay.addWidget(self.delete_provider_btn)

        form = QFormLayout()
        self.name = QLineEdit(p.name)
        self.url = QLineEdit(p.base_url)
        self.model = QLineEdit(p.model)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText('留空表示不修改已保存的 Key')
        self.key_hint = QLabel(self._key_status(p))
        self.key_hint.setObjectName('key-hint')
        self.key_hint.setWordWrap(True)
        self.prompt = QPlainTextEdit(self.settings.default_system_prompt)
        self.prompt.setMinimumHeight(120)
        self.prompt.textChanged.connect(self._on_prompt_edited)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setValue(int(p.timeout))
        self.temp = QDoubleSpinBox()
        self.temp.setRange(0, 2)
        self.temp.setSingleStep(.1)
        self.temp.setValue(p.temperature)
        self.tokens = QSpinBox()
        self.tokens.setRange(1, 32768)
        self.tokens.setValue(p.max_tokens)
        # 视觉模型（看看屏幕）：默认同聊天模型推导；取消勾选可手填（如免费 glm-4.6v-flash）
        self.vmodel = QLineEdit(p.vision_model)
        self.vmodel.setPlaceholderText('留空自动推导；免费视觉可用智谱 glm-4.6v-flash')
        self.vsame = QCheckBox('视觉模型同聊天模型（ds 文本模型自动换 vision-exp；GLM/Kimi 等多模态直接复用）')
        self.vsame.setChecked(p.vision_same_as_chat)
        self.vurl = QLineEdit(p.vision_base_url)
        self.vurl.setPlaceholderText('视觉 API 地址（留空复用聊天地址；GLM 填 https://open.bigmodel.cn/api/paas/v4）')
        self.vkey = QLineEdit()
        self.vkey.setEchoMode(QLineEdit.EchoMode.Password)
        self.vkey.setPlaceholderText('视觉 API Key（留空复用聊天 Key）')
        _vextra = [self.vmodel, self.vurl, self.vkey]
        def _vtoggle(c):
            for w in _vextra:
                w.setEnabled(not c)
        _vtoggle(p.vision_same_as_chat)
        self.vsame.toggled.connect(_vtoggle)
        # 聊天背景：纯色 / 内置主题 / 自定义图片 + 裁切取景
        self._bg_keys = [k for k, _ in theme_names()]
        self.bg_mode = QComboBox()
        self.bg_mode.addItems(['纯色（奶油）'] + [n for _, n in theme_names()] + ['自定义图片…'])
        cur = str(config.get('chat_background', '') or '')
        self.bg = QLineEdit(cur if cur and not cur.startswith('builtin:') else '')
        self.bg.setPlaceholderText('自定义图片路径，或点浏览选图')
        self.bg_btn = QPushButton('浏览…')
        self.bg_btn.clicked.connect(self._pick_bg)
        bg_row = QWidget()
        bg_lay = QHBoxLayout(bg_row)
        bg_lay.setContentsMargins(0, 0, 0, 0)
        bg_lay.addWidget(self.bg)
        bg_lay.addWidget(self.bg_btn)
        # 显式父对象：无父时 setVisible(True) 会瞬时建顶层原生窗口，慢机/远程桌面
        # 可能闪一下（下面 addWidget 之后才真正入布局）。
        self.crop_btn = QPushButton(f'裁切取景（{_CLASSIC_STYLE_LABEL}）…', self)
        self.crop_btn.clicked.connect(self._crop_bg)
        # contain/stretch 下取景框被渲染路径整体忽略（见 themes.py 的 fill 语义）；
        # 本对话框没有填充方式控件，直接按配置里的经典风格填充值决定入口是否可见。
        self.crop_btn.setVisible(str(config.get('chat_background_fill', 'cover') or 'cover') == 'cover')
        bgmode_row = QWidget()
        bgm_lay = QHBoxLayout(bgmode_row)
        bgm_lay.setContentsMargins(0, 0, 0, 0)
        bgm_lay.addWidget(self.bg_mode)
        bgm_lay.addWidget(self.crop_btn)
        theme_idx = self._bg_keys.index(cur[8:]) + 1 if cur.startswith('builtin:') and cur[8:] in self._bg_keys else None
        self.bg_mode.setCurrentIndex(0 if not cur else (theme_idx if theme_idx is not None else len(self._bg_keys) + 1))
        self.bg_row = bg_row
        bg_row.setVisible(bool(cur) and theme_idx is None)
        self.bg_mode.currentIndexChanged.connect(lambda i: bg_row.setVisible(i == len(self._bg_keys) + 1))
        self.bg_mode.currentIndexChanged.connect(self._on_bg_edited)
        self.bg.textChanged.connect(self._on_bg_edited)
        self.skip_ssl = QCheckBox('跳过 SSL 证书验证（开着代理/梯子、本地网关或自签名证书时勾选）')
        self.skip_ssl.setChecked(not p.verify_ssl)
        self.system_notify_check = QCheckBox('对话完成 / 生成失败 / 需要授权时，在桌面右下角弹系统通知')
        self.system_notify_check.setChecked(bool(config.get("system_notifications_enabled", True)))
        self.system_notify_check.toggled.connect(self._on_system_notify_toggled)

        form.insertRow(0, 'API 列表', provider_row)
        for label, w in [('Provider 名称', self.name), ('API 地址', self.url),
                         ('模型', self.model), ('', self.vsame), ('视觉模型', self.vmodel), ('视觉 API 地址', self.vurl), ('视觉 API Key', self.vkey),
                         ('API Key', self.key), ('', self.key_hint),
                         ('系统通知', self.system_notify_check),
                         ('System Prompt', self.prompt),
                         ('聊天背景', bgmode_row), ('', bg_row),
                         ('超时（秒）', self.timeout), ('Temperature', self.temp),
                         ('Max Tokens', self.tokens)]:
            form.addRow(label, w)
        form.addRow(self.skip_ssl)
        self.result = QLabel('')
        self.result.setWordWrap(True)
        self.test = QPushButton('测试连接')
        self.test.clicked.connect(self._run_test)
        save = QPushButton('保存')
        save.clicked.connect(self.save)
        buttons = QHBoxLayout()
        buttons.addWidget(self.test)
        buttons.addStretch(1)
        buttons.addWidget(save)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.result)
        layout.addLayout(buttons)

        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.add_provider_btn.clicked.connect(self._add_provider)
        self.delete_provider_btn.clicked.connect(self._delete_provider)
        self.name.textChanged.connect(lambda *_: self._mark_provider_dirty('name'))
        self.url.textChanged.connect(lambda *_: self._mark_provider_dirty('base_url'))
        self.model.textChanged.connect(lambda *_: self._mark_provider_dirty('model'))
        self.key.textChanged.connect(lambda *_: self._mark_provider_dirty('key'))
        self.timeout.valueChanged.connect(lambda *_: self._mark_provider_dirty('timeout'))
        self.temp.valueChanged.connect(lambda *_: self._mark_provider_dirty('temperature'))
        self.tokens.valueChanged.connect(lambda *_: self._mark_provider_dirty('max_tokens'))
        self.vmodel.textChanged.connect(lambda *_: self._mark_provider_dirty('vision_model'))
        self.vsame.toggled.connect(lambda *_: self._mark_provider_dirty('vision_same_as_chat'))
        self.vurl.textChanged.connect(lambda *_: self._mark_provider_dirty('vision_base_url'))
        self.vkey.textChanged.connect(lambda *_: self._mark_provider_dirty('vision_key'))
        self.skip_ssl.toggled.connect(lambda *_: self._mark_provider_dirty('verify_ssl'))
        self._update_provider_buttons()

    # ---------------------------------------------------------------- provider 列表
    def _on_prompt_edited(self, *_args) -> None:
        self._prompt_dirty = True

    def _on_system_notify_toggled(self, *_args) -> None:
        self._system_notify_dirty = True

    def _on_bg_edited(self, *_args) -> None:
        self._bg_dirty = True

    def _mark_provider_dirty(self, field: str) -> None:
        if not self._loading_provider:
            self._provider_dirty_fields.add(field)

    @staticmethod
    def _provider_label(p) -> str:
        name = str(p.name or p.provider_id)
        model = str(p.model or '').strip()
        return f'{name} · {model}' if model else name

    def _capture_current_draft(self) -> None:
        """把当前表单里真正改过的字段保存到草稿，未编辑字段不落草稿（脏写原则）。"""
        pid = self.settings.active_provider
        if not pid or pid not in self.settings.providers:
            return
        dirty = self._provider_dirty_fields
        if not dirty:
            return
        draft = dict(self._provider_drafts.get(pid, {}))
        if 'name' in dirty:
            draft['name'] = self.name.text().strip()
        if 'base_url' in dirty:
            draft['base_url'] = self.url.text().strip()
        if 'model' in dirty:
            draft['model'] = self.model.text().strip()
        # 输入框为空表示“不修改/不覆盖”，保留草稿里已录入但尚未保存的 Key；
        # 否则 _load_provider_ui() 清空输入框后会把草稿 Key 覆盖成空。
        key_text = self.key.text()
        if key_text:
            draft['key'] = key_text
        if 'timeout' in dirty:
            draft['timeout'] = float(self.timeout.value())
        if 'temperature' in dirty:
            draft['temperature'] = float(self.temp.value())
        if 'max_tokens' in dirty:
            draft['max_tokens'] = int(self.tokens.value())
        if 'vision_model' in dirty:
            draft['vision_model'] = self.vmodel.text().strip()
        if 'vision_same_as_chat' in dirty:
            draft['vision_same_as_chat'] = self.vsame.isChecked()
        if 'vision_base_url' in dirty:
            draft['vision_base_url'] = self.vurl.text().strip()
        vkey_text = self.vkey.text()
        if vkey_text:
            draft['vision_key'] = vkey_text
        if 'verify_ssl' in dirty:
            draft['verify_ssl'] = not self.skip_ssl.isChecked()
        self._provider_drafts[pid] = draft
        dirty.clear()

    def _load_provider_ui(self, provider_id: str) -> None:
        p = self.settings.providers.get(provider_id)
        if p is None:
            return
        draft = self._provider_drafts.get(provider_id, {})
        self.settings.active_provider = provider_id
        prev_loading = self._loading_provider
        self._loading_provider = True
        try:
            self.name.setText(draft.get('name') if draft.get('name') is not None else p.name)
            self.url.setText(draft.get('base_url') if draft.get('base_url') is not None else p.base_url)
            self.model.setText(draft.get('model') if draft.get('model') is not None else p.model)
            self.key.clear()
            self.key_hint.setText(self._key_status(p))
            self.timeout.setValue(int(draft.get('timeout', p.timeout)))
            self.temp.setValue(float(draft.get('temperature', p.temperature)))
            self.tokens.setValue(int(draft.get('max_tokens', p.max_tokens)))
            self.vmodel.setText(draft.get('vision_model', p.vision_model))
            self.vsame.setChecked(bool(draft.get('vision_same_as_chat', p.vision_same_as_chat)))
            self.vurl.setText(draft.get('vision_base_url', p.vision_base_url))
            self.vkey.clear()
            self.skip_ssl.setChecked(not bool(draft.get('verify_ssl', p.verify_ssl)))
        finally:
            self._loading_provider = prev_loading
            self._provider_dirty_fields.clear()
        self._update_provider_buttons()

    def _on_provider_changed(self, _index: int) -> None:
        if self._loading_provider:
            return
        self._capture_current_draft()
        pid = self.provider_combo.currentData()
        if pid and pid in self.settings.providers:
            self._load_provider_ui(pid)

    def _new_provider_id(self) -> str:
        # 随机后缀：删除/重启/重开设置后也不复用旧 ID，避免继承旧钥匙串凭据。
        used = set(self.settings.providers) | set(self._deleted_provider_ids)
        while True:
            candidate = f'api-{uuid.uuid4().hex[:8]}'
            if candidate not in used:
                return candidate

    def _add_provider(self) -> None:
        self._capture_current_draft()
        base = self.settings.active_config
        new_id = self._new_provider_id()
        new = ProviderConfig(
            new_id,
            name=f'{self.name.text().strip() or base.name} 副本',
            base_url=self.url.text().strip() or base.base_url,
            chat_path=base.chat_path,
            model=self.model.text().strip() or base.model,
            api_key_ref=f'provider/{new_id}',
            timeout=float(self.timeout.value()),
            temperature=float(self.temp.value()),
            max_tokens=int(self.tokens.value()),
            vision_model=self.vmodel.text().strip(),
            vision_same_as_chat=self.vsame.isChecked(),
            vision_base_url=self.vurl.text().strip(),
            vision_api_key_ref=f'provider/{new_id}/vision',
            verify_ssl=not self.skip_ssl.isChecked(),
            thinking=base.thinking,
            reasoning_effort=base.reasoning_effort,
        )
        self.settings.providers[new_id] = new
        self._added_provider_ids.add(new_id)
        self._loading_provider = True
        try:
            self.provider_combo.addItem(self._provider_label(new), new_id)
            self.provider_combo.setCurrentIndex(self.provider_combo.count() - 1)
        finally:
            self._loading_provider = False
        self.settings.active_provider = new_id
        self._load_provider_ui(new_id)
        self._update_provider_buttons()

    def _delete_provider(self) -> None:
        if len(self.settings.providers) <= 1:
            return
        pid = self.provider_combo.currentData()
        if not pid or pid not in self.settings.providers:
            return
        self._clear_provider_credentials(pid)
        self.settings.providers.pop(pid, None)
        self._provider_drafts.pop(pid, None)
        self._provider_dirty_fields.clear()
        self._deleted_provider_ids.add(pid)
        self._added_provider_ids.discard(pid)
        index = self.provider_combo.currentIndex()
        self._loading_provider = True
        try:
            self.provider_combo.removeItem(index)
            new_pid = next(iter(self.settings.providers))
            new_index = self.provider_combo.findData(new_pid)
            if new_index >= 0:
                self.provider_combo.setCurrentIndex(new_index)
        finally:
            self._loading_provider = False
        self.settings.active_provider = next(iter(self.settings.providers))
        self._load_provider_ui(self.settings.active_provider)

    def _clear_provider_credentials(self, provider_id: str) -> None:
        refs = {f'provider/{provider_id}', f'provider/{provider_id}/vision'}
        provider = self.settings.providers.get(provider_id)
        if provider is not None:
            if provider.api_key_ref:
                refs.add(provider.api_key_ref)
            if provider.vision_api_key_ref:
                refs.add(provider.vision_api_key_ref)
        store = SecretStore()
        clear = getattr(store, 'clear', None)
        if callable(clear):
            for ref in refs:
                try:
                    clear(ref)
                except Exception:
                    pass
            return
        keyring_mod = getattr(store, '_keyring', None)
        service_name = getattr(store, 'service_name', None)
        if keyring_mod is not None and service_name:
            for ref in refs:
                try:
                    keyring_mod.delete_password(service_name, ref)
                except Exception:
                    pass
            return
        setter = getattr(store, 'set', None)
        if callable(setter):
            for ref in refs:
                try:
                    setter(ref, '')
                except Exception:
                    pass

    def _update_provider_buttons(self) -> None:
        self.delete_provider_btn.setEnabled(len(self.settings.providers) > 1)

    # ---------------------------------------------------------------- 保存与测试
    def _pick_bg(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择聊天背景图', '', '图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)')
        if path:
            self.bg.setText(path)

    def _crop_bg(self):
        from .crop_dialog import CropDialog
        from .themes import get_theme
        from .widgets import resolve_bg_pixmap
        i = self.bg_mode.currentIndex()
        value = '' if i == 0 else ('builtin:' + self._bg_keys[i - 1] if i <= len(self._bg_keys) else self.bg.text().strip())
        pix = resolve_bg_pixmap(value)
        if pix is None:
            self.crop_btn.setText(f'无可裁背景（{_CLASSIC_STYLE_LABEL}）')
            return
        crops = dict(self.config.get('chat_bg_crops', {}) or {})
        initial = crops.get(value)
        if initial is None and value.startswith('builtin:'):
            t = get_theme(value[8:])
            initial = tuple(t['focus']) if t else None
        dlg = CropDialog(pix, initial, self, _CLASSIC_STYLE_LABEL, CHAT_UI_VIEW_ASPECT['classic'])
        accepted = dlg.exec()
        reset, box = dlg.result_box() if accepted else (False, None)
        dlg.deleteLater()  # exec 后即释放：对话框持有整张背景 QPixmap，不随使用次数累积
        if accepted:
            if reset:
                crops.pop(value, None)
            else:
                crops[value] = [round(float(v), 4) for v in box]
            self.config.set('chat_bg_crops', crops)
            self.config.save()

    @staticmethod
    def _key_status(p) -> str:
        """当前是否已保存 API Key（提示用户留空不修改，无需每次重输）。"""
        saved = p.api_key or SecretStore().get(p.api_key_ref)
        if saved:
            return '已保存 API Key（留空保持不变，修改 System Prompt 无需重输）'
        return '尚未设置 API Key（填入后保存即生效）'

    def _provisional_config(self) -> ProviderConfig:
        """用表单当前值构造一份临时配置（不保存），供测试连接使用。"""
        p = self.settings.active_config
        draft = self._provider_drafts.get(p.provider_id, {})
        return ProviderConfig(
            p.provider_id,
            self.name.text().strip() or p.name,
            self.url.text().strip(),
            p.chat_path,
            self.model.text().strip(),
            p.api_key_ref,
            # 表单未填时回退草稿/钥匙串：凭据默认存系统钥匙串，直接读 api_key 为空
            self.key.text() or draft.get('key') or p.api_key or SecretStore().get(p.api_key_ref),
            float(self.timeout.value()),
            float(self.temp.value()),
            int(self.tokens.value()),
            verify_ssl=not self.skip_ssl.isChecked(),
        )

    def _run_test(self):
        if self._test_thread is not None and self._test_thread.is_alive():
            return
        self.test.setEnabled(False)
        self.test.setText('测试中…')
        self.result.setText('')
        self.result.setStyleSheet('color: #666666;')
        self._test_thread = threading.Thread(
            target=self._run_test_worker,
            args=(self._provisional_config(),),
            daemon=True,
            name='pet-chat-connection-test',
        )
        self._test_thread.start()

    def _run_test_worker(self, provider_config: ProviderConfig):
        try:
            ok, message = test_connection(provider_config, timeout=10.0)
        except Exception as exc:
            ok, message = False, f'测试连接失败：{exc}'
        # 对话框可能在测试在飞时被关闭销毁（WA_DeleteOnClose）：直接
        # self._test_done.emit 会对已删 C++ 对象 RuntimeError。
        _safe_emit(self, "_test_done", ok, message)

    def _on_test_done(self, ok: bool, message: str):
        self.test.setEnabled(True)
        self.test.setText('测试连接')
        self.result.setText(message)
        self.result.setStyleSheet('color: #16a34a;' if ok else 'color: #dc2626;')
        self._test_thread = None

    def _apply_draft_to_provider(self, provider_id: str) -> None:
        p = self.settings.providers.get(provider_id)
        draft = self._provider_drafts.get(provider_id)
        if p is None or not draft:
            return
        if draft.get('name'):
            p.name = draft['name']
        if 'base_url' in draft:
            p.base_url = draft['base_url'] or p.base_url
        if 'model' in draft:
            p.model = draft['model'] or p.model
        if 'timeout' in draft:
            p.timeout = float(draft['timeout'])
        if 'temperature' in draft:
            p.temperature = float(draft['temperature'])
        if 'max_tokens' in draft:
            p.max_tokens = int(draft['max_tokens'])
        if 'vision_model' in draft:
            p.vision_model = draft['vision_model']
        if 'vision_same_as_chat' in draft:
            p.vision_same_as_chat = bool(draft['vision_same_as_chat'])
        if 'vision_base_url' in draft:
            p.vision_base_url = draft['vision_base_url']
        if 'verify_ssl' in draft:
            p.verify_ssl = bool(draft['verify_ssl'])
        key = str(draft.get('key') or '')
        if key:
            p.api_key_ref = p.api_key_ref or f'provider/{provider_id}'
            if not SecretStore().set(p.api_key_ref, key):
                p.api_key = key
                QMessageBox.warning(self, '安全存储不可用', '无法使用系统安全存储，Key 仅本次运行保留，重启需重输。')
        vkey = str(draft.get('vision_key') or '')
        if vkey:
            p.vision_api_key_ref = p.vision_api_key_ref or f'provider/{provider_id}/vision'
            if not SecretStore().set(p.vision_api_key_ref, vkey):
                p.vision_api_key = vkey
                QMessageBox.warning(self, '安全存储不可用', '无法使用系统安全存储，Key 仅本次运行保留，重启需重输。')

    def save(self):
        # 保存前基于磁盘最新配置重取快照：另一个设置窗口可能在本窗口打开期间
        # 写入结构性改动。先保留本窗口的 provider 草稿/新增/删除，再与磁盘快照合并。
        old_settings = self.settings
        self.config.reload()
        self._capture_current_draft()
        self.settings = self.config.chat_settings()
        # 合并 provider 结构：保留磁盘中其它窗口新增的项，应用本窗口删除/新增的项。
        for pid in list(self.settings.providers):
            if pid in self._deleted_provider_ids:
                self.settings.providers.pop(pid, None)
        for pid, provider in old_settings.providers.items():
            if (pid in self._added_provider_ids
                    and pid not in self.settings.providers
                    and pid not in self._deleted_provider_ids):
                self.settings.providers[pid] = provider
        active_pid = self.provider_combo.currentData()
        if active_pid in self.settings.providers:
            self.settings.active_provider = active_pid
        elif self.settings.providers:
            self.settings.active_provider = next(iter(self.settings.providers))
        for pid in list(self.settings.providers):
            self._apply_draft_to_provider(pid)
        if self._prompt_dirty:
            self.settings.default_system_prompt = self.prompt.toPlainText().strip()
        if self._bg_dirty:
            i = self.bg_mode.currentIndex()
            bg_val = '' if i == 0 else ('builtin:' + self._bg_keys[i - 1] if i <= len(self._bg_keys) else self.bg.text().strip())
            self.config.set('chat_background', bg_val)
        if self._system_notify_dirty:
            self.config.set('system_notifications_enabled', self.system_notify_check.isChecked())
        self.config.set_chat_settings(self.settings)
        if not self.config.save():
            QMessageBox.warning(self, '保存失败', '配置未能写入磁盘，改动可能在重启后丢失。\n\n配置路径：' + str(self.config.path))
            return False
        self.accept()
        return True
