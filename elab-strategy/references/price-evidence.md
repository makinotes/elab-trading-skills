# 标的价格窗口的复算方法

[Cboe SPX 原始 CSV](https://cdn.cboe.com/api/global/us_indices/daily_prices/SPX_History.csv)，2026-12-12 取数，固定截取 2010-01-01 至 2024-12-31 的价格指数，共 3,774 个交易日。没有股息、权利金或交易成本。每个有完整后续窗口的收盘日作起点，分母为窗口数；期末等于边界计在区间内，过程中恰好触及算触及。只看日收盘；触及上下界可以发生在同一窗口。相邻窗口重叠，不能当成独立交易。

```bash
python3 elab-model/scripts/price_windows.py --csv SPX.csv --basis index --start 2010-01-01 --end 2024-12-31 --horizons 21 252 --levels 0.05 0.10
```

这里只验证价格路径的可能范围，不把指数变化映射成具体合约收益。历史行情有修订可能。更换标的、期限或样本请重算；复权价格、价格指数与实际行权结算价要区分。
