import { calcTotal, Order } from "../src/order";

function testCalcTotal() {
  const o = new Order();
  return calcTotal(o, "EUR") === 0;
}
testCalcTotal();
