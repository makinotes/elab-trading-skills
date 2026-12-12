# A03 黑天鹅保险（Black Swan Hedge）

- 状态：已上线

连续续保的代价在每一期发生。一次跳跌能否补回保费，取决于跌幅和当时有没有保护。

## 结构

只记买 Put。给总预算 budget、选腿与续保规则 rule、分期 terms。按起止日期填执行价、每单位保费、总覆盖单位 units、整期费用和到期结算价。整期未成交只填日期和 missed=true。

## 计算口径

逐期赔付为 max(执行价−结算价,0)×单位数，减去当期保费及费用后累加。按相邻边界日期差统计保护空窗天数，未成交期全算空窗。按总支出判断是否超预算，不自动停买或补仓。

## 适用条件

用于审计不重叠、持至到期、相同计价币的保护腿。逐期确认买入时确为深度虚值，规则由用户给定，不据此生成成交。

## 失效条件

慢跌可能每期都没穿行权价。跳跌发生在空窗或到期前已反弹，可能没有到期赔付。不能把保险腿盈亏当组合盈亏。

## 证据

参考滚动保护基准的记账方式，期限及行权价不照搬。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

保护期、选腿规则、预算、未成交记录、每期可交易报价与合约乘数。期初以前和期末以后的空窗不在统计内。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　三期合计支出306，空窗3天，末期赔付2000，净1694，超预算6。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"A03","budget":300,"rule":"示例每月固定执行价80，未成交必记","terms":[{"start":"2025-01-01","expiry":"2025-02-01","strike":80,"premium":1,"units":100,"fees":2,"settlement":100},{"start":"2025-02-01","expiry":"2025-03-01","strike":80,"premium":1,"units":100,"fees":2,"settlement":100},{"start":"2025-03-04","expiry":"2025-04-01","strike":80,"premium":1,"units":100,"fees":2,"settlement":60}]}]}
```

## 公开来源

- [Cboe PPUT3M](https://cdn.cboe.com/api/global/us_indices/governance/Cboe_SP_500_Put_Protection_Indices_Methodology.pdf#page=3)。指数持仓配按季度到期的虚值 Put 是可复核的滚动保护范例，只可借鉴机制，不能替用户定义参数。
