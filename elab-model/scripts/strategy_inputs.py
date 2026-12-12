"""Input checks shared by strategy case calculators."""
import math


def number(value, name, low=None):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if low is not None and value < low:
        raise ValueError(f"{name} must be >= {low}")
    return value


def positive(value, name):
    if number(value, name) <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def whole(value, name):
    if not float(positive(value, name)).is_integer():
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


def required(obj, *keys):
    for k in keys:
        if k not in obj or obj[k] is None or obj[k] == "":
            raise ValueError(f"missing {k}")


def exact(obj, keys):
    if not isinstance(obj, dict):
        raise ValueError("expected object")
    extra = set(obj) - set(keys.split())
    if extra:
        raise ValueError(f"unknown fields: {sorted(extra)}")


def vector(items, name, low=0):
    if not isinstance(items, list) or not items:
        raise ValueError(f"missing {name} series")
    return [number(x, name, low) for x in items]
