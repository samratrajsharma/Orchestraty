import type { Cents } from "./money"

export interface ChargeOptions {
  currency: string
  note?: string
}

function fee(amount: Cents): Cents {
  return Math.round(amount * 0.03)
}

export function charge(amount: Cents, currency: string): Cents {
  return amount + fee(amount)
}

export function refund(id: string, amount: Cents): boolean {
  return id.length > 0 && amount > 0
}

export function transfer(from: string, to: string, amount: Cents): string {
  return `${from}->${to}:${amount}`
}

export function quote(amount: Cents, options: ChargeOptions): string {
  return `${amount} ${options.currency}`
}

export function subtotal(prices: Cents[]): number {
  return prices.reduce((sum, price) => sum + price, 0)
}

export function parse(text: string): Cents
export function parse(text: string, radix: number): Cents
export function parse(text: string, radix = 10): Cents {
  return parseInt(text, radix)
}

export class Ledger {
  private entries: Cents[] = []

  post(amount: Cents, memo: string): void {
    this.entries.push(amount)
  }

  balance(): Cents {
    return this.entries.reduce((sum, entry) => sum + entry, 0)
  }
}
