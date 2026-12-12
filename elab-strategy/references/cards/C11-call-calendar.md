# C11 日历价差（Calendar Spread）

- 状态：已上线

先定估值日。看涨日历在近月到期时仍有一张活着的远月 Call，只算两张内在价值会漏掉剩余期限。

## 结构

同标的、等量、同行权价，卖 near 买 far。分别填剩余自然日 dte、strike、premium，可记录开仓年化小数 entry_iv。另给近月结算情景 prices、届时远月年化小数 IV 列表 far_iv、连续复利利率 rate 和股息率 dividend、乘数、费用、结算方式。

## 计算口径

剩余年数=(远月天数−近月天数)÷365。用 Black–Scholes 欧式看涨公式按剩余年数及情景 IV 估价，减近月内在价值，乘张数与乘数，再扣净开仓成本及费用。开仓 IV 仅记录。assigned_day 可另列开仓后第几天被提前指派，不并入未指派路径。

## 适用条件

单独估算一比一看涨日历。明确实物或现金结算、估值时间及波动率来源。缺远月情景 IV 只说明依赖关系，不拿开仓 IV 代替。真实远月报价优先。

## 失效条件

波动率变化、离散股息、提前指派、流动性和融资会改变估值。平值到期只确定近月内在价值为零，不能断言不会指派。近月实物提前指派后交股收行权款，远月买腿仍在。欧式腿不能提前行权。不能用情景极值代替保证金或最大亏损。

## 证据

用独立风险中性期望积分核对欧式估值，未验证美式提前行权溢价。混到期不得交给单到期工具。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

核对合约的到期日、行权方式、结算时点与乘数。实物且可提前行权才填提前指派日，交割示例假定初始没有股票。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　近月到期标的100，远月剩30天，波动率20%、利率股息均零。远月每份约2.28715，减开仓成本151后整笔约赚77.72。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"C11","near":{"dte":30,"strike":100,"premium":2,"entry_iv":0.2},"far":{"dte":60,"strike":100,"premium":3.5,"entry_iv":0.21},"contracts":1,"multiplier":100,"fees":1,"prices":[100,110],"far_iv":[0.2],"rate":0,"dividend":0,"settlement":"physical","assigned_day":10}]}
```

## 公开来源

- [OIC 看涨日历](https://www.optionseducation.org/strategies/all-strategies/long-call-calendar-spread-call-horizontal)。近月到期时远月腿保留剩余期限和波动率敞口，组合保本依赖估值假设。
- [欧式看涨定价](https://www.iam.fmph.uniba.sk/institute/stehlikova/fd-en-notes/fin-der.pdf#page=40)。采用连续股息率的 Black–Scholes 公式，仅用于远月估值。
