# PR 报告：语音阶段 5+6 批 — UI 接入 + 设置页 + 仲裁器基础（集群并行）

日期：2026-12-17 ｜ 分支：`feat/voice-phase5-6-ui-settings` ｜ 基线：main `34ad787`
设计：BLUEPRINT §4.5/§5/§6/§7/§8 定稿 ｜ 验收：`docs/ACCEPTANCE-VOICE-PHASE5-6-2026-12-17.md`（用户逐项复验表）
模式：用户授权完全自动化 + 集群并行（7 子代理 + 主代理集成/验收）；门禁批量制（批末一次总门禁）。

## 一、核心特性

- **设置页「语音对话」段**（语音域，20 行）：启用/打断/气泡开关、ASR/TTS 后端与语言、本地权重/参考音频/参考文本、云音色与密钥（keyring）、输入设备枚举、端点三参数；后端依赖显隐；独立模块不碰对话框行数红线。
- **功能门控三层**：voice_chat FeatureSpec（老用户默认关，不动 MIGRATION_BASELINE）→ 菜单投影/设置装配/执行层早退；「不出现/不启动/不写回」活守卫。
- **热键 + 右键菜单**：hotkey_voice_chat（默认空未绑定）+ 菜单开关（模板 visible:false 可加回）+ overlay facade 路由。
- **AppShell 全生命周期**：懒构建（factory）/start 与外部配置双挂钩（防死开关）/退出 stop/气泡缝（逐句 sticky、审批态跳过、只收自己的气泡、打断收气泡）。
- **hwprobe**：nvidia-smi→WMI 退路，local_recommended/nvidia50 判据（本机 RTX 5060 8GB 真跑通过）。
- **InputArbiter**（阶段 7 弹幕基础）：麦绝对优先/批窗口聚合去重/冷却限流/相关性钩子，注入时钟纯逻辑。

## 二、修改文件说明

新增（子代理 A/B/C/E + 主代理）：
| 文件 | 行数 | 内容 |
|---|---|---|
| pet/voice_chat/hwprobe.py | 166 | GPU 探测+纯判据/解析（A） |
| pet/voice_chat/settings_page.py | 638 | 设置页独立模块（C） |
| pet/voice_chat/arbiter.py | 223 | 输入仲裁器（E） |
| pet/voice_chat/factory.py | 67 | config→service 组装+密钥门（主代理） |
| tests/test_voice_chat_hwprobe.py | 265 | 39 例（A） |
| tests/test_voice_chat_settings_page.py | 395 | 16 例（C） |
| tests/test_voice_chat_arbiter.py | 252 | 16 例（E） |
| tests/test_voice_chat_factory.py | 124 | 8 例（主代理） |

修改：
| 文件 | 增/删 | 内容 |
|---|---|---|
| pet/app.py | +242 | F：热键门控/构建同步退出/外部配置挂钩/气泡缝/toggle（行号见交付摘要） |
| pet/config.py | +191/−1 | B：25 键三处登记+归一护栏 |
| pet/features.py | +52 | D：voice_chat FeatureSpec |
| pet/modern_settings_dialog.py | +22/−1 | G：三段式装配（2722→2743 行，预算同步校准） |
| pet/context_menus/registry.py | +12 | D：菜单开关 |
| pet/hotkeys.py | +7/−1 | D：ACTIONS/LABELS |
| pet/menu_templates/modern-default-v1.json | +1 | D：节点 |
| pet/sprite_menu_facade.py | +13/−1 | D：on_toggle_voice_chat |
| pet/settings_hotkeys.py | +4/−2 | D：_ACTION_HINTS 缺项会 KeyError 崩对话框（最小必要越界，已复核） |
| pet/settings_page_guide.py | +1 | 主代理：语音对话分组描述 |
| pet/voice_chat/service.py | +18/−3 | 主代理：on_sentence/on_interrupt 气泡缝 + barge_in_enabled |
| tests/test_config_schema.py | +231 | B：双快照+5 例 |
| tests/test_feature_modules_gating.py | +149/−1 | D：voice_chat 4 例+冻结语义校准 |
| tests/test_architecture.py | +5/−1 | G：行数预算 2743 |
| tests/test_features.py / test_menu_layout.py / test_settings_features.py / test_festival_settings_layout.py / test_settings_copy_lint.py | 小 | D/主代理：快照/分组/文案豁免同步（逐条理由在文件注释） |
| docs/SETTINGS-CHANGE-GATES.md | +90 | B：25 键 12 字段准入表 |

## 三、性能分析

- **稳态开销**：门控/菜单/设置为构造期一次性成本；运行期语音服务未开启时 `_voice_chat_wanted` 早退（一次 is_active + config.get，µs 级，随既有服务同步节奏）。
- **新增路径**：气泡逐句 show_bubble（每句一次，既有门面）；hwprobe 仅首次启用跑（nvidia-smi 实测 0.04s；WMI 退路冷 12s 须后台线程——模块 docstring 已注明，集成推荐提示时落实）。
- **新线程/网络/磁盘**：本批不新增常驻线程/网络；密钥读写走既有 keyring 缝；config 25 键落盘增量 <1KB。
- **内存**：设置页 20 行控件（构造期，关对话框释放）；仲裁器 O(批窗口条数) 有界。
- 实测数字：hwprobe 本机探测 0.04s（nvidia-smi）/12.14s（WMI 冷）；聚焦测试耗时见 §五。

## 四、实机运行记录

- **hwprobe 真跑**（A）：`{"gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU", "vram_mb": 8151, "local_recommended": true, "nvidia50": true, "driver": "591.86"}`；WMI 退路真跑选中 NVIDIA 卡（AdapterRAM uint32 截断如实记录）。
- **设置对话框探针**（G+主代理）：激活态 20 行挂载/19 键写回/6 行随云后端收起/无待分类；未激活 0 行 0 键。截图 3 张 `.scratch/stage56/evidence/`。
- **热键探针**（D）：真实对话框 `_hotkey_edits` 含 voice_chat_toggle。
- **AppShell 冒烟**（F）：toggle 翻键保存恰 1 次；构建失败可见提示且不重复；气泡冒/收/审批态跳过/不代关他人气泡。
- **GUI 出声全链路**：逻辑层全绿，**用户本人实机复验待做**（验收报告 §二 最短路径）——不伪造通过。

## 五、测试与验证

| 门 | 结果 |
|---|---|
| ruff 全量 pet/ tests/ | All checks passed! |
| 聚焦大复跑（15 文件） | **525 passed**（含各子代理红→绿）+ 文案/factory/指南补跑 **44 passed** |
| 子代理族复跑 | D：gating+菜单+热键+facade 等 268 passed；F：143+72+129+22+39 passed；C：46 passed |
| 全量首轮（offscreen+干净 APPDATA，脱离会话树） | 9237 passed / 16 skipped / **2 failed**（18:25）——两红均 `test_settings_search_aliases`，归因见下 |
| 两红归因与修复 | 新云密钥行 label「豆包云密钥」含「密钥」，按行序抢了「密钥→api_key」的既有首命中；no-chat 变体「密钥应 0 命中」前提同被打破。修复：label 按全页口径改「豆包 API Key」（settings_search 注释本就规定设置页统一写 API Key）+ ROW_ALIASES 补「豆包密钥」专指（别名⊂查询，裸「密钥」不受影响）。守卫契约未改一字，修复后 44 例绿 |
| 全量终轮（修复后交付态，offscreen+干净 APPDATA，脱离会话树） | **9241 passed, 16 skipped, 0 failed，1103.16s（18:23）**（09:47–10:05） |
| 时序族满载 ×3（11 文件，全量门禁同时在跑，修复前后各一轮） | **159 passed ×3 全绿 ×2 轮**（8.12/8.73/9.51s + 8.82/8.08/8.81s） |

**批末族复跑抓出并修复的崩溃**：service/barge_in/factory 测试夹具用 QCoreApplication，
族内单跑时后续 settings_page 构造 QWidget 触发 Qt 致命错误（进程静默退出 127）——
三夹具统一改 QApplication（QWidget 需 QApplication，超集兼容）；修复后 ×3 全绿。
全量套件不受影响（前序 Qt 测试已建 QApplication），属族隔离运行才暴露的夹具缺陷。

## 六、已知限制与后续

- 输出设备仅「系统默认」（仓库无 waveOut 名字枚举，不伪造）；设备热插拔需重开设置页。
- hwprobe 推荐提示/缓存键（voice_chat_hw_*）与本地后端默认切换属后续接线；当前默认豆包云（安全）。
- 弹幕采集源 danmaku_source + 真实直播间属阶段 7；仲裁器相关性钩子默认放行，规则待接。
- 气泡逐句刷新在审批态跳过（蓝图坑 6），不改道通知（防刷屏）。

## 七、风险与回滚

- 产品代码改动集中在 app.py 接线（+242，纯新增缝）与设置装配（+22）；语音核心仍在 voice_chat 包。
- 新模块默认关（不动 MIGRATION_BASELINE），老用户零感知；config 新键有归一护栏。
- 回滚：git revert 合并提交；25 键留存无副作用（reload 白名单同步移除即可）。
