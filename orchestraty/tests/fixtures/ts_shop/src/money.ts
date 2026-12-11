export type Cents = number

const RATES: Record<string, number> = { EUR: 1, USD: 1.1 }

export function cents(amount: number): Cents {
  return Math.round(amount * 100)
}

export function rate(currency: string) {
  return RATES[currency] ?? 1
}
