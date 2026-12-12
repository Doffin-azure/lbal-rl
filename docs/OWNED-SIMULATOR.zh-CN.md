# 从安装文件建立独立训练环境

使用 `ziybkyle/lbal-rl` 的 Rust 模拟器和 MaskablePPO。训练只运行 Rust 与 Python，不启动游戏窗口或 Godot 运行时。数据版本为 Steam build `16940935`；四份 JSON 需通过 `prepare_game_data.py` 的 SHA-256 校验。

## 规则数据与逻辑结构

1. 使用 GDRE Tools 2.7.4 恢复自己安装的 PCK，包含 `*.tscn`、`*.scn`、`*.gd`、`*.gdc`，输出放入被忽略的 `game_fresh/`。
2. 安装 `requirements-inspection.txt`，运行以下命令。检查工具使用 Godot 场景解析库和 Godot 3 GDScript 语法库；解析失败会报错，不省略失败的脚本。

```powershell
python python/prepare_game_data.py "完整路径/Luck be a Landlord.pck"
python python/structure_owned_rules.py --recovered game_fresh --data game/JSON --out game/structured-ast
```

本次安装包含 168 种符号、114 种物品、113 种精华和 37 条房东条款。31 个场景包含 41 段内嵌脚本、476 个函数。`rules.json` 保存原始表、脚本哈希、函数名称与行号、直接函数调用；每段脚本另有完整语法树 JSON。调用索引不声称能解析所有动态调用。

| 原版逻辑入口 | 独立模拟器实现 |
| --- | --- |
| `Main` 的初始化、数据加载 | `data.rs` 的 `GameData`、`state.rs` 的 `RunState` |
| `Reel` 的棋盘填充与移除 | `state.rs` 的 `Board`、转动前处理 |
| `Slot Icon` 的邻接、条件效果、数值结算 | `state.rs`、`catalog_effects.rs` 的符号结算 |
| `Item` 的物品、精华条件效果 | `state.rs` 的物品管理与结算 |
| `Pop-up`、`Landlord` 的交租与战斗 | `state.rs` 的交租、房东伤害与条款处理 |

语法树用于审核和定位规则，执行环境使用已有 Rust 实现；没有把全部原版代码自动翻译为 Rust。数据哈希一致不等于全部规则组合已经证明一致。随机流沿用项目的 BetterLandlord 对齐方案；详细验证边界见 `rust/FIDELITY.md`。

原始数据、恢复的场景、脚本和语法树均留在忽略目录，不随源码发布。

## Linux 训练

使用独立虚拟环境，安装 CPU PyTorch 2.15.0 和 `requirements-training.txt`。设置 `PYO3_PYTHON` 为该环境的 Python，使用本机 Linux Rust 工具链：

```bash
cd rust
cargo +stable build --release --locked --workspace
cargo +stable test --release --locked --workspace
mkdir -p python_bindings
cp target/release/liblbal_py.so python_bindings/lbal_py.so
cd ..
python python/rust_env.py --games 20
python python/run_remote_experiment.py --out runs/scratch-1000-20261212 --games 1000 --eval-games 100 --threads 2
```

训练从随机权重开始，默认训练种子从 `120000000` 起；评估使用独立固定种子，初始与训练后模型各评估 100 局。使用上游的 Floor 20、渐进交租奖励和有限物品开关设置。首轮用于验证训练闭环，不将少量评估视为稳定通关率估计。

运行目录保留训练记录、模型、评估结果、日志和 `verification.json`。`web-progress.json` 每五秒从已完整写入的真实对局记录计算完成数，分母为训练局数加两份评估局数。完成后核对计数、种子独立性和两个模型的评估种子一致性。

统一进度入口：<http://127.0.0.1:8787/#lbal-scratch-20261212>。

## 已执行验证

在 l40-fangl 的 Linux、Python 3.13.12、Rust 1.100.1 环境中编译通过。Rust workspace 测试 278 项通过、1 项跳过；20 局独立模拟运行正常。另行运行 32 局训练和初始、训练后各 4 局评估，采样 1,335 次决策，其中 1,024 次进入 PPO 更新；训练、保存、加载、评估和计数核验全部通过。该验证使用独立训练种子，不作为正式 1,000 局训练的起点。

## 24 小时续训和定期评估

```bash
python python/train_timed.py --previous runs/scratch-1000-20261212-a5e8c8d/train --out runs/day-20261212 --seconds 86400 --eval-interval 3600 --eval-games 1000 --stage-games 1000 --threads 2
```

保留此前模型和优化器状态，维持 Floor 20、奖励、网络和 PPO 配置。训练种子从 `130000000` 开始，每个保存阶段使用不重叠的种子区间。每完成 1,000 局保存一次；到每小时边界时，在当前对局结束后保存。沿用上游行为，阶段最后尚未用于更新的 rollout 不进入 PPO 更新。

24 小时按实际运行窗口计时，包含周期评估时间。开始、每小时及窗口结束各评估一次，共 25 轮，每轮固定 1,000 个种子 `1900000000..1900000999`。训练在窗口结束后停止派发，随后完成最终评估；最终结果生成时间可能略晚于 24 小时。评估不改变训练参数，不按评估成绩自动选择检查点。

统一网页的进度条统计真实完成的评估对局（共 25,000 局）；阶段和活动信息显示新增训练局数、最新通关率、平均交租次数及窗口剩余时间。`evaluations.json` 保留每轮结果和对应检查点，`stages.json` 保留全部续训阶段，`verification.json` 在全程成功后写入。失败会停止控制器并保留已有检查点和日志，不静默跳过失败的评估。

入口：<http://127.0.0.1:8787/#lbal-day-20261212>。
