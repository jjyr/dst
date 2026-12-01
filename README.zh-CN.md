# DST — 确定性模拟测试技能包

[English](README.md) | **简体中文**

为你的项目从零搭建确定性模拟测试（DST）。`dst` 可以帮你选出值得测试的场景，围绕真实生产代码搭建模拟环境，并用相同的随机种子重现失败。

支持的编程语言包括 **Rust、Go、TypeScript/JavaScript、Python、C/C++、Java、Kotlin、Scala、C#、Zig、Swift、Ruby、Elixir 和 PHP**。

技能包包含 1 个编排技能、6 个专项技能和 4 个仅依赖 Python 标准库的脚本。脚本负责可重复的自动检查，agent 负责设计模拟环境、编写代码和判断失败原因。

- **从零搭建 DST**。从一条生产流程入手，用 `dst` 控制时间和随机性，注入故障，再检查这条流程是否仍满足应有的不变量。
- **从历史缺陷中选择测试场景**。分析近期修复生产代码缺陷的提交，过滤文档、资源、锁文件和仅修改测试的提交。把每个值得覆盖的故障场景记入 `coverage_ledger.jsonl`，逐项跟踪。
- **验证模拟确实覆盖生产逻辑**。`preflight` 按 S/M/L 分级安排独立的只读审查。除了运行 `imports`、`determinism` 和 `telemetry` 检查，还会在隔离的工作树中用 `sabotage` 故意改坏生产逻辑，确认改动能编译，再看测试能否发现错误。最后由 `reconcile` 汇总结果，修复最多进行两轮。
- **诊断失败并验证修复**。`dst-triage` 以只读方式区分四类原因：未受控的非确定性、行为失真的模拟组件、过严的测试判定条件，以及生产逻辑缺陷。多个失败种子可并行诊断。`dst-fix` 根据修复约定（Patch Contract）实施改动，验证测试仍能捕获故障，检查相关操作并运行混沌测试，再将失败种子纳入回归测试集。修改已确认为 `PROD_BUG` 的生产逻辑需要明确批准。
- **从外部缺陷泛化进随机种子混沌测试**。`dst-feedback` 将外部代码审查、线上事故或用户反馈的缺陷拆解为通用故障点、混沌操作和不变量检查，并直接接入随机种子 Swarm 引擎（配合 `sabotage` 红绿验证与多 seed 批次 `telemetry` 校验），让随机种子自然组合新旧错误路径。

## 安装

使用 [vercel-labs/skills](https://github.com/vercel-labs/skills) 安装：

```sh
npx skills add jjyr/dst
```

也可以从本地仓库全局安装。将示例路径换成你的仓库路径：

```sh
npx skills add /Users/jjy/Workspace/dst -g
```

查看仓库中包含的技能：

```sh
npx skills add /Users/jjy/Workspace/dst --list
```

## 技能

| 技能 | 职责 | 适用场景 |
| --- | --- | --- |
| `dst` | 流程编排 | 为仓库完整接入 DST，或根据当前任务选择专项技能。 |
| `dst-mine` | 只读调研 | 两个 agent 并行扫描未受控的非确定性来源、分析近期生产缺陷修复，并据此拟定测试方案。 |
| `dst-build` | 搭建模拟环境 | 分四个阶段为外部依赖建立可控接口，接入真实生产逻辑，实现测试判定条件、按实例设置的故障注入点、混沌场景和失败用例缩减。 |
| `dst-verify` | 独立审查与自动验证 | 按 S/M/L 分级安排只读审查，检查模拟是否调用真实逻辑、注入的故障是否贴近实际、相关操作是否覆盖，以及状态检查和判定条件是否充分。随后在隔离工作树中运行 `sabotage`，并用 `reconcile` 汇总结果。 |
| `dst-triage` | 只读故障诊断 | 将失败种子重放三次以检查复现是否稳定，缩减用例，判断问题出在模拟组件、判定条件还是生产逻辑，并记录可能改变结论的条件（`change_conditions`）。不同种子可并行分析。 |
| `dst-fix` | 实施并验证修复 | 按修复约定和仓库惯例做最小改动，通过故障注入确认测试仍能发现错误，检查相关操作，用新种子运行混沌测试，并将回归种子记入 `corpus/regressions.txt`。 |
| `dst-feedback` | 缺陷泛化与整合 | 将外部代码审查、线上事故或用户报障的缺陷泛化为可组合的故障点、混沌操作与全局不变量，接入随机种子 Swarm 引擎并验证多故障组合覆盖。 |

## 脚本（仅依赖 Python 3 标准库）

脚本和参考资料分别在 `scripts/` 和 `references/` 中维护，再以普通文件同步到各个 `skills/<name>/` 目录。每个技能都可以独立安装，在 macOS、Linux 和 Windows 上使用 `npx skills add` 时无需处理符号链接。

```sh
python3 tools/sync_skills.py        # 将根目录的脚本和参考资料同步到各技能目录
python3 tools/sync_skills.py --check
```

- `scripts/audit_nondeterminism.py` 扫描多种语言的代码，查找系统时钟调用、未固定种子的随机数、UUID 生成、无序映射遍历、直接启动进程或访问网络、进程级可变状态，以及两次写入之间可能因崩溃而留下不一致状态的位置。
- `scripts/mine_bugfixes.py` 筛选近期涉及生产源码的缺陷修复提交，过滤非代码变更，按并发、崩溃和同步相关线索评分，输出对应的代码差异片段。
- `scripts/verify_dst.py` 负责流程检查。它通过 `state-paths` 检查已记录的状态是否与当前版本一致，用 `preflight` 确定审查规模，运行 `imports`、`determinism` 和 `telemetry`，并在隔离工作树中运行带编译检查的 `sabotage`。最后由 `ledger` 核对每个种子的处理结果，`reconcile` 按固定规则汇总验证结论。
- `scripts/triage_seed.py` 用于失败初诊。`repro` 通过三次重放检查复现是否稳定，缩减失败用例，并在 `$TMPDIR` 中保存诊断资料。`record` 用于维护回归测试集。

## 快速开始

可以直接向 agent 提出以下请求：

```text
请用 dst 为这个仓库从零设计并搭建确定性模拟测试。
请用 dst-mine 找出未受控的非确定性来源，并从近期的缺陷修复中提取测试场景。
请用 dst-verify 检查模拟测试是否确实覆盖了真实的生产逻辑。
请用 dst-triage 调查 chaos 场景中种子 42 触发的失败。
请用 dst-fix 根据种子 42 的诊断结果实施并验证修复。
请用 dst-feedback 把这次代码审查发现的缺陷泛化并整合进随机种子 DST。
```

## 测试

```sh
python3 -m unittest discover -s tests -v
```
