---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: e1503192c50cbf4a9392ca071882b90f_2224d681b1ac11f18304525400aeaaa3
    ReservedCode1: TrlaPk8+8DyPYWqqXjy/EmDYoYvGBu/wSMjmQpPImYGkIToIR0wv2LQdmKwTxfOMK9N5B7W9+qUE59uhRk4OEB0s1ORks5uevjNiDa/QhBzR21+azdIhQN+GEpWz4WqQAMt+DAnEi80ETLWFZUuvr6YeSXxoomEQ6vNKjkzaOYzZL+YNB5BL8RDw=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: e1503192c50cbf4a9392ca071882b90f_2224d681b1ac11f18304525400aeaaa3
    ReservedCode2: TrlaPk8+8DyPYWqqXjy/EmDYoYvGBu/wSMjmQpPImYGkIToIR0wv2LQdmKwTxfOMK9N5B7W9+qUE59uhRk4OEB0s1ORks5uevjNiDa/QhBzR21+azdIhQN+GEpWz4WqQAMt+DAnEi80ETLWFZUuvr6YeSXxoomEQ6vNKjkzaOYzZL+YNB5BL8RDw=
---

# dsh-pet 开发交接文档（DEV-HANDOVER · 精简现行版）

> **基线**：2026-12-19。原 773 行旧仓交接手册（含旧 TTS/语音报时细节、模块背景与历史实测）
> 已归档至 `docs/history/archive/DEV-HANDOVER-full-2026-12-19.md`；本文只保留**现行工作方式与硬纪律**。
> 项目定位、架构红线、Context pointers 以 `AGENTS.md`、`README.md`、`docs/INDEX.md` 为准；
> 当前进度唯一入口是 `HANDOFF-PROMPT.md`。

## 一、开发工作顺序（固定节奏）

1. **文档先行**：改行为前先更新相关文档（设计/门禁/状态），改完立即回写；新文档按
   `docs/INDEX.md` 规则登记并互链；进度写入 `HANDOFF-PROMPT.md`。
2. **聚焦红 → 绿**：在公开 seam 先写会因缺少该行为而失败的 focused test，再最小实现转绿。
   Qt 回归用真实事件循环与进程边界，只 mock 无法确定性运行的 OS/网络边界。
3. **用户实机验收**：开发 → 用户本人实机验收到 → 才跑全量门禁/构建/发版。不在用户未确认的
   代码上跑全量门禁（避免改来改去白跑约 20 分钟门禁）。
4. **攒批跑总门禁**：连续开发多个功能时，每个功能只做聚焦红→绿 + 相关族复跑，攒批后跑一次
   总门禁再合并推送。门禁期间冻结代码；**重载串行**（门禁 → 受影响时序族 ×3 → 构建），
   不并发抢 CPU/Qt（并发会触发原生堆腐蚀崩溃 → 返工）。
5. **不擅自 `git commit` / `git push`**：除非用户明确要求；保留 worktree 中用户未提交改动，
   生成产物（`dist-onedir/`、`dist/`、`build/`、`__pycache__`）不入库。

## 二、环境与测试命令

- 环境：Windows + Git Bash；解释器固定 `./.venv/Scripts/python.exe`。
- 无头环境必须 `QT_QPA_PLATFORM=offscreen`；写时序测试遵守 CI 优先纪律：真实线程/Qt 事件循环
  用事件同步（Event/Condition）+ 宽预算，禁止固定 `sleep` 猜时序、禁止赌目录枚举顺序、禁止用
  `monotonic` 绝对值做回拨算术。

```bash
# 快门禁（核心纯逻辑，无 Qt，约 6s，日常开发先跑）
QT_QPA_PLATFORM=offscreen ./.venv/Scripts/python.exe -m pytest -m core -q

# 聚焦测试（按改动域挑文件）
QT_QPA_PLATFORM=offscreen ./.venv/Scripts/python.exe -m pytest tests/test_xxx.py -q

# 全量（约 7852 例，约 20min；xdist 更慢且时序假红，不采用；循环 GC 已在 conftest 关闭）
QT_QPA_PLATFORM=offscreen ./.venv/Scripts/python.exe -m pytest -q

# 静态检查与语法编译
./.venv/Scripts/python.exe -m ruff check pet/ tests/
./.venv/Scripts/python.exe -m compileall pet packaging scripts

# 打包（Windows onedir 默认变体；详见 docs/ONEDIR_PACKAGING.md）
powershell -ExecutionPolicy Bypass -File scripts/build_onedir.ps1 -Variant webm-chat
```

- 已知环境性崩溃/flaky：`test_chat_themes` 等重 Qt 族若在整套中崩，隔离单跑（单跑全绿属环境性）；
  `test_drag_move_coalescing` 等定时精度假红重跑单测确认，不改产品逻辑。
- 受限 macOS 沙箱可能拒绝 Unix socket，QLocalServer 测试应给本地 IPC 权限而非判产品失败。
- 需要真实窗口验证时不设 `offscreen`，直接 `./.venv/Scripts/python.exe -m pet` 或 `run.bat`。

## 三、交付三证据纪律（原 §8.3）

2026-09-22 起，每个 PR / 功能批次必须交付**三份证据**，缺一即视为未完成。模板：
`docs/PR-REPORT-TEMPLATE.md`（整份复制后逐节填写）；机器化校验：
`tests/test_pr_report_discipline.py`。

| # | 证据 | 判定标准 |
|---|---|---|
| 1 | **修改文件说明** | 逐文件「改了什么 + 为什么」+ 增删行数（`git diff --numstat`）+ 新增/删除文件；不接受「修了 bug」这类空话 |
| 2 | **性能分析** | 受影响路径的**实测数字**：命令 + 环境 + 样本量；逐条回答稳态开销、新增路径成本与触发频率、有无新增系统调用/网络/磁盘/线程、内存是否增长。形容词不算分析 |
| 3 | **实机运行记录** | 本机真实环境（不是 CI、不是 mock）跑过的命令 + 真实输出 + 用户可见行为确认；无法自动验证的能力给出排查证据，不用沉默代替结论 |

- 报告命名 `docs/PR-REPORT-<主题>-<YYYY-MM-DD>.md`，在 `docs/INDEX.md`「PR 报告存档」登记一行；
  报告标题必须逐字含「修改文件说明」「性能分析」「实机运行记录」三节。
- **豁免**：纯文档/文案/依赖版本号等不改变运行行为的改动可只保留第 1 节，但须在说明中写明豁免理由。
- 后续轮次在同一文档**追加章节**（保留新旧对照），不要重写覆盖。
- 结构建议：核心特性 → 修改文件说明 → 实现要点 → 性能分析 → 实机运行记录 → 已知限制与后续 →
  风险与回滚。

## 四、CI 成本纪律

- **推送前必过三道本地门**：`ruff check`、全量 `pytest -q`、受影响时序测试族高负载复跑 3 遍。
- **门禁按合并批跑**：多功能连续开发时，单功能只做聚焦红→绿 + 相关族复跑，攒批后跑一次总门禁；
  批内证据照常进各自报告。
- **写时序测试 = CI 优先纪律**：事件同步 + 宽预算（见第二节）。
- **CI 红先读日志再动手**：连续两轮修同一族不绿，停止重试并隔离该族，不带病硬改。
- 缝合/脚本化改动后必须重跑 ruff（重复定义、残留 import 不交给 CI 发现）。

## 五、文档与归档纪律

- **活跃文档少而准**：`docs/` 根只保留现行权威文档；历史/详细材料（旧手册、完整流水账、旧仓报告）
  统一进 `docs/history/archive/`（旧仓报告仍在 `docs/history/`），归档文件自带「历史快照」定位，
  不再作为现状权威描述。
- 新文档必须登记 `docs/INDEX.md` 并与相关文档互链；取代旧文档时先登记新旧关系。
- 设置/配置键/功能模块变更：按 `docs/SETTINGS-CHANGE-GATES.md` 的强制清单同步
  `pet/config.py` 四处、`pet/features.py`、跨模块联动、测试、打包门禁（三端 hidden-import、
  `verify_bundle_runtime.py` 的 `BUNDLED_APP_MODULES`/`CHAT_APP_MODULES`、
  `tests/test_new_modules_packaging.py`）与三证据报告。
- 改前必读指针见 `AGENTS.md` Context pointers：设置 → `SETTINGS-CHANGE-GATES.md`；打包 →
  `ONEDIR_PACKAGING.md`；语音服务包 → `ONEDIR_PACKAGING.md`；窗口拆分 → `WINDOW_PY_SPLIT_GUIDE.md`；
  代理/VPN → `NETWORK-PROXY-AND-VPN-2026-09-22.md`；PR 合并教训 → `PR-MERGE-LESSONS-2026-09-12.md`。
- 交付证据纪律同时写在 `AGENTS.md` 与本文，并由 `tests/test_pr_report_discipline.py` 守卫。
