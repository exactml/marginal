import { calcTotal, Order } from "./order";

export function checkout(order: Order): number {
  const total = calcTotal(order, "EUR");
  order.save();
  return total;
}
