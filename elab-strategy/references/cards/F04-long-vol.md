# F04 低成本做多波动率（Cheap Long Vol）

- 状态：已上线

先说明想保留哪一侧的大波动收益、净方向和允许损耗。首付更低并不能证明取得了同等保护。

## 结构

同一到期、时点、乘数和预算上限。reference 与 alternative 各按 C05 的逐腿格式填买卖张数、保费与整笔费用。另填整仓 Delta、Gamma、每波动率点 Vega，及经过 elapsed_days 后每腿同标的价、同 IV 条件下的估值 later_marks。

## 计算口径

比较含费用净成本、给定的整仓敞口、两侧到期损益和最差值。unchanged_pl 为同条件下后续合计市值减初始净成本，含已计费用，不等于纯 Theta。pl_difference 为备选减基准，worse_at 列出变差的测试价。

## 适用条件

报价、估值与希腊值需由外部同口径取得。现金余款不计息。比较前先核对净 Gamma、Vega 与 Delta 目标，负凸性结构不能当成等效做多。

## 失效条件

便宜可能来自更远的行权价、更低的 Vega 或额外卖腿。双买主要检查尾部净赔付减少与时间损耗。若含卖腿或融资，再检查保证金。左右尾部是互斥情景，不加总，不重复扣保费。

## 证据

用双买跨式对双买宽跨式，观察远端价格上的收益差。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

预算、核心风险限额、两侧压力点、全腿估值、费用、预期持有期与敞口。无后续估值不猜时间损耗。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　含费成本802与202，节省600。到期70或130时，宽跨都比跨式少赚400。第10天给定估值下分别亏202和122。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"F04","multiplier":100,"settlement":"cash","prices":[70,100,130],"elapsed_days":10,"budget":810,"reference":{"legs":[{"type":"put","qty":1,"strike":100,"premium":4,"dte":30},{"type":"call","qty":1,"strike":100,"premium":4,"dte":30}],"fees":2,"later_marks":[3,3],"delta":0,"gamma":4,"vega":22},"alternative":{"legs":[{"type":"put","qty":1,"strike":90,"premium":1,"dte":30},{"type":"call","qty":1,"strike":110,"premium":1,"dte":30}],"fees":2,"later_marks":[0.4,0.4],"delta":1,"gamma":2,"vega":14}}]}
```

## 公开来源

- [仅作为双买波动率的比较基准](https://www.optionseducation.org/strategies/all-strategies/long-straddle)。应在相同目标敞口下比较保费、时间损耗及两侧保护差异。
- [OIC 双买结构对比](https://www.optionseducation.org/strategies/all-strategies/long-strangle-long-combination)。宽跨通常保费较低，但通常需要更大波动达到保本，需比较降低成本后牺牲的敞口。
