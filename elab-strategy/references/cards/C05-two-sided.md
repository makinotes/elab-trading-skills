# C05 双向突破

- 状态：已上线

双向突破先分流。两边买期权看 C01 或 C02。若还有卖腿，先确认是否有足量外侧买腿。没有就不能判为双侧反向比例，裸卖 Call 的上涨损失可能无界。仅凭名字不填比例。

## 结构

每腿写类型、实际有符号张数 qty（正买负卖）、行权价、每单位保费和共同 dte，另给乘数、整笔费用及结算方式。double_long 按 Put、Call 等量双买，Put 执行价不高于 Call。double_backspread 从低到高为买 Put、卖 Put、卖 Call、买 Call，各侧外腿张数多于内腿。

## 计算口径

把每腿到期内在价值减去权利金后乘有符号张数与乘数，加总后减费用。计算零价、所有折点和右尾斜率，给出最差净损益，最大值空表示上方无界。

## 适用条件

普通线性兑付、同一标的、相同到期与乘数。其他比例或反向结构另算，不能强行对应。

## 失效条件

有卖腿时，中等幅度突破可能正好落入亏损区。开仓收钱仍有交割和保证金风险。下行空间受标的零价限制。

## 证据

分别用双买和双侧反向比例的到期算法验证，来源只说明对应结构的基本机制。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

方向和张数、执行价顺序、到期日、费用与结算类型。用两侧折点和尾部检验。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　示例净收199。到期100时保留199，80或120时净亏801，150时净赚2199。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"C05","structure":"double_backspread","multiplier":100,"fees":1,"settlement":"cash","legs":[{"type":"put","qty":2,"strike":80,"premium":1,"dte":30},{"type":"put","qty":-1,"strike":90,"premium":3,"dte":30},{"type":"call","qty":-1,"strike":110,"premium":3,"dte":30},{"type":"call","qty":2,"strike":120,"premium":1,"dte":30}],"prices":[50,80,100,120,150]}]}
```

## 公开来源

- [仅支撑双买同执行价这一分支](https://www.optionseducation.org/strategies/all-strategies/long-straddle)。双向突破是场景标签，需要明确是双买还是双比例，不能按标签推断腿。
