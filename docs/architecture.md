# 架构设计

## 生产数据流

```text
赛单 / 目标竞彩 SP ─┐
独立参考市场 ───────┤
Elo / xG / 阵容事实 ├→ 不可变快照 → 身份与事件时间校验 → PredictionPipeline
有来源赛前情报 ─────┘                                      │
                                                           ├→ 分层动态 Dixon-Coles
时点模型注册表 ────────────────────────────────────────────┤
                                                           ├→ OOF 市场融合
                                                           ├→ 自动校准器
                                                           ├→ 方向判断 / 价值门禁
                                                           └→ JSON / Manifest / HTML

赛后结果 + 历史快照 → 同一个 PredictionPipeline 回放
                    → 多窗口验证 + 配对 bootstrap → 统一晋级协议
```

## 模块边界

- `providers/`：抓取、契约校验和归一化，不做胜平负判断。
- `snapshots/`：DuckDB 目录、Parquet 数据与 JSON 信封；快照按事件时间不可变。
- `modeling/`：分层 Dixon-Coles、预测时点、去水、样本外融合、自动校准、稳定性评估和模型注册表。
- `prediction.py`：生产与回放共享的唯一概率入口。
- `policy/`：置信度、不确定性、方向强度和价值门槛。
- `intelligence/`：校验来源与时间；结构化阵容事实不直接携带赛果方向。
- `backtest/`：按比赛日整体留出，计算概率与策略指标。
- `reporting/`：视图模型、模板、CSS 与 JavaScript；运行时不访问网络。

## 事件时间

所有可进入模型的数据必须满足：

```text
observed_at <= as_of < kickoff_at
model.trained_until < business_date
```

同一比赛日全部预测完成后，赛果才能进入训练历史。CSV 没有可靠开赛时间时，以日期为最小批次，禁止同日行间泄漏。

## 市场角色

- `reference_market`：预测先验或融合输入。
- `target_market`：竞彩价格比较对象。
- `benchmark_market`：历史评估基准。

目标市场不能同时作为同一价值判断的预测来源。只有竞彩自身多玩法时，可以展示“目标市场共识”方向，但价值状态必须为 `unverified`。

## 快照

快照信封至少记录：

- `dataset`
- `business_date`
- `as_of`
- `observed_at`
- `source`
- `source_event_id`
- `schema_version`
- `payload_hash`
- `snapshot_id`

`payload_hash` 只表示内容；`snapshot_id` 同时包含来源与事件时间。因此相同内容在两个不同截点会保留为两个快照。

## 预测时点

v0.6 把模型身份从“联赛”扩展为“联赛 × 预测时点”：

- `t24h`：更接近开赛前 24 小时的研究快照。
- `t6h`：更接近开赛前 6 小时的研究快照。
- `t90m`：更接近开赛前 90 分钟的研究快照。
- `closing`：开赛前最后阶段或历史收盘市场。

日常预测按相邻标准时点的中点自动归类。只有同联赛、同时点的生产模型才能使用自己的市场融合器和校准器；找不到精确时点模型时，可以降级复用基础进球模型，但必须移除市场融合与校准，并标记 `horizon-mismatch`。

football-data.co.uk 历史赔率按数据契约只属于 `closing`。把同一赔率标成更早时点会造成未来信息泄漏，因此非收盘训练会自动去掉该基线，不能通过生产晋级协议。

## 模型与晋级

Champion 基础模型是按联赛和时点分别管理的分层动态 Dixon-Coles。球队样本较少时，攻防参数向联赛先验收缩；完全未知的升班马也使用联赛先验，而不是直接丢弃该场 OOF。

市场融合器从 OOF 概率学习：

- 市场权重。
- 主胜/平/客的有界系统性偏置。
- 去水方法：Multiplicative、Power 或 Shin。

校准器在恒等映射、温度缩放和带偏置温度缩放之间通过内部时间留出自动选择。完整 OOF 再按连续时间切成最多五个 walk-forward 验证窗口，所有窗口聚合后执行统一门槛：

- 样本外验证至少 90 场。
- 市场基线覆盖至少 60 场且不低于验证样本的 80%。
- Log-loss 不比市场差超过 0.2%。
- Brier 至少优于市场 0.5%。
- RPS 不比市场差超过 0.2%。
- ECE 不高于 0.03。
- 样本足够时，按比赛日配对 bootstrap 后优于市场的概率至少 80%。

未通过门槛的模型保留为 challenger，但 `ModelRegistry.resolve()` 默认不加载。`train --promote`、`models --promote` 和注册表 API 共用同一个门槛，只有显式研究参数 `--force-promote/--force` 可以越过，且不能被当作生产证据。

## 数据体检与模型卡

`FootballDataProvider.read_many()` 在进入训练前完成：

- 多 CSV/目录合并与稳定排序。
- 按日期、主队、客队去重；冲突赛果直接终止。
- 联赛代码、赛季、球队、日期范围和赔率来源统计。
- 赔率覆盖、短样本和跨赛季警告。

每次训练保存 `dataset_profile.json` 与自包含 `training_report.html`。模型卡包含特征协议版本、模型家族、预测时点、各验证窗口、晋级检查和稳定性区间。

## 阵容与情报

推荐输入 `AvailabilityFact`：

- 球队、球员、状态、位置。
- 预计分钟变化。
- 来源 URL、观测时间和可信度。
- 事件 fingerprint。

确定性层把事实映射为最多 12% 的进攻/防守 xG 调整。旧的 `IntelEvidence.impact` 仅为兼容路径，继续受单条与总量边界限制。

## 双轨结论

方向状态描述概率分布的清晰程度：

- `strong`：最高概率至少 50%，且领先第二结果至少 18 个百分点。
- `moderate`：最高概率至少 40%，且领先第二结果至少 8 个百分点。
- `slight`：有有效概率分布，但结果差距较小。
- `unavailable`：只有中性占位先验，无法形成有效方向。

价值状态只描述目标竞彩价格：

- `candidate`：独立概率、校准状态和价格优势全部通过。
- `watch`：正向价格差尚未通过校准或强度门槛。
- `no_edge`：目标价格没有正向独立优势。
- `unverified`：方向可用，但价值缺少独立验证或存在循环比较。
- `unavailable`：目标胜平负价格尚不可比较。

旧版 `decision_state` 继续写入 JSON 以兼容历史消费者，但不再驱动新版报告主结论。

## 可追溯性

manifest 保存快照 ID、模型版本、训练截止、校准状态、参数、方向/价值计数和产物路径。API Key 不进入任何产物。
