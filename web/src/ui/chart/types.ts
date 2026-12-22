/** The prices of one printing or product over time, as the server sends them. */
export interface PricePoint {
  date: string;
  value: number | null;
  low: number | null;
  high: number | null;
  confidence: "high" | "medium" | "low" | "none" | null;
  /** What the source itself said, where `value` is a corrected one. */
  raw?: number | null;
  rate?: number | null;
  /** First day an average covers; `date` is the last. */
  from_date?: string | null;
}

export interface PriceSeries {
  id: string;
  item_ref: string;
  source: string;
  currency: string;
  kind: "combined" | "trend" | "average" | "archived" | "converted";
  starts_on: string | null;
  /** False: it is not sure which version the source means, so its prices are only a range. */
  link_confirmed: boolean;
  points: PricePoint[];
}

export interface PriceEvent {
  date: string;
  type: "purchase" | "sale" | "opening";
  quantity: number;
  /** For one piece. */
  amount: number | null;
  currency: string;
  reference?: string | null;
}

export interface PriceHistory {
  series: PriceSeries[];
  events: PriceEvent[];
  revision: string;
  rule_version: string;
}
