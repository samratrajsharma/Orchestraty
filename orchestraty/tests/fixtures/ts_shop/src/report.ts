import { subtotal } from "./billing"
import { rate } from "./money"
import receipt from "./receipt"

export function withTax(prices: number[]): number {
  return subtotal(prices) * 1.2
}

export function inEuros(amount: number, currency: string): number {
  return amount * rate(currency)
}

export function summary(id: string, prices: number[]): string {
  return receipt(id, prices.length)
}
