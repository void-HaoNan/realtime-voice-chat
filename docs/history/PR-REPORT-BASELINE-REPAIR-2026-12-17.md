# PR 报告：基线修复（依赖漂移钉版 + 记忆读链时钟同源）

> **基线**：`98df24b`（main，v4.4.0 快照 + 交接文档同步）
> **分支**：`fix/baseline-repair`　**日期**：`2026-12-17`
> **范围**：4 个文件（实现 1、测试 1、依赖 1、文档 1）+ 本报告 + INDEX 登记
> **关联**：[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md) §十一「基线失败归因」；[`../AGENTS.md`](../AGENTS.md) 交付证据纪律

## 一、核心特性

修复 v4.4.0 干净基线在全量测试中的 5 个失败（与语音改造无关，产品代码此前零改动）。
三个根因全部实测定位：lunar-python 1.5.0 内嵌 2027 节假日数据（2 例）、`ChatMemory.load()`
用墙钟而非注入时钟（2 例，时间炸弹型缺陷）、PySide6 6.12.1 元包重打包不再持有顶层模块（1 例守卫误报）。

| # | 能力 | 说明 |
|---|---|---|
| 1 | 节假日测试前提恢复 | 钉 lunar-python==1.4.8（测试假设「2027 起无内嵌数据」） |
| 2 | 记忆读链时钟同源 | load() 改用 self._clock()，注入时钟下解除归档不再被墙钟重新标记 |
| 3 | 依赖守卫映射恢复 | PySide6 全平台封顶 <6.12.1（6.12.0 元包仍持有顶层模块，实测守卫绿） |

**红线 / 不变量**：守卫语义（import 必须声明）不削弱；默认时钟行为不变（默认 lambda 与原表达式相同）；
不改语音/弹幕行为规则；测试意图（固定时间确定性、交错时间戳分组排序）不变。

## 二、修改文件说明

### 实现

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/chat/memory.py` | +2 / −1 | `load()` 的 `moment = datetime.now().astimezone()` → `moment = self._clock()`（+1 行注释）。写链（add/set_archived/note_recalled）全部用注入时钟，load() 是唯一墙钟例外；测试 NOW=2026-10-21 距今 56 天 > 14 天归档阈值，解除归档后被真实时钟重新标记 archived=True |

### 测试

| 文件 | 增删 | 覆盖 |
|---|---|---|
| `tests/test_memory_recall.py` | +2 / −1 | `test_load_grouped_is_four_groups_and_newest_first` 的有限 tick 迭代器时钟改为 `next(ticks, NOW + timedelta(minutes=4))`：load() 现在合法消费一次时钟，耗尽后返回末位 tick 而非 StopIteration；交错时间戳与分组排序断言原样保留 |

### 依赖

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `requirements.txt` | +6 / −2 | `lunar-python>=1.4.8` → `==1.4.8`（附升级前置条件注释）；非 Linux 的 `PySide6>=6.5` → `>=6.5,<6.12.1`（附 6.12.1 重打包根因注释）。构建脚本按模块名收集、无版本钉，C13 五处同步复查无需改动 |

### 文档

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `HANDOFF-PROMPT.md` | +2 / −1 | §十一状态回写：修复方案获用户确认、桌宠目视验收通过 |

### 未改动（故意）

- `pet/festival/calendar.py`：产品逻辑正确（节假日本就该认 2027 元旦），是测试的「无数据」前提漂移——钉依赖而非改产品。
- `tests/test_balance.py`、`tests/test_runtime_dependencies.py`：原前提/守卫语义保留，靠钉版恢复绿。
- `pet/chat/memory_recall.py`：`is_archived`/`_topic_is_stale` 逻辑正确，问题只在 load() 的时钟来源。

## 三、实现要点

- **时钟同源**：`ChatMemory._clock` 默认 `lambda: datetime.now().astimezone()`，可注入。修复后默认路径表达式等价（行为不变），
  注入时钟场景（测试/时间回放）读链与写链一致。备选「把测试 NOW 改成当前时间」被否：破坏固定时间确定性设计，且产品缺陷仍在。
- **钉版而非改守卫**：PySide6 6.12.1 的 `packages_distributions()['PySide6']` 只剩 Addons/Essentials/Pdf/WebEngine 四子包
  （6.12.0 含元包自身，探针实测对照）。守卫「import 必须声明」语义不动，封顶到最后正确版本；未来升级须先修映射（WP6/C13）。
- **tick 时钟契约**：load() 消费注入时钟是合法行为，有限迭代器测试时钟改为耗尽后返回末位值，意图不变。

## 四、性能分析

**方法（可复现）**：`set QT_QPA_PLATFORM=offscreen && .venv\Scripts\python.exe -m pytest tests/test_memory_recall.py tests/test_balance.py tests/test_runtime_dependencies.py -q`（×4 遍）
环境：Windows 11 / Python 3.12.10 / PySide6 6.12.0 / lunar-python 1.4.8 / pytest 9.2.0 / RTX 5060 Laptop（本测试族不涉 GPU）

| 指标 | 实测 | 归属 |
|---|---|---|
| load() 时钟调用 | `datetime.now().astimezone()` → `self._clock()`（默认 lambda 同表达式），一次函数调用替换，无新 syscall/IO | 既有热路径，稳态开销不变 |
| 受影响族 76 例 ×4 遍 | 4.87s / 5.15s / 4.96s / 4.83s | 既有 |
| 负载敏感项 | `test_topic_hit_build_messages_fast_and_persists_async` 第 2 遍 5.02ms > 5ms 预算红，其余 3 遍绿；基线全量该例绿 | 既有 5ms 预算项，高负载边界抖动，与本 diff 无因果（时钟表达式等价） |
| 全量基线对照 | 修复前 1839.69s（5F/9056P/18S）；修复后 **1653.50s（0F/9061P/18S）** | 既有 |

**结论**：① 稳态开销无变化（等价表达式替换）；② 无新增路径；③ 无新系统调用/网络/磁盘/线程；④ 无内存/缓存增长。
依赖降级（lunar 1.5.0→1.4.8、PySide6 6.12.1→6.12.0）为同代版本，无 API 面变化（族 76 例 + 全量覆盖）。

## 五、实机运行记录

- **根因现场复现**（本机 venv 探针，原始输出）：
  - `HolidayUtil.getHoliday(2027, 1, 1)` → `2027-01-01 元旦节 2027-01-01`（lunar-python 1.5.0，测试前提失效证据）；
  - `packages_distributions()['PySide6']`：6.12.1 = `['PySide6_Addons', 'PySide6_Essentials', 'PySide6_Pdf', 'PySide6_WebEngine']`；
    6.12.0 = `['PySide6', 'PySide6_Addons', 'PySide6_Essentials', 'PySide6_Pdf', 'PySide6_WebEngine']`；
  - 记忆 2 例单独复跑 `2 failed in 0.96s`（确定性失败，非时序偶发）；NOW=2026-10-21（tests 第 50 行）距实测日 56 天。
- **红→绿**：降级安装后 5 个失败用例 + 守卫整文件 `6 passed in 5.89s`；tick 契约修复后族 76 例绿。
- **用户可见行为确认**：桌宠基线目视验收由用户本人 2026-12-17 确认「没问题」（启动证据：PID 36600，
  `%APPDATA%\dsh-pet-standalone` 的 pet-36600.log / runtime marker / overlay-instance.lock 时间戳核实）。本修复不改 UI 行为。
- **边界/失败路径**：tick 迭代器耗尽——修复前 StopIteration（红，原始 traceback 在案），修复后返回末位 tick（绿）。
- **无法自动验证的能力**：无（本批全部断言可自动化）。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `.venv\Scripts\python.exe -m ruff check pet/ tests/` | All checks passed!（修复前后各一次） |
| 聚焦 | `pytest -q`（5 失败用例 + test_runtime_dependencies.py） | 6 passed in 5.89s |
| 受影响族满载复跑 | 族 76 例 ×4 遍 | 绿/负载抖动(5.02ms)/绿/绿，抖动项已归因记录 |
| 全量 | `python -m pytest -q`（offscreen） | **9061 passed, 18 skipped, 0 failed，1653.50s（27:33）**；基线对照 5F/9056P/18S（1839.69s） |
| 架构红线 | `tests/test_architecture.py`（含在全量） | 随全量全绿（0F） |

## 七、已知限制与后续

- PySide6 封顶 <6.12.1：升级到 6.12.1+ 前必须先修守卫的元包映射（归 WP6/C13）或确认上游恢复元包文件归属。
- lunar-python 钉 1.4.8：升级前须先同步 test_balance 的「2027 无数据」前提（改测试数据边界或产品降级逻辑）。
- 5ms 性能预算用例负载敏感：后续可考虑放宽预算/事件同步（本批不动，避免扩scope）。
- 上游同步注意：本批 3 处与上游 v4.4.0 产生差异（memory.py / test_memory_recall.py / requirements.txt），合并上游时按本报告对照。

## 八、风险与回滚

- 无新配置键、无迁移、无落盘状态变化；时钟修复默认表达式等价，风险面 = 注入时钟场景（测试/回放）。
- 回滚：`git revert` 本分支合并提交后 `uv pip install -r requirements.txt`（会装回 lunar 1.5.0 / PySide6 6.12.1，5 个失败随之恢复）；无残留状态。