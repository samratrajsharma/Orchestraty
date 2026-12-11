import { subtotal } from "./billing"

// charge(amount, currency) lives in billing.ts; this file keeps its own
function charge(amount: number): number {
  return amount
}

export const label = "charge(1, 'EUR')"

export function old(prices: number[]): number {
  return charge(subtotal(prices))
}
