import { Ledger, parse, subtotal } from "./index"

export function audit(lines: string[]): string {
  const ledger = new Ledger()
  const amounts = lines.map((line) => parse(line))
  return `${ledger.balance()} of ${subtotal(amounts)}`
}
