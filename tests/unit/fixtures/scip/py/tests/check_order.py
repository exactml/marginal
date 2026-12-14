from shop.order import Order, calc_total


def check_calc_total():
    assert calc_total(Order(), "EUR") == 0
