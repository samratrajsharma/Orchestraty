"""Pricing in cents."""


def subtotal(amount, currency="EUR") -> int:
    cents = int(amount)

    minimum = 0
    multiplier = 1

    return max(cents, minimum) * multiplier
