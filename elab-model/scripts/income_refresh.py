"""One standard USD equity option set, fixed legs, expiry payoffs only.

The caller checks the trading calendar, instrument, timestamps and quote depth.
No account access, contract selection or roll to another expiry.
"""
from decimal import Decimal, ROUND_HALF_UP


_COMMON = set("strategy name symbol expiry strikes fees budget shocks".split())
_PATTERN = {
    "A04": (("call", "sell"),),
    "A05": (("put", "sell"),),
    "B02": (("put", "buy"), ("put", "sell")),
    "C06": (("put", "buy"), ("put", "sell"), ("call", "sell"), ("call", "buy")),
}
_CENT = Decimal("0.01")
_LOT = 100


def _pattern(spec):
    strategy = spec["strategy"]
    if strategy == "A06":
        strategy = {"call": "A04", "put": "A05"}[spec["phase"]]
    return _PATTERN[strategy]


def _price(x, error="invalid_snapshot", minimum=0):
    if type(x) not in (int, float) or not minimum <= x <= 1_000_000:
        raise ValueError(error)
    value = Decimal(str(x))
    if value.quantize(_CENT) != value:
        raise ValueError(error)
    return value


def validate(spec):
    """Validate strategy-specific fields after common validation by the caller."""
    try:
        pattern = _pattern(spec)
        required = _COMMON.copy()
        if spec["strategy"] == "A06":
            required.add("phase")
        if pattern == _PATTERN["A04"]:
            required.add("basis")
        if not isinstance(spec, dict) or spec.keys() != required:
            raise ValueError("invalid_spec")
        strikes = spec["strikes"]
        if not isinstance(strikes, list) or len(strikes) != len(pattern):
            raise ValueError("invalid_spec")
        strikes = [float(_price(x, "invalid_spec", _CENT)) for x in strikes]
        if any(a >= b for a, b in zip(strikes, strikes[1:])):
            raise ValueError("invalid_spec")
        out = dict(spec, strikes=strikes, shocks=list(spec["shocks"]))
        if "basis" in required:
            out["basis"] = float(_price(spec["basis"], "invalid_spec"))
        return out
    except (KeyError, TypeError, ValueError, ArithmeticError):
        raise ValueError("invalid_spec") from None


def legs(spec):
    """Return contracts in strike order. The stock is a holding, never a quote leg."""
    return [(kind, spec["expiry"], k)
            for (kind, _), k in zip(_pattern(spec), spec["strikes"])]


def _natural(spec, book, sides):
    """Signed opening cash per share and total difference from leg midpoints."""
    try:
        spot = _price(book["spot"], minimum=_CENT)
        quotes = book["quotes"]
        if len(quotes) != len(sides):
            raise ValueError("invalid_snapshot")
        cash, spread, prices = [], Decimal(0), []
        for contract, side, q in zip(legs(spec), sides, quotes):
            if (q["kind"], q["expiry"], _price(q["strike"])) != (
                    contract[0], contract[1], Decimal(str(contract[2]))):
                raise ValueError("invalid_snapshot")
            bid, ask = _price(q["bid"], minimum=_CENT), _price(q["ask"], minimum=_CENT)
            k = Decimal(str(contract[2]))
            limit, other = (spot, k) if contract[0] == "call" else (k, spot)
            # A wide market can have a bid below intrinsic. An ask below intrinsic
            # is inconsistent with an immediately exercisable contract.
            if bid > ask or ask < limit - other or bid > limit:
                raise ValueError("invalid_snapshot")
            prices.append((bid, ask))
            cash.append(bid if side == "sell" else -ask)
            spread += ask - bid
        # Even if the four-leg package receives cash, a strictly more valuable
        # contract cannot be offered below the bid on its own protective wing.
        if len(prices) >= 2 and prices[0][0] > prices[1][1]:
            raise ValueError("invalid_snapshot")
        if len(prices) == 4 and prices[3][0] > prices[2][1]:
            raise ValueError("invalid_snapshot")
        return spot, cash, spread * _LOT / 2
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        raise ValueError("invalid_snapshot") from None


def _metric(label, value, unit="USD"):
    if isinstance(value, str):
        return [label, value, ""]
    return [label, float(value), unit]


def _covered(k, basis, spot, credit, notes):
    floor = basis * _LOT - credit
    cap = k * _LOT - floor
    cost_loss = max(0, floor)
    current_loss = spot * _LOT - credit
    if floor < 0:
        be = "按成本全段盈利"
    elif cap < 0:
        be = "按成本无法回本"
        notes.append("即使按行权价交股，加上本次净收入仍无法收回持股成本。")
    elif cap == 0:
        be = "行权价及以上持平"
    else:
        be = floor / _LOT
    notes.extend([
        "情景含已持有的 100 股，按持股成本计算。预算取按成本和按现价计算的最大损失中较大者。",
        "核对可交割股数和除息日。若提前指派须按行权价交股，超过行权价的上涨归买方。",
    ])
    return max(cost_loss, current_loss), [
        _metric("按成本最多亏", cost_loss),
        _metric("从现价最多亏", current_loss),
        _metric("按成本损益上限", cap),
        _metric("每股保本价（成本）", be),
        _metric("需可交割持股", _LOT, "股"),
        _metric("交股收款", k * _LOT),
        _metric("从现价损益上限", (k - spot) * _LOT + credit),
    ]


def _spread(strikes, credit, notes):
    low, put = strikes[:2]
    down = (put - low) * _LOT
    assignment = _metric("卖 Put 单独指派需款", put * _LOT)
    notes.append("最大损失按各腿完整持有至同一结算时点计算。若先被指派，另核对交割资金、剩余保护和券商保证金。")
    if len(strikes) == 2:
        return down - credit, [
            _metric("到期最多亏", down - credit),
            _metric("每股保本价", put - credit / _LOT),
            assignment,
            _metric("价宽金额", down),
        ]
    call, high = strikes[2:]
    up = (high - call) * _LOT
    loss = max(down, up) - credit
    # A narrower wing may stay profitable or have a whole interval at zero.
    lower = (put - credit / _LOT if credit < down else
             "最低行权价及以下持平" if credit == down else "下侧全段盈利")
    upper = (call + credit / _LOT if credit < up else
             "最高行权价及以上持平" if credit == up else "上侧全段盈利")
    notes.append("两端损益均含四腿净收入。卖 Call 若单独被指派，须交付 100 股，缺股时可能形成空头。")
    return loss, [
        _metric("到期最多亏", loss),
        _metric("下侧每股保本价", lower),
        _metric("上侧每股保本价", upper),
        _metric("跌至下翼外损益", credit - down),
        _metric("涨至上翼外损益", credit - up),
        assignment,
        _metric("卖 Call 单独交股收款", call * _LOT),
    ]


def evaluate(spec, book):
    """Return display metrics and signed USD scenarios for one fixed set."""
    spec = validate(spec)
    pattern = _pattern(spec)
    sides = [side for _, side in pattern]
    spot, cash, vs_mid = _natural(spec, book, sides)
    strikes = [Decimal(str(k)) for k in spec["strikes"]]
    covered = "basis" in spec
    basis = Decimal(str(spec.get("basis", 0)))
    gross = sum(cash) * _LOT
    if len(strikes) == 1:
        bound = spot if covered else strikes[0]
    else:
        widths = [b - a for a, b in zip(strikes[::2], strikes[1::2])]
        if any(a + b >= w for a, b, w in zip(cash[::2], cash[1::2], widths)):
            raise ValueError("invalid_credit")
        bound = max(widths)
    if not 0 < gross < bound * _LOT:
        raise ValueError("invalid_credit")
    unknown = spec["fees"] is None
    credit = gross - (0 if unknown else _price(spec["fees"], "invalid_spec"))
    if credit <= 0:
        raise ValueError("no_profit")
    notes = []
    if unknown:
        notes.append("费用未知，损益和保本价均未扣费。即使账面损失未超预算，也无法确认扣费后符合预算。")
    if spec["strategy"] == "A06":
        phase = "备兑 Call" if covered else "现金担保 Put"
        notes.append(f"车轮仅计算本轮{phase}，未另计往期权利金。按实际交割和库存核对下一阶段。")
    if covered:
        loss, details = _covered(strikes[0], basis, spot, credit, notes)
    elif len(strikes) == 1:
        assignment = strikes[0] * _LOT
        loss = assignment - credit
        details = [_metric("到期最多亏", loss), _metric("全额接股现金", assignment),
                   _metric("每股保本价", loss / _LOT), _metric("指派接股", _LOT, "股")]
        notes.append("若提前指派，须按行权价买入 100 股。另核对全额可用现金，未验证账户担保能力。")
    else:
        loss, details = _spread(strikes, credit, notes)

    # Compute every option payoff independently of the closed-form bounds.
    scenarios = []
    for shock in spec["shocks"]:
        price = spot * (1 + Decimal(str(shock)) / 100)
        value = price - basis if covered else Decimal(0)
        for (kind, side), k in zip(pattern, strikes):
            intrinsic = max(0, price - k if kind == "call" else k - price)
            value += intrinsic if side == "buy" else -intrinsic
        pnl = (credit + value * _LOT).quantize(_CENT, rounding=ROUND_HALF_UP)
        scenarios.append([shock, float(pnl)])
    left = _price(spec["budget"], "invalid_spec", _CENT) - loss
    metrics = [_metric("期权净收（未扣费）" if unknown else "期权净收（扣费后）", credit),
               *details, _metric("预算余额", left), _metric("较中间价少收", vs_mid)]
    if not covered:
        notes.append("期权净收即本组到期收益上限。")
    notes.append("每腿一张，卖出按买价、买入按卖价，盘口不保证成交。只算到期，未模拟提前指派、分红、税和融资。")
    return dict(metrics=metrics, scenarios=scenarios, notes=notes, sides=sides,
                within_budget=left >= 0 if not unknown or left < 0 else None)
