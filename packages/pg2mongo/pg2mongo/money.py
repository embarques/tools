"""Import-boundary cent normalization matching the API's two-decimal rounding."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def cents(value):
    try:
        amount = Decimal(str(0 if value is None else value))
        if not amount.is_finite():
            raise ValueError('Money must be finite')
        return amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError('Invalid monetary value') from exc


def amount(value):
    return float(cents(value))


def balanced_accounts(accounts):
    if not accounts:
        raise ValueError('Journal accounts are required')
    debit = credit = Decimal(0)
    for account in accounts:
        dr, cr = cents(account.get('debit')), cents(account.get('credit'))
        if dr < 0 or cr < 0 or (dr > 0 and cr > 0):
            raise ValueError('Account line must contain one nonnegative debit or credit')
        debit += dr
        credit += cr
    if debit <= 0 or debit != credit:
        raise ValueError(f'Unbalanced journal: debit={debit}, credit={credit}')
    return debit
