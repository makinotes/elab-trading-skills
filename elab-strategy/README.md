# elab-strategy · 策略卡库

查策略的结构与失效条件，用自己的数据比较方案。持有同样数量的股票，保护性 Put、领口与 Put 价差各能保护哪一段跌幅？股价反弹后各自还能保留多少收益？

- **查卡**　[策略索引](references/index.md)列出 37 张独立卡和 2 个变体。A10 见 A08 中的「鳄鱼嘴」，F01 见 A04 中的「加密指数增强」。其他条目列出暂不收录的原因。
- **算情景**　提供对应策略的参数、报价日期和来源。整仓比较还要有持股数、成本、合约数量和费用。日历与对角只估算卡片规定的近月到期情景。
- **看证据**　卡片列出可核实的机制与输入要求。有历史数据时，先分清标的价格统计、规则重演与实际交易结果。价格区间触及率不能代表策略获利概率。
- **自己定规则**　可核对车轮与续保现金流，比较波动率报价或组合配置，检验突破条件和 VIX 分档。工具不选标的、合约或交易方向。

也可以问“按这两份同一时点的报价算 E06 期限差”“用我的阈值重演 VIX 分档”“历史上，从任一天的收盘算起，随后 45 个交易日内收盘跌破起点九成的频率有多高？”。想查期权阅读材料可看[书单](references/books.md)。

核对单子用 [elab-options](../elab-options/README.md)。输入方法见[策略情景](../elab-model/references/strategy-cases.md)和[历史价格窗口](../elab-model/references/price-windows.md)。概念解释用 [elab-deconstruct](../elab-deconstruct/README.md)。

[EdgeLab Trading Skills · 全部功能](../README.md) · [完整执行说明](SKILL.md)
