# C12 对角价差（Diagonal Spread）

- 状态：已上线

看涨对角同时改变期限和行权价。远月买权没有变成现货，近月被指派后必须单独核对交股义务。

## 结构

按 C11 填一买一卖两张不同执行价 Call。卖 near，买 far，dte 均相对最初开仓日。若需要展期，单独给 roll 的买回日 day、每单位买回价、replacement 新卖腿、增量费用、新结算价情景与远月剩余 IV。

## 计算口径

未指派时按 C11 重估。若另设实物提前指派，交割收近月执行价乘份数，初始无股则形成净空头，保留远月买权。展期是另一条未被指派的路径，成本为原净成本加买回款和费用减新收保费。改在新卖腿到期日重估远月。

## 适用条件

普通一比一线性 Call。新卖腿的绝对到期日在原两腿之间，行权价仍与远月不同。连续复利利率和股息率不变，估值使用欧式近似。

## 失效条件

提前指派可能需要借股、买股或追加资金，行权可能损失剩余时间价值。展期会改变剩余期限，交割收款不等于利润。不同估值日不能直接比较收益。

## 证据

独立积分检查剩余欧式 Call 价值，分开核对交割库存与移仓现金。 以下为可复算的虚构情景。没有对应实盘或历史成交序列，不据此推算真实收益或胜率。

## 开之前要核对的数

每腿可交割物、行权方式、货币、未平股数、两次卖出和一次买回的实际收付、远月报价、IV 与融资条件。不能把展期和被指派同时记账。

## 当下要看的数据

按套件来源顺序核对上述输入的标的、单位、来源和时点。没有数据就明确缺项，只解释可确认的部分。不能将示例参数当成用户规则。

## 用 elab 怎么算

用 `elab-model/scripts/strategy_cases.py` 读取下面格式的本地配置。按[口径](../../../elab-model/references/strategy-cases.md)保留单位、日期和警告。需要保存时先确认规则来源。实际单据走 elab-options，证据核实走 elab-research，结果复盘交给 elab-trade。

**虚构算例**　无股时第10日被指派，收10000、净空100股、仍有一张剩50天的90 Call。若未被指派，第15日展期单独净收148，新总成本853，新卖腿到期时远月尚余15天。

```json
{"source":"synthetic","as_of":"2026-12-12","currency":"USD","cases":[{"id":"C12","near":{"dte":30,"strike":100,"premium":2,"entry_iv":0.2},"far":{"dte":60,"strike":90,"premium":12,"entry_iv":0.21},"contracts":1,"multiplier":100,"fees":1,"prices":[100,110],"far_iv":[0.2],"rate":0,"dividend":0,"settlement":"physical","assigned_day":10,"roll":{"day":15,"buyback":1,"replacement":{"dte":45,"strike":105,"premium":2.5},"fees":2,"prices":[100],"far_iv":[0.2]}}]}
```

## 公开来源

- [Fidelity 看涨对角](https://www.fidelity.com/learning-center/investment-products/options/options-strategy-guide/long-diagonal-spread-calls)。典型示例为远月低执行价多头和近月高执行价空头，近月到期仍需估远月价值，须关注早指派。
- [欧式看涨定价](https://www.iam.fmph.uniba.sk/institute/stehlikova/fd-en-notes/fin-der.pdf#page=40)。采用连续股息率的 Black–Scholes 公式，仅用于远月估值。
