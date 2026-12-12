# B01 牛市看涨价差的本地筛选与试算

适用于同一只美股、同一到期日、买一张低行权价 Call 加卖一张高行权价 Call 的标准合约。每张对应 100 股，一次计算一组。先确认标的、计划开仓区间、要查看的到期范围和每笔最大亏损预算。用户说“下周开仓”时，到期日可以更远。费用未知可留空。用户有候选行权价或到期价格情景时才加入对照，不把预算当作选股或交易授权。

用户可以只给脱敏报价。只在已获授权的情况下从其本机读取行情。原始快照、历史数据、结果和 HTML 默认均留在用户的私有范围内。资料沿用 [来源和权限约定](../../_shared/schema.md)，不把原始行情写入公开仓库。工具不读取账户、不下单。

## 从一份虚构输入开始

下方的 XYZ、日期、金额与报价均为演示。将这段 JSON 放在用户授权的本地工作目录，文件名为 `request.json`。从套件根调用下方脚本，也可以使用其绝对路径。

```json
{
  "as_of": "2025-01-03",
  "entry_start": "2025-01-06",
  "entry_end": "2025-01-10",
  "expiry_start": "2025-01-10",
  "expiry_end": "2025-01-17",
  "holidays": [],
  "budget": 500,
  "fees": null,
  "contracts": 1,
  "snapshots": [{
    "source": "synthetic", "access": "public", "symbol": "XYZ", "currency": "USD",
    "spot": 100, "spot_time": "2025-01-03T16:00:00-05:00",
    "quotes": [
      {"symbol":"XYZ","expiry":"2025-01-17","kind":"call","strike":100,"multiplier":100,"bid":5,"ask":5.1,"bid_size":2,"ask_size":3,"iv":0.32,"stamp":"2025-01-03T15:59:59-05:00"},
      {"symbol":"XYZ","expiry":"2025-01-17","kind":"call","strike":105,"multiplier":100,"bid":2,"ask":2.1,"bid_size":2,"ask_size":3,"iv":0.31,"stamp":"2025-01-03T15:59:58-05:00"}
    ]
  }],
  "examples": [{"symbol":"XYZ","entry":"2025-01-06","expiry":"2025-01-17","strikes":[100,105]}],
  "shocks": [-5, 0, 5, 10]
}
```

```bash
python3 -B elab-model/scripts/bull_call.py < request.json |
  python3 -B elab-model/scripts/spread_report.py --output report.html
```

报告要求目标目录已经存在，文件名未占用。计算脚本单独运行时，标准输出是 JSON。上例净付每股 3.10 美元，一组最大亏损 310 美元，最大盈利 190 美元，到期保本价 103.10 美元，费用未知。交互页离线运行，手工改价只影响试算。下一交易日需重新核实盘口。

## 读取合约与日线

- 每个标的一份 `snapshots` 元素，最多 20 个不同标的。标的代码为 1 至 6 位大写英文字母。币种为 USD。数据标签 `source` 用短名称，如 synthetic、manual、futu_snapshot，勿填含凭据的网址。权限 `access` 为 public、member 或 private。
- 如用户明确授权使用本机富途，按[连接说明](../../_shared/broker-connectors.md)确认 OpenD、行情权限和运行脚本的 Python 已有富途 SDK。对每个标的分别执行 `python3 -B elab-research/scripts/call_chain.py --symbol XYZ --expiry-start 2025-01-10 --expiry-end 2025-01-17`，将虚构代码和日期替换成用户指定的查询范围。每次的 JSON 输出直接作为一份 snapshot。脚本只向本机查询期权链和行情快照，分批读取、校验代码和合约规格，无订阅操作。未授权、不可用或不完整时说明缺口，接受用户给出的同格式报价，不填造价格。
- 日期以美东为准。标的与合约时间戳必须有时区，例如 `2025-01-03T15:59:59-05:00`。可加 `at` 指定快照日的截止时刻。标的与两腿需同属 `as_of` 当日且不晚于截止时刻或当前时间。所有结果均为同日离线参考。各时间戳是源端更新时间，不能证明能同步成交。
- 报价、行权价和预算为美元，精确到美分。买卖量为整数张，缺失请传 null。IV 输入为年化小数，可省略。只收标准 Call。可选 `code` 使用富途美股期权编码。每个到期日的行权价仅允许出现一次。
- `entry_start` 至 `entry_end` 是开仓区间。`expiry_start` 至 `expiry_end` 是到期区间，起点不早于开仓起点，终点不早于开仓终点。全部含端点。核对[美股期权交易日历](https://www.cboe.com/about/hours/us-options/)，在 `holidays` 填入区间内全部休市日期，提前收盘日算一个交易日。工具不联网推断节假日。期限按开仓日收盘至到期日收盘计算，同日到期不做日线窗口统计。
- 可选 `history` 按标的给出，例如 `{"XYZ":{"source":"synthetic","basis":"close","closes":[["2025-01-02",99],["2025-01-03",100]]}}`。可选 `vix` 和 `vix3m` 同时给出，均是相同格式的日期与点位数组。日线严格按日期递增，不能晚于快照日。仅使用正数，保留数据口径 close 或 adj_close。缺失交易日会影响窗口，先检查数据连续性。
- 也可在计算脚本上加 `--state-root <已确认的状态根>`，只读取该根的 `strategy/data/` 下指定本地 CSV。将上面的 `"closes":[...]` 换成 `"file":"XYZ_daily.csv"`，指数分别用 `"vix":{"file":"VIX_daily.csv"}`、`"vix3m":{"file":"VIX3M_daily.csv"}`。文件命名需与代码一致，包含 date 与对应价格列。数据源、获取和权限按[工具登记表](../../elab-research/references/tool-registry.md)执行。

## 如何读结果

1. 先看 `symbols` 下每个标的的 `total` 和 `cut`。otherday 代表非快照日，null 代表无正双边价，cross 代表倒挂，depth 代表双边任一挂单不足一张或未知，invalid 包括不符合范围、合约规格或时间戳校验的记录。合约链外的缺失无法估计，不能把未提供误报为零机会。
2. 再看 `n`，按到期日给出符合预算且有正收益空间的配对数。令净付为买腿 Ask 减卖腿 Bid，必须大于零。总成本为每股净付乘 100 加一组总费用。总成本不超过单笔预算，并严格低于价宽乘 100。费用为 null 或省略时只做费前核对。数量含深度价内或价外配对，不代表成交质量、独立机会或推荐顺序。
3. `examples` 只计算明确给出的组合。先检查 `reason`，存在缺腿、非正净付或扣费后无盈利空间时不给有效结果。超预算的对照会显示 `within_budget=false`。金额均以美元表示。loss 是正数表示的最大亏损，profit 是最大盈利，be 是到期保本价，need 是保本所需涨跌百分数，vs_mid 为一组相对中间价多付的金额。把 `shocks` 的百分数作为终值冲击，全精度计算到期价值后将整笔盈亏四舍五入到美分。直接引用 `scenarios`，不要另行估算。
4. 历史部分把每段相邻收盘价的变化率作用在本次参考价上。每个 `history` 分组依次列窗口数、终值不高于买腿数、终值严格超过保本价数、终值达到或超过卖腿数。后两项会重叠。all 为全部，lower、higher、equal、missing 为起点 VIX 相对 VIX3M 偏低、偏高、相等或缺失。hv 为截至最后日线的 20 日与 60 日历史波动率，按对数收益样本标准差及 252 日年化。样本不足返回 null。重叠窗口描述的是股价路径，不包含历史期权报价，不能当成策略胜率。
5. 给渲染器的 `price`、`b` 和 `chains` 中的行权价、买价、卖价用整数美分。每条记录依次为行权价、买价、卖价、买量、卖量、美东时间、IV 百分数。hv 也用百分数。其余报价输入和示例结果用美元。来源日期和时点保持独立。

[结构与交割风险](../../elab-strategy/references/cards/B01-bull-call-spread.md)需随结论说明。完整持有到期的理论损益不等于盘中平仓价。短腿可能提前被指派，只有长腿行权时可能需准备行权价乘 100 的股票交割资金。费用、滑点、交割与留股风险须分别核对。

## 从分析直接到手记

在用户要求按预算筛查、对照候选或生成交互页时，优先用这一入口。已经提供的条件不重复追问。关键条件缺失时，一次确认标的、开仓区间、到期范围和每组风险预算，明确费用是否已知。候选行权价与假设涨跌幅可选。不给出替用户决定的方向、合约、交易日或价格。

~~~bash
python3 -B elab-model/scripts/bull_call_run.py --state-root "<状态根>" < request.json
~~~

上面的虚构输入可直接运行。已有同格式快照就直接传入。已授权使用本机富途时，可删掉 snapshots 字段并加 `--futu XYZ`，以实际标的替换 XYZ，多个代码用空格分开。不经明确授权不加该选项。日线和波动数据按需填写，缺数据不声称已复核。自研雷达只作独立的同日环境证据，按 elab-research 的权限、时间和来源规则标注，不填成某条合约报价。

- 只分析时生成单独的私人报告。回执 `report` 为路径。直接使用回执的 examples、scenarios 和费用字段，核对组数与每个情景的涨跌幅，避免手抄时重算或交换数值。用户未给候选时不替他指定，在报告内逐项选择。
- 需要同步存档时，按[存档输入](../../elab-save/references/session-input.md)传私人记录，追加 `--save "<脱敏存档JSON>" --slug "<项目>" --status open` 或已确认的 resolved。工具填写报告文件名和标的。已有报告无需再生成，按 elab-save 正常保存并传对应文件名。若回执 archive_unconfirmed，先核对是否已有同笔记录，再决定是否补存。
- 回执 `saved.journal.path` 为[投研手记](../../elab-save/references/journal.md)固定入口。工作台里可以固定本人选定的两档参数，再用新行情重算。原分析页不会被覆盖。
