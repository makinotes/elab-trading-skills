# A06 车轮（Wheel）

- 状态：已上线

先核对现金能否接货，再看权利金能抵掉多少持股跌幅。未接到货可以继续卖 Put，仍持有股票才可卖备兑 Call。

## 结构

固定一批可交割股票 lot。cycles 逐笔填起止日、put 或 call、每股行权价及权利金、整笔费用。expired 无交割，assigned 按实际指派记账，closed 填每股买回价 buyback。移仓拆成平旧开新。

## 计算口径

开仓前以全额行权现金核对担保。现金加净权利金、扣费用，接股扣行权款，交股加行权款。仅在无其他资产、未平腿和负债，现金已净计交易时，终值为现金加剩余股票按 mark 的市值。初始本金只扣一次，权利金不能再减一次持股成本。

## 适用条件

单标的、实物交割、每轮整批、已确定结果，期末无活跃期权。先用 A05 对卖 Put，接股后用 A04 对备兑。

## 失效条件

连续下跌可能远超累计收入。卖 Call 限制反弹。提前指派改变交割时点，部分指派或未平仓需按真实持仓另算。

## 证据

以券款守恒核对两次卖 Put、一次买回和一次股票交割。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

逐笔成交和交割记录、实际交付股数、可用现金及期末价格。末日价格本身不证明发生指派。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　首两轮各净收 199，接股后现金 398。移仓买回净付 51，最后净收 199 并收回 10500，空仓终值 11046。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"A06","initial_cash":10000,"lot":100,"cycles":[{"start":"2025-01-01","end":"2025-02-01","type":"put","strike":100,"premium":2,"fees":1,"event":"expired"},{"start":"2025-02-01","end":"2025-03-01","type":"put","strike":100,"premium":2,"fees":1,"event":"assigned"},{"start":"2025-03-01","end":"2025-04-01","type":"call","strike":100,"premium":1,"fees":1,"event":"closed","buyback":1.5},{"start":"2025-04-01","end":"2025-05-01","type":"call","strike":105,"premium":2,"fees":1,"event":"assigned"}],"mark":90}]}
```

## 公开来源

- [Schwab 车轮](https://www.schwab.com/learn/story/three-things-to-know-about-wheel-strategy)。现金担保卖 Put，被指派接股后再以持股卖 Call，交付股票后可重启；持股下跌可能超过累计收入。
