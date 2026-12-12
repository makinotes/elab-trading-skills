"""One fixed USD equity-option set at expiry. No fetching or contract selection."""
from decimal import Decimal

from bull_call import fields, money, rounded
import options_desk as desk
from strategy_cases import PATTERNS, STANDALONE, WITH_STOCK


SUPPORTED = frozenset("A01 A02 A07 A08 A09 A11 A12 B03 B04 B05 B06 C01 C02 C07 C08 C09 C10".split())
_COMMON = "strategy name symbol expiry strikes fees budget shocks"
_LOT = 100
# A cent quote times a one-basis-point shock has six decimal places per share.
# Keep these integers through the desk's payoff calculation, including the fee
# for the whole set. A cent per set is 100 microdollars per share.
_SCALE = 1_000_000
_CENT = _SCALE // 100
_SET_CENT = _CENT // _LOT


def _require(ok, code="invalid_spec"):
    if not ok:
        raise ValueError(code)


def validate(spec):
    """Apply card constraints after common name, symbol and trading-day checks."""
    try:
        key = spec["strategy"]
        _require(key in SUPPORTED)
        fields(spec, _COMMON + (" basis" if key in WITH_STOCK else ""))
        strikes = spec["strikes"]
        _require(isinstance(strikes, list) and len(strikes) == len(PATTERNS[key]))
        cents = [money(k) for k in strikes]
        _require(all(cents))
        if key in ("A09", "C01"):
            _require(cents[0] == cents[1])
        else:
            _require(all(a < b for a, b in zip(cents, cents[1:])))
        if key in ("C07", "C08"):
            _require((cents[0] + cents[2] == 2 * cents[1]) == (key == "C07"))
        shocks = spec["shocks"]
        _require(isinstance(shocks, list) and len(set(shocks)) == len(shocks) <= 100)
        for shock in shocks:
            _require(type(shock) in (int, float) and -100 <= shock <= 1000)
            money(abs(shock))
        _require(money(spec["budget"]) > 0)
        clean = dict(spec, strikes=[k / 100 for k in cents], shocks=list(shocks),
                     fees=None if spec["fees"] is None else money(spec["fees"]) / 100)
        if key in WITH_STOCK:
            clean["basis"] = money(spec["basis"]) / 100
        return clean
    except (KeyError, TypeError, ValueError, ArithmeticError):
        raise ValueError("invalid_spec") from None


def legs(spec):
    """One quote per distinct option, including the two-contract legs."""
    return [(kind, spec["expiry"], k)
            for (kind, _), k in zip(PATTERNS[spec["strategy"]], spec["strikes"])]


def _natural(spec, book):
    """Ordered desk positions with unit prices at the executable side of each book."""
    try:
        spot = money(book["spot"])
        quotes, expected = book["quotes"], legs(spec)
        _require(spot and isinstance(quotes, list) and len(quotes) == len(expected), "invalid_snapshot")
        positions, seen, spread = [], {}, 0
        for contract, (_, qty), q in zip(expected, PATTERNS[spec["strategy"]], quotes):
            kind, expiry, strike = contract
            k = money(strike)
            _require((q["kind"], q["expiry"], money(q["strike"])) == (kind, expiry, k),
                     "invalid_snapshot")
            depth = q.get("ask_size" if qty > 0 else "bid_size")
            _require(type(depth) is int and depth >= abs(qty), "insufficient_depth")
            bid, ask = money(q["bid"]), money(q["ask"])
            limit, other = (spot, k) if kind == "call" else (k, spot)
            _require(0 < bid <= ask and bid <= limit and ask >= limit - other, "invalid_snapshot")
            # For two strikes, the more valuable option cannot be offered below
            # the other's bid, nor can their executable credit exceed the width.
            for low, low_bid, low_ask in seen.setdefault(kind, []):
                if kind == "call":
                    _require(bid <= low_ask and low_bid - ask <= k - low, "invalid_snapshot")
                else:
                    _require(low_bid <= ask and bid - low_ask <= k - low, "invalid_snapshot")
            seen[kind].append((k, bid, ask))
            positions.append(dict(type=kind, sign=1 if qty > 0 else -1, ratio=abs(qty),
                                  strike=k * _CENT, premium=(ask if qty > 0 else bid) * _CENT))
            spread += (ask - bid) * abs(qty)
        return spot, positions, spread * _LOT / 200
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        code = "insufficient_depth" if str(exc) == "insufficient_depth" else "invalid_snapshot"
        raise ValueError(code) from None


def _usd(value):
    """Round only the final set value to cents, including negative half cents."""
    return rounded(Decimal(int(value)) * _LOT / _SCALE)


def _breakevens(profile):
    def price(x):
        return f"{x / _SCALE:.4f}".rstrip("0").rstrip(".")

    parts = [(p, price(p)) for p in profile["breakevens"]]
    for a, b in profile["breakeven_ranges"]:
        label = (f"{price(a)} 及以上" if b is None else
                 f"{price(b)} 及以下" if a == 0 else f"{price(a)} 至 {price(b)}（含两端）")
        parts.append((a, label))
    if parts:
        return "、".join(label for _, label in sorted(parts))
    return "全段盈利" if profile["max_loss"] is not None and profile["max_loss"] > 0 else "无法回本"


def _delivery(positions, metrics, notes):
    """Show gross exercise and assignment obligations without assuming offsets."""
    for kind, sign, label, unit in (
            ("put", -1, "卖 Put 指派接股需款", "USD"),
            ("call", -1, "卖 Call 全部指派交股", "股"),
            ("call", 1, "买 Call 全部行权需款", "USD"),
            ("put", 1, "买 Put 行权交股", "股")):
        matched = [p for p in positions if p["type"] == kind and p["sign"] == sign]
        if matched:
            value = (sum(p["ratio"] for p in matched) * _LOT if unit == "股" else
                     _usd(sum(p["ratio"] * p["strike"] for p in matched)))
            metrics.append([label, value, unit])
    if any(p["sign"] < 0 for p in positions):
        notes.append("卖腿可能提前被指派。其他腿即使仍在，也不会自动抵消交割义务。另核对可交割股数、资金和保证金。")
    elif {p["type"] for p in positions} == {"call", "put"}:
        notes.append("买入的 Put 实物行权须交股，缺股可能形成空头。")


def evaluate(spec, book):
    """Reprice one set with the existing card ratios and piecewise expiry engine."""
    spec = validate(spec)
    key = spec["strategy"]
    spot, positions, vs_mid = _natural(spec, book)
    sides = ["buy" if p["sign"] > 0 else "sell" for p in positions]
    quantities = [p["ratio"] for p in positions]
    gross = desk.entry_cash(positions)
    if key in ("B03", "B04"):
        width = positions[1]["strike"] - positions[0]["strike"]
        if key == "B03":
            _require(0 < gross < width, "invalid_credit")
        else:
            _require(0 < -gross < width, "invalid_debit")
    unknown = spec["fees"] is None
    net = gross - (0 if unknown else money(spec["fees"]) * _SET_CENT)
    notes = []
    if unknown:
        notes.append("费用未知，损益和保本价均未扣费。费前未超预算仍需核对费用。")
    if key in STANDALONE:
        notes.append(STANDALONE[key])
    if key == "A08":
        notes.append("仅核算指定到期的 Call，未验证 LEAPS 期限属性。未持股，不享有股息，未计续期成本。")
    if key == "B04":
        notes.append("仅计算两腿 Put 价差，不含股票。若另持股，跌破低行权价后持股仍可能继续亏损。")
    covered = key in WITH_STOCK
    basis = money(spec.get("basis", 0))
    cash = net - basis * _CENT
    if covered:
        positions.append(dict(type="stock", sign=1, ratio=1, strike=None))
        notes.append("含已持有的 100 股。损益和保本按持股成本计算，预算取按成本与按现价两种最大损失中较大者。")
    profile = desk.payoff_profile(positions, cash)
    worst, best = profile["max_loss"], profile["max_profit"]
    loss = None if worst is None else max(0, -worst)
    label = "期权净付" if net < 0 else "期权净收"
    metrics = [
        [label + ("（未扣费）" if unknown else "（扣费后）"), _usd(abs(net)), "USD"],
        ["按成本最多亏" if covered else "到期最多亏",
         "无上限" if loss is None else _usd(loss), "" if loss is None else "USD"],
        ["到期损益上限", "无上限" if best is None else _usd(best), "" if best is None else "USD"],
        ["保本价（美元/股）", _breakevens(profile), ""],
        ["标的归零损益", _usd(desk.expiry_pl(positions, 0, cash)), "USD"],
    ]
    high = money(spec["strikes"][-1]) * _CENT
    slope = sum(p["sign"] * p["ratio"] for p in positions if p["type"] in ("call", "stock"))
    metrics.append(["最高行权价处损益" if slope else "最高行权价及以上损益",
                    _usd(desk.expiry_pl(positions, high, cash)), "USD"])
    if slope:
        metrics.append(["上破最高行权价后每涨 1 美元的损益变化", slope * _LOT, "USD"])
    if covered:
        current_loss = max(0, (spot - basis) * _CENT - worst)
        metrics.append(["从现价最多亏", _usd(current_loss), "USD"])
        loss = max(loss, current_loss)
    if best is not None and best <= 0:
        notes.append("按本次报价与已知成本，任何到期价都没有正收益。")
    _delivery(positions, metrics, notes)
    within = None
    if loss is None:
        notes.append("仅作已有敞口风险检查。上涨亏损无上限，不判定预算通过。盘口估算不代表历史成交或平仓成本。")
    else:
        left = money(spec["budget"]) * _SET_CENT - loss
        if left < 0:
            within = False
        if key in ("A09", "C10"):
            notes.append("卖 Put 未核实全额现金担保，仅作风险检查，不判定预算通过。")
        else:
            metrics.append(["费前预算余额" if unknown else "预算余额", _usd(left), "USD"])
            if not unknown and left >= 0:
                within = True
    metrics.append(["较中间价增加的成本", vs_mid, "USD"])
    notes.append("每组各腿依次为" + "、".join(f"{n} 张" for n in quantities)
                 + "，每张对应 100 股。买入按卖价，卖出按买价，盘口不保证成交。"
                   "只算完整持有到期，未模拟提前指派、分红、融资或税。")
    scenarios = []
    for shock in spec["shocks"]:
        shift = int(Decimal(str(shock)) * 100)
        price = spot * (10_000 + shift)
        scenarios.append([shock, _usd(desk.expiry_pl(positions, price, cash))])
    return dict(metrics=metrics, scenarios=scenarios, sides=sides, quantities=quantities,
                notes=notes, within_budget=within)
