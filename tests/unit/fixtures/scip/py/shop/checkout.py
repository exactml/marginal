from shop.order import Order, calc_total


def checkout(order: Order):
    total = calc_total(order, "EUR")
    order.save()
    return total
