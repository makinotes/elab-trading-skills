# F06 杠铃与相关性控制（Barbell）

- 状态：已上线

两端配置能否分散风险，重点看共同下跌时分别损失多少。总体相关性可能掩盖最差时段。

## 结构

weights 是两端固定非负权重。periods 按日期提供同期同频的两列小数收益。window 为配对观测数。loss_threshold 是共同下跌阈值的正数，shocks 为自定的两端压力收益。

## 计算口径

逐窗按去均值乘积和除以两组离差平方和乘积的平方根算 Pearson 相关系数。两端同时跌幅达到阈值时计一次。最差一期及假设冲击分别列权重乘收益，合计为组合收益。

## 适用条件

按固定权重比较单期损失贡献，未模拟实际再平衡费用。先按日期对齐可交易时段、币种和复权口径。

## 失效条件

零方差相关性无定义。缺任一端不能当零收益。共同缺行需要原日历识别。小样本、估值滞后及极端期同步下跌会削弱分散效果。

## 证据

构造平时不相关、后四期完全同跌的序列，对照联合冲击。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

两端的风险来源、持仓权重、完整日历、窗口和危机时期。损失贡献与方差贡献应分开。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　四期滚动相关从0变到1，末窗同时跌至少10%的有3期。假设两端跌10%和50%，组合损失18%。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"F06","weights":[0.8,0.2],"periods":[{"date":"2025-01-01","returns":[0.1,0]},{"date":"2025-01-02","returns":[-0.1,0]},{"date":"2025-01-03","returns":[0,0.1]},{"date":"2025-01-04","returns":[0,-0.1]},{"date":"2025-01-05","returns":[-0.05,-0.05]},{"date":"2025-01-06","returns":[-0.1,-0.1]},{"date":"2025-01-07","returns":[-0.2,-0.2]},{"date":"2025-01-08","returns":[-0.3,-0.3]}],"window":4,"loss_threshold":0.1,"shocks":[-0.1,-0.5]}]}
```

## 公开来源

- [Schwab 相关性](https://www.schwab.com/learn/story/what-do-higher-yields-mean-retirement-income)。压力期多种风险资产可能一起下跌，低历史相关性不足以证明稳健分散。
- [Fidelity 债券杠铃](https://www.fidelity.com/learning-center/investment-products/fixed-income-bonds/bond-investment-strategies)。在债券场景以短期与长期债组合说明杠铃结构；不能外推到其他资产的最优配置。
