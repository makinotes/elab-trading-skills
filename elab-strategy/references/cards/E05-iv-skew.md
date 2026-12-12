# E05 偏度交易（Skew Trading）

- 状态：已上线

这里只测偏度信号。先说明减法方向，再判断偏离历史多少。单看一侧 IV 高，无法证明存在回归机会。

## 结构

同一标的、同到期、同时间戳 stamp、同一 Delta 口径，Put 负、Call 正且绝对值相等。bid_iv 和 ask_iv 用小数，unit=decimal。observed 含时区，最长报价年龄和 IV 上限由调用方指定。

## 计算口径

put-call 取 Put 中间 IV 减 Call 中间 IV，乘100得到波动率点。保守区间下界用前者买价减后者卖价，上界反过来。call-put 调换次序。可选 history_points 填同方向同口径的此前窗口，输出相对均值之差。

## 适用条件

先固定绝对 Delta、估值方法、历史窗口和采样频率。无对应选点就报告缺项，不隔期限凑数。

## 失效条件

股息、偏斜扩张、宽价差和事件跳空都可能令回归假设失效。两点偏度不能替代全曲面或定价模型。

## 证据

用反向相减及买卖价交叉检验符号和报价范围。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

报价来源、观察时间、单位、Delta 模型、流动性和历史方向。不同步或缺一边时不给精确偏度。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　Put 中间值30%，Call 20%，差10个波动率点，区间8至12点，比此前均值高5点。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"E05","observed":"2026-12-12T10:00:30+08:00","max_age_seconds":60,"iv_ceiling":2,"put":{"symbol":"DEMO","expiry":"2027-01-12","stamp":"2026-12-12T10:00:00+08:00","unit":"decimal","delta":-0.25,"bid_iv":0.29,"ask_iv":0.31},"call":{"symbol":"DEMO","expiry":"2027-01-12","stamp":"2026-12-12T10:00:00+08:00","unit":"decimal","delta":0.25,"bid_iv":0.19,"ask_iv":0.21},"direction":"put-call","history_points":[3,5,7]}]}
```

## 公开来源

- [CME 偏度](https://www.cmegroup.com/education/courses/introduction-to-cvol/introduction-to-cvol-skew)。可比较相同绝对 Delta 或同类虚实值程度的看涨看跌隐含波动率，必须定义相减方向；与全曲线 CVOL Skew 有区别。
