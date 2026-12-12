from shop.order import calc_total as ct


def legacy_total(order):
    return ct(order, "USD")
