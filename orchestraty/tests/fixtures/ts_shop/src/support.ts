import { refund, transfer } from "@/billing"

export function goodwill(id: string): string {
  if (refund(id, 500)) {
    return transfer("shop", id, 500)
  }
  return ""
}
