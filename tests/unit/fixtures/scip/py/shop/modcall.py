import shop.order
from shop.config import RATES


def via_module(order):
    return shop.order.calc_total(order, "EUR") * RATES["EUR"]
