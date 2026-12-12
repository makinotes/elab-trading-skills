# 按卡片比较情景

运行 `python3 elab-model/scripts/strategy_cases.py <本地 JSON>`。标准库，只读，无网络。本次新增的各情景附有虚构示例。参数由用户给出或经登记来源核实。脚本只回传来源标签，调用方核对原报价及日期。不要把演示值补进用户的输入。

- 外层 `source` 标数据来源，`as_of` 是 ISO 日期，`currency` 是同一计价单位，`cases` 按输入顺序逐个计算。多标的、多币种或不同报价时点分开处理。缺失字段、不同期限混用、报价冲突都要先核对。
- 同到期单按每张卡结构表的顺序填 `strikes`、`premiums`（每股正数或零，按行权价升序）。买卖方向与配比由卡片决定。合约数量为每腿比例乘 `contracts` **组数**，`multiplier` 是每张合约乘数。确定所有腿为同到期、同标的和同乘数后再填统一的 `dte`。非标准合约须核实可交割物。若实际腿数、比例或方向不同，改用 `options_desk.py` 逐腿录入，不能强行套名。
- 股票用整笔股数 `shares` 与每股历史成本 `stock_cost`，全部计入组合，单算期权时省略。A04 需足额覆盖，持股不足改按真实腿核对。整笔费用 `fees` 缺失时明确未计。到期情景 `prices` 至少给出一项，比较时使用相同的股数、成本、价格点、时点和费用口径。用今天价格作成本衡量未来增量时另列，不覆盖历史成本。
- 输出 `option_cash` 为期权净收付，正收负付。逐行抄录 `price / stock / options / total`（到期价、股票损益、含权利金的期权损益、扣费用后的整仓净损益），保留警告。`max_pl / min_pl` 为整笔有符号最大/最小损益，null 代表对应方向无界；`breakevens` 只针对当前组合。整段持平由 `breakeven_ranges` 单列，两个端点均含，右端 null 表示上方无界。
- 跨期、指派、交割现金、移仓、真实保证金与到期情景必须分列。报价、库存、合约规格或实际账户条件不齐就报告缺项。未估算的金额不能填成零。

历史路径按[重放说明](strategy-replay.md)传入。A09 填两个相等行权价，先 Call 后 Put；B05 填低、高行权价，每腿单位报价一次。A11、A12、A09 和 B05 预设均不含股票。

## 只核对题设

教学或假设情景可按[入口字段说明](../../elab/SKILL.md#题设计算)，把单个对象或对象数组经标准输入传给 `python3 -B elab-model/scripts/scenario.py`，输出标为 hypothetical。此入口不能表示实时行情、成交单或核验后的账户状态。未知费用时不要声明是含费结果；如另算未计费情景，明确写出。真实来源与日期仍走上文。

- payoff 只支持确认同标的、同一结算时点、同一合约乘数的普通线性到期情景。min_pl 与 max_pl 均为有符号整笔金额，null 表示该方向无界。stock_alone 为纯持股，versus_stock 为叠加的期权和整笔费用带来的差额。
- call_delivery 仅列已发生的实物卖出看涨指派，余下的买入看涨不自动行权。仅适用同标的、同交割单位、剩余期权共同到期、没有其他未平卖腿的情景。closed_pl 为 null 表示补股后仍有未平腿。
- ordered=true 表示使用用户明确给出的先后顺序，期间编号从 1 开始。只限 A06、F05、F06、G02、G03。F06 的 periods 改为每期两端收益数组。已给真实日期时优先用带日期的输入。禁止倒推未知时间或以未来数据补当前观察。
- C11、C12 的 far_marks 是与 prices 一一对应的近月结算时远月单位价格，和模型输入互斥，不能用开仓成本替代。另设展期时两次估值使用各自的模型输入。E05、E06 在纯假设入口可不提供额外 IV 上限，缺上限仍须检查单位、时效与同步性。

**虚构示例**　假设持有 50 股、每股成本 20，另有一张交付 50 股的卖出看涨。比较到期时两种股价下的整仓结果。

```sh
printf '%s\n' '{"id":"payoff","single_expiry":true,"shares":50,"stock_cost":20,"multiplier":50,"legs":[["call",-1,25,1]],"prices":[15,35],"fees":2}' | python3 -B elab-model/scripts/scenario.py
```

到期 15 时纯股亏 250，含卖腿净亏 202。到期 35 时纯股赚 750，含卖腿净赚 298。两种结果已各扣整笔费用 2。

## 其他方法与变体

先按下列说明确认所需字段，再读卡内输入和解释。E05、E06 的观察日须与外层日期一致。G01 至 G03 的截止日不能晚于外层日期。F01 的外层货币为 USD，带 btc 后缀的量以 BTC 计。

- [A06 车轮](../../elab-strategy/references/cards/A06-wheel.md)　固定一批可交割股票 lot。cycles 逐笔填起止日、put 或 call、每股行权价及权利金、整笔费用。expired 无交割，assigned 按实际指派记账，closed 填每股买回价 buyback。移仓拆成平旧开新。

- [A03 黑天鹅保险](../../elab-strategy/references/cards/A03-tail-insurance.md)　只记买 Put。给总预算 budget、选腿与续保规则 rule、分期 terms。按起止日期填执行价、每单位保费、总覆盖单位 units、整期费用和到期结算价。整期未成交只填日期和 missed=true。

- [F03 尾部风险保护](../../elab-strategy/references/cards/F03-portfolio-hedge.md)　portfolio_start、portfolio_end 是不含保险及预留现金的期初和期末组合价值。direct 与 proxy 各填一套 A03 续保规则及记录，同一观察期、同一支出上限 budget。

- [E05 偏度交易](../../elab-strategy/references/cards/E05-iv-skew.md)　同一标的、同到期、同时间戳 stamp、同一 Delta 口径，Put 负、Call 正且绝对值相等。bid_iv 和 ask_iv 用小数，unit=decimal。observed 含时区，最长报价年龄和 IV 上限由调用方指定。

- [E06 期限结构](../../elab-strategy/references/cards/E06-term-iv.md)　near 与 far 按 E05 的小数双边 IV、时间戳和时效字段输入，匹配同标的、同符号同 Delta。target_days 是两端之间的目标自然日数。event_dates 只列观察日后至远月到期的已核事件，空表代表未提供。

- [F05 核心-卫星配置](../../elab-strategy/references/cards/F05-core-satellite.md)　capital 为期初本金。weights、periods 各期小数收益和输出部位按核心、卫星、现金排序。权重非负且和为1，rebalance_every 指每几期末恢复原权重，fee_rate 为买卖单边费率。

- [F06 杠铃与相关性控制](../../elab-strategy/references/cards/F06-barbell.md)　weights 是两端固定非负权重。periods 按日期提供同期同频的两列小数收益。window 为配对观测数。loss_threshold 是共同下跌阈值的正数，shocks 为自定的两端压力收益。

- [A10 鳄鱼嘴](../../elab-strategy/references/cards/A08-leaps-call.md)　限定首腿为实值买入 Call，其余平值附近腿逐条填。qty 正买负卖，填实际整张、每单位权利金、行权价和同一 dte。settlement 明确 physical 或 cash，multiplier 另填。spot 为参照股价。

- [F01 加密指数增强](../../elab-strategy/references/cards/A04-covered-call.md)　外层 USD。仅示范 Deribit BTC 反向 Call、乘数1、BTC 担保记账，amount 为卖出数量，spot_btc 是原持币数。每单位保费、总费用以 BTC 计，现货成本、行权价与交割价以美元计。

- [C05 双向突破](../../elab-strategy/references/cards/C05-two-sided.md)　每腿写类型、实际有符号张数 qty（正买负卖）、行权价、每单位保费和共同 dte，另给乘数、整笔费用及结算方式。double_long 按 Put、Call 等量双买，Put 执行价不高于 Call。double_backspread 从低到高为买 Put、卖 Put、卖 Call、买 Call，各侧外腿张数多于内腿。

- [F04 低成本做多波动率](../../elab-strategy/references/cards/F04-long-vol.md)　同一到期、时点、乘数和预算上限。reference 与 alternative 各按 C05 的逐腿格式填买卖张数、保费与整笔费用。另填整仓 Delta、Gamma、每波动率点 Vega，及经过 elapsed_days 后每腿同标的价、同 IV 条件下的估值 later_marks。

- [G01 顺大逆小](../../elab-strategy/references/cards/G01-trend-pullback.md)　large 和 small 各填周期结束时间 end（带时区）、最高、最低、收盘。cutoff 是观察截止时刻。trend_bars 为连续递降的收盘数，key_level 与 exit_level 是事前确定的阻力和较低退出位。

- [G02 箱体突破](../../elab-strategy/references/cards/G02-range-breakout.md)　bars 给带时区的结束时刻 end、最高、最低、收盘。cutoff 截断未收盘数据。lookback 规定此前箱体长度，wait_bars 为突破后最长等待期，tolerance 为回踩相对容差。

- [G03 假突破](../../elab-strategy/references/cards/G03-failed-breakout.md)　按时间升序输入 bars 的 end（带时区）、最高、最低、收盘。观察至 cutoff。lookback 为取前高的此前期数，wait_bars 是突破后允许跌回的期数。

- [C11 日历价差](../../elab-strategy/references/cards/C11-call-calendar.md)　同标的、等量、同行权价，卖 near 买 far。分别填剩余自然日 dte、strike、premium，可记录开仓年化小数 entry_iv。另给近月结算情景 prices、届时远月年化小数 IV 列表 far_iv、连续复利利率 rate 和股息率 dividend、乘数、费用、结算方式。

- [C12 对角价差](../../elab-strategy/references/cards/C12-call-diagonal.md)　按 C11 填一买一卖两张不同执行价 Call。卖 near，买 far，dte 均相对最初开仓日。若需要展期，单独给 roll 的买回日 day、每单位买回价、replacement 新卖腿、增量费用、新结算价情景与远月剩余 IV。
