export interface Line { price: number; qty: number }

export function calcTotal(order: Order, currency: string): number {
  return order.lines.reduce((s, l) => s + l.price * l.qty, 0);
}

export const orderSize = (order: Order): number => {
  return order.lines.length;
};

export class Order {
  lines: Line[] = [];
  save(): void {
    console.log("order saved");
  }
}

export class User {
  save(): void {
    console.log("user saved");
  }
}
