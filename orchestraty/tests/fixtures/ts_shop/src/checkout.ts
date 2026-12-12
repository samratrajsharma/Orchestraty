import { charge, quote, Ledger } from "./billing"

export function checkout(amount: number): string {
  const paid = charge(amount, "EUR")
  const ledger = new Ledger()
  ledger.post(paid, "checkout")
  return quote(paid, { currency: "EUR" })
}
