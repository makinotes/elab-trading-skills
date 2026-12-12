# F03 尾部风险保护（Tail Risk Hedge、QQQ 尾部）

- 状态：已上线

先写下组合可能亏多少，再分别问持仓保护与指数保护在这个情景能赔多少。不能假定两者同步下跌。

## 结构

portfolio_start、portfolio_end 是不含保险及预留现金的期初和期末组合价值。direct 与 proxy 各填一套 A03 续保规则及记录，同一观察期、同一支出上限 budget。

## 计算口径

裸组合盈亏=末值−初值。各方案加逐期到期赔付、减全部保费和费用。未用预算留现金且不计息。proxy_minus_direct 为指数代理方案相对直接方案的净差额。

## 适用条件

同一计价币、无外部资金流。单一持仓可用对应 Put。多资产需先拆分核对名义敞口，不能凭相关性把组合当成指数。

## 失效条件

个股跳跌而指数持平、权重漂移或保护空窗都会改变结果。代理 Put 不保证亏损下限。结算路径由使用者提供，程序不推算持仓与指数关系。

## 证据

对照不加保护、直接保护、指数代理三种口径，检查组合损失是否被重复扣减。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

组合市值、汇率、合约真实覆盖单位、滚动预算、各期结算和错配情景。只有组合跌幅时不能推算指数赔付。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　组合亏3000，两种保险都花201。直接保护赔2000，合计亏1201。指数不赔，合计亏3201。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"F03","portfolio_start":10000,"portfolio_end":7000,"budget":201,"direct":{"rule":"示例持仓对应的保护腿","terms":[{"start":"2025-01-01","expiry":"2025-02-01","strike":90,"premium":2,"units":100,"fees":1,"settlement":70}]},"proxy":{"rule":"示例指数的保护腿","terms":[{"start":"2025-01-01","expiry":"2025-02-01","strike":90,"premium":2,"units":100,"fees":1,"settlement":101}]}}]}
```

## 公开来源

- [Cboe PPUT 与 PPUT3M](https://cdn.cboe.com/api/global/us_indices/governance/Cboe_SP_500_Put_Protection_Indices_Methodology.pdf#page=3)。两个假设组合的标的、执行价规则及续保周期明确；其结果不能直接等同于其他标的或不同成分的组合。
