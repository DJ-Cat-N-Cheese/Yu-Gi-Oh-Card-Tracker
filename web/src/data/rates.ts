import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";
import type { components } from "../api/schema";
import { today } from "./money";

type Schemas = components["schemas"];
export type Rate = Schemas["RateOut"];
export type Rates = Schemas["RatesOut"];

/** What one euro was worth on a day. `rate` is null if nobody knows; its `day` can be before the one asked for. */
export const rateQuery = (currency: string, date: string) => queryOptions({
  queryKey: ["purchases", "rate", currency, date],
  queryFn: ({ signal }) => take(api.GET("/api/v1/exchange-rates/{currency}", { params: { path: { currency }, query: { date } }, signal })),
  enabled: /^[A-Z]{3}$/.test(currency) && currency !== "EUR" && date !== "" && date <= today(),
});

/** Today's rates and those entered by hand. */
export const ratesQuery = queryOptions({
  queryKey: ["purchases", "rates"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/exchange-rates", { signal })),
});
