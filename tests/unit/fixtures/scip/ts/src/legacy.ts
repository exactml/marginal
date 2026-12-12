import { calcTotal as ct, Order } from "./order";

export function legacyTotal(order: Order) {
  return ct(order as any, "USD");
}
