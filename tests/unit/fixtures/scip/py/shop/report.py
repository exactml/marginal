from shop.order import (
    calc_total,
    order_size,
)


def largest_first(orders):
    return sorted(orders, key=order_size, reverse=True)


def grand_total(orders):
    return sum(calc_total(order, "EUR") for order in orders)
