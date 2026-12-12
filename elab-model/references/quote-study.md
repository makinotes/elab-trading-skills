# 用真实盘口、历史波动率和到期结算核对策略

适用 A11 单独买 Put、A12 裸卖 Call 风险、A09 合成多头、B05 买一卖二看涨比例价差。只算用户给定或已确认的合约与数量。计算不下单。真实记录、会员资料和由此产生的结果留在用户授权的私有范围。

这四种均可在[我的策略工作台](../../elab-save/references/journal.md)固定一组并按需刷新。下文的 `quote_study.py` 专用于已有快照或历史记录，按指定的 `at` 核对时效，不会获取新行情。工作台的 OpenD 刷新则按实际取数完成时刻核对，盘中最多 300 秒、整组时间差最多 120 秒，盘外只作最近有效收盘参考。

## 先区分问题

- 只问概念，离线查[策略卡](../../elab-strategy/references/index.md)。给出价格就按所给数字在本地试算。只有明确要求新行情或点击工作台行情刷新时才按授权查询。意图不清时只问一次“想先了解策略，还是用最新行情算一遍？”会员雷达和恐慌指数仅在另有明确需求时读取，只作背景，不用于填补盘口。
- 题中已经给出所有数字时就地核算。没有报价时点、到期日或足量盘口，不能声称撮合可行。若只问假设足量时的算术，可用 `scenario.py` 按假设核算，单列现实缺口。不得捏造时间、库存或行情。开仓买腿用 ask、卖腿用 bid；反向平仓用相反一侧。按每腿真实数量扣费。中间价只作对照，两边一档有量仍不保证组合成交。[OIC 买卖报价说明](https://www.optionseducation.org/news/understanding-the-bid-and-ask-prices-for-options)
- 需要取数时，按[共享取数与来源规范](../../_shared/schema.md)和[研究工具登记表](../../elab-research/references/tool-registry.md)。先看来源、合约、时间和数量，再看风险。只有当日快照时，做固定报价压力测算。要估算历史策略表现，必须另有每次开仓时的对应合约和到期结算。
- 现货持仓、跨到期、提前指派或非标准交割另走 elab-options。裸卖 Call 只做风险识别。多组数量、合约乘数和价格单位分别核实。合成多头损益相对买股的差额用两种成本之差算，按实际等效股数折算。

## 指定时点的逐腿报价

用 `python3 -B elab-model/scripts/quote_study.py --snapshot <本机快照文件>`，标准输入提供参数。快照保留 source、access、symbol、currency、spot、spot_time 及 quotes。每条记录含 symbol、expiry、kind（call 或 put）、strike、multiplier、bid、ask、bid_size、ask_size、stamp，另可含 code 和年化小数 iv。报价按每单位，数量按张。当前限美股美元，每个时点须有时区，按美东日期核对。示例为虚构输入。

```json
{"symbol":"XYZ","currency":"USD","mode":"timed","at":"2026-03-10T15:50:00-04:00","max_age_seconds":60,"max_skew_seconds":20,"cases":[{"id":"B05","expiry":"2026-03-20","strikes":[80,85],"contracts":1,"multiplier":100,"fees":2}],"prices":[0,80,85,100]}
```

- `timed` 必须明确最大报价年龄、标的与各腿之间的最大时间差。采用用户或已有规则给定的容差。时间是数据源报告的更新时间，不代表每笔盘口的交易所撮合时刻。过期、未来、错日、错标的、重复腿、倒挂、非正报价、所用一侧数量不足或未知均不产生该组合的可用盘口结果。
- 明确只做同日离线参考时可传 `mode="reference"`，移除两个秒数参数。仍拒绝跨日及未来数据。绝不把被限时模式拦下的报价自动转成同步报价。报告 spot_time、各腿更新时间、时差和 cost_vs_mid（整笔开仓相对中间价多付或少收的金额，未含费用）。合约 IV 缺失保留空值。
- 要按历史环境分组，加入[重放字段](strategy-replay.md)中的 history、horizon，可选 start、details、volatility、realized，必要时指定 `--state-root <绝对路径>`。脚本将快照映射至重放模型，缺逐日发布时间时只用报价日期之前的日线，报告实际数据截止日。固定合约重放只说明风险，不产生历史交易胜率。

## 历史波动率

只给定离散收盘序列时，用 `python3 -B elab-model/scripts/realized_history.py` 读取标准输入 JSON。through 是含首尾的截止日期，closes 为按日期升序的 [日期,收盘价] 数组，lookbacks 为收益段数数组，annualization 为年化期数。输出截去的行数与最后实际观测日。至多 20 段的完整窗口附各段对数收益。缺记录不补值。数据和历史波动率要沿用其来源权限。

需要同时测算策略时，直接按[重放入口](strategy-replay.md)传入 `"realized":{"lookbacks":[20,60],"annualization":252}`。只算标的时 cases 传空数组。年化历史波动率 HV 取最近 N+1 个相邻收盘的 N 段对数收益率，以 N−1 作样本方差分母，标准差乘年化期数平方根。默认美股 252。确认复权、公司行动和日历缺口。百分位是先前完整窗口中严格低于当前 HV 的比例，值域 0 至 1，不含本次。样本不足保持空值并报告缺项。[Fidelity 历史波动率公式](https://www.fidelity.com/webcontent/ap002390-mlo-content/20.04/pdf/strategyEvaluatorHowTo.pdf#page=25)

如有指定分组条件，另在 realized 内同时给 lookback 和 threshold（年化小数），按起点日及此前的 N 段收益率分成 below、at_or_above、missing。by_realized 与 VIX、VIX3M 的 by_start 各自独立。IV 减 HV 后乘 100 才是百分点差。两种期限、时点和来源都要保留，单一差值不能证明真实盈利或适用性。历史雷达的浮动到期日列表也不能当作固定期限 IV。

## 有完整历史合约时

运行 `python3 -B elab-model/scripts/quote_study.py --settled`，从标准输入传 symbol、currency、id、through（含截止日）、max_age_seconds、max_skew_seconds、records。每次观察提供以下字段。

| 字段 | 说明 |
|---|---|
| at、snapshot、case | 开仓时点、当时的完整快照、同上单个结构。case.fees 是持有到期这一口径的整笔费用。无可核费用须明确假设，不能默认零费用。 |
| settlement | symbol、currency、date、source、basis 为 settlement、price 为已核实到期结算值。使用与合约对应的结算口径，不拿其他日期收盘替代。 |
| environment | 可选。date、vix、vix3m，用开仓日的两条收盘指数做事后分组。缺项单列，不把盘后才知道的信息当成盘中信号。 |
| exit | 可选。at、snapshot、fees，用同来源同批合约的另一时点反向盘口做独立平仓情景。此时 case.fees 只填共同的开仓费，exit.fees 为另计平仓费用，要求到期无另行费用。不能将两条路径相加。 |

逐笔核对 requested、matched、excluded 和 reasons，再按实际有效样本数报告。不存在匹配观测时不给胜率。相同合约及盘口时间只计一次，同一标的同到期的结算价冲突则剔除该日期。数量或乘数不同，不合并比较金额极值。起始价格与最终结算都可追溯，也仍属于报价模拟。未逐笔验证提前行权、组合成交、滑点、持有路径和资金约束，不称真实账户回报。
