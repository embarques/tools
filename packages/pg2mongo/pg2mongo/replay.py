"""Compare frozen source fields without replacing application financial history."""
from datetime import datetime, timezone

from pg2mongo.money import cents


def same_source_value(current, expected):
    if isinstance(expected, datetime):
        if not isinstance(current, datetime):
            return False
        def milliseconds(value):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).replace(microsecond=value.microsecond // 1000 * 1000)
        return milliseconds(current) == milliseconds(expected)
    if isinstance(expected, dict):
        return isinstance(current, dict) and all(
            same_source_value(current.get(key), value) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(current, list) and len(current) == len(expected) and all(
            same_source_value(actual, wanted) for actual, wanted in zip(current, expected))
    return current == expected


def require_same_fields(current, expected, fields, label):
    for field in fields:
        if not same_source_value(current.get(field), expected.get(field)):
            raise ValueError(f"{label}: {field} differs from frozen source; reconcile before replay")


def require_same_money(current, expected, fields, label):
    for field in fields:
        if field not in current or current[field] is None or cents(current[field]) != cents(expected[field]):
            raise ValueError(f"{label}: {field} differs from frozen source; reconcile before replay")
