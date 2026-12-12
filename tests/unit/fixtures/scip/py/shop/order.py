def calc_total(order, currency):
    return sum(line.price * line.qty for line in order.lines)


def order_size(order):
    return len(order.lines)


class Order:
    def __init__(self):
        self.lines = []

    def save(self):
        print("order saved")


class User:
    def save(self):
        print("user saved")
