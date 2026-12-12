# E06 期限结构（Term Structure）

- 状态：已上线

同一标的近远端 IV 的差值反映曲线形态。个股缺一端报价时不能拿 F02 的指数比值补齐。

## 结构

near 与 far 按 E05 的小数双边 IV、时间戳和时效字段输入，匹配同标的、同符号同 Delta。target_days 是两端之间的目标自然日数。event_dates 只列观察日后至远月到期的已核事件，空表代表未提供。

## 计算口径

近端减远端中间 IV 乘100得到波动率点。总方差按 IV²×天数计算，按目标日期线性插值，除以目标天数再开方得到小数 IV。远端总方差下降时暂不插值。both 为两端都含事件，far_only 仅远端包含。

## 适用条件

同一套定价、年化和时区口径。固定 Delta 选点不等于固定执行价。先对齐日期及结算时间。

## 失效条件

财报或跳跃风险跨过一个到期日，会让平滑插值失真。倒挂不等于必然回归。缺端点时下一步是补同口径报价，此前不外推、不计算两端总方差。

## 证据

只借用总方差插值方法。此处使用两个选定报价，不构造 VIX。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

同一标的期权链、IV 单位、期限、事件时间和流动性。检查买卖价差与总方差变化。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　20天20%、40天30%，近减远为负10点。30天插值为√(2.2÷30)，约27.08%。事件仅落在远端。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"E06","observed":"2026-12-12T10:00:30+08:00","max_age_seconds":60,"iv_ceiling":2,"near":{"symbol":"DEMO","expiry":"2027-01-01","stamp":"2026-12-12T10:00:00+08:00","unit":"decimal","delta":0.5,"bid_iv":0.19,"ask_iv":0.21},"far":{"symbol":"DEMO","expiry":"2027-01-21","stamp":"2026-12-12T10:00:00+08:00","unit":"decimal","delta":0.5,"bid_iv":0.29,"ask_iv":0.31},"target_days":30,"event_dates":["2027-01-10"]}]}
```

## 公开来源

- [Cboe 期限结构](https://www.cboe.com/tradable_products/vix/term_structure)。VIX 与 VIX3M 分别对应 S&P 500 的 30 天及 3 个月预期波动率；该指数曲线不能替代其他标的的 IV。
- [Cboe 总方差插值](https://cdn.cboe.com/resources/vix/VIX-Decomposition-2025-08-01.pdf#page=28)。用于说明时间权重和方差换算，不将指数结果当作个股 IV。
