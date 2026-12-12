import * as order from "./order";
import { RATES } from "./config";

export function viaModule(o: order.Order): number {
  return order.calcTotal(o, "EUR") * RATES.EUR;
}
