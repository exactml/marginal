import {
  calcTotal,
  orderSize,
  Order,
} from "./order";

export function largestFirst(orders: Order[]): Order[] {
  return [...orders].sort((a, b) => orderSize(b) - orderSize(a));
}

export function sizes(orders: Order[]): number[] {
  return orders.map(orderSize);
}

export function grandTotal(orders: Order[]): number {
  return orders.reduce((s, o) => s + calcTotal(o, "EUR"), 0);
}
