# PR 报告：v1.0.2 开源发版批（语音桌宠首个公开版本）

日期：2026-12-17 ｜ 分支：`feat/slim-island-music` → main ｜ 版本：`__version__ = 1.0.2`（唯一来源 pet/__init__.py）
基线：main `01812f3`（阶段 4 打断 + 气泡同步修复）｜ 上游快照 v4.4.0（MIT）

## 一、核心特性（本批 = 阶段 5/6 + 体验改进 + 瘦身）

1. **设置独立侧边栏域「语音对话」**：一步直达（未激活仅启用行，激活 22 行）；未来新模块范式。
2. **GPT-SoVITS 服务随桌宠启停**：所有权语义（外启绝不接管绝不杀）+ 状态行清晰显示（运行中/启动中/失败原因，2s 刷新）。
3. **分句改进（参考 D:\AI-video）**：ASCII 标点断句 + 数字/缩写/URL/省略号守卫 + 尾碎块持一拍 + 均衡硬切 + 整词不拆 + 奈飞口径 32 字上限。
4. **气泡字幕式分批显示（参考 D:\大肥鱼直播控制台 调度层 + 奈飞字幕规范）**：当前播出段随音频切换（领先 ≤0.2s）、播干即收、非 sticky 语速 TTL、owned-sticky 收口防弹回、流式不滑动、长文分页。
5. **瘦身（用户拍板）**：物理删 dynamic_island（15,451 行）+ music（4,715 行）及牵连测试/资源/打包链；保留功能页已开模块（兼容处理）。
6. **版本 1.0.2**：updater/安装包版本唯一来源同步。

## 二、修改文件说明

总计 208 文件 +4,209/−63,204（含 104 个删除文件）。分组：

| 组 | 代表文件 | 改了什么 + 为什么 |
|---|---|---|
| 删除：灵动岛 | pet/island/*（12 文件）、gpu_monitor/sys_monitor/net_monitor/network_info*/fps_permission/settings_network、resources/presentmon/、scripts/verify_presentmon.py | 用户拍板物理删；config.py:20 模块级依赖先内联常量再删；退役守卫照 Phase 4.4b 先例 |
| 删除：音乐 | pet/music/*（9 文件）、25+ 专属测试 | 用户拍板物理删；config/settings_pet_controls 顶层 import 先解 |
| 删除牵连同步 | features.py（−2 FeatureSpec）、registry.py（−11 菜单 id）、模板、config.py（−22 键）、test_config_schema/test_features/test_menu_layout/test_feature_modules_gating 等快照 | 退役模块不留死引用；MIGRATION_BASELINE 语义照未知 ID 保留 |
| 侧边栏域 | settings_voice_chat_domain.py（新）、settings_widgets.py NAV、modern_settings_dialog.py 接线、settings_features.py 共享 pending | 一步直达；未激活 0 配置键写回 |
| 服务生命周期 | voice_chat/tts_service.py（新 338 行）、app.py 三挂钩、config 两键、settings_page 两行 | 随桌宠启停 + 状态清晰 |
| 分句/字幕 | voice_chat/service.py、chat_reply_voice.py、app.py 气泡区、speech_bubble.py streaming、overlay_shell/window hide_voice_bubble | 见 §一 3/4 |
| 测试新增 | test_voice_chat_splitting/bubble_flow/service_status/tts_service/factory 等 | 测试先行红→绿 |
| 版本 | pet/__init__.py 1.0.2 | 发版 |

完整 numstat：`git diff main..HEAD --numstat`（发版提交后固化）。

## 三、性能分析

- 瘦身收益：源码 −63,204 行（岛 15,451 + 音乐 4,715 + 牵连测试/散文件）；打包去 presentmon 964KB；启动少岛/音乐构造与线程。
- 气泡/分句稳态：状态行 75.6µs/2s（可见时）；分句扫描 O(n) 纯 Python；背压写入 ≤10 次/秒。
- 服务生命周期：probe TCP ≤1s；启动后台线程不阻塞 UI；模型加载 ~15–18s 实机实测。
- 声画同步窗：气泡领先 ≤2 片 ≈0.2s；done 等播干（≤5s 防呆）。

## 四、实机运行记录

- 服务自启：12:31:41 启动 → 12:31:59 就绪（18s），状态文件 running/owned=true ✓
- 激活集事故与修复：手术期保存抹掉 chat 等 6 模块 → 强停旧进程断回写环 + 修复 + 重启 ✓
- 气泡：用户三轮反馈（不自动隐藏/早收/不同步）逐轮修复并重启加载 ✓
- 分句/字幕：80 例聚焦绿（含奈飞上限、声画同步守卫）
- **用户本人最终验收待做**（发版后按 ACCEPTANCE 文档逐项）

## 五、测试与验证

| 门 | 结果 |
|---|---|
| ruff | 待收口门禁（最终全量待收口跑；门禁攒批制） |
| 聚焦累计 | 侧边栏 260 + 生命周期 147+97 + 分句 69 + 气泡 80 + 族 ×3=210P×3（各阶段） |
| 全量（offscreen+干净 APPDATA） | 待收口门禁（最终全量待收口跑；最近一次全量为 2026-12-17 阶段5+6 的 9241P/16S/0F，未覆盖其后批次） |
| 时序族 ×3 | 待收口门禁（最终全量待收口跑；批收口时与全量一并复跑） |

## 六、已知限制与后续

- 阶段 7 弹幕采集源 + 真实直播间未做；阶段 9 打包安装实测未做（本版本为源码运行开源版）。
- ASR 本地后端（qwen3/whisper 选项）未接线，实际走豆包云（设置选项如实标注属后续）。
- 输出设备仅系统默认；气泡完整优先级网关（C3）属后续。

## 七、风险与回滚

- 瘦身为物理删：回滚 = revert 发版合并（岛/音乐代码可自上游 v4.4.0 快照恢复）。
- 老用户 enabled 集里的岛/音乐变未知 ID 保留不执行（既有语义）。
- 版本 1.0.2 < 上游 4.4.0：updater 若指向上游会误判「有新版」——发版仓库独立，更新源应指向本仓（后续接线）。
