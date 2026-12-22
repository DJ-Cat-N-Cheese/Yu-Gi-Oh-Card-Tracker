import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { PrintingName } from "../../data/addresses";

/** The prices of a printing over time. Loaded again when prices or purchases change. */
export const priceChartQuery = (cardId: number, { code, rarity, image }: PrintingName) =>
  queryOptions({
    queryKey: ["app", "price-chart", cardId, code, rarity, image ?? null],
    queryFn: ({ signal }) =>
      take(api.GET("/api/v1/prices/chart", { params: { query: { card_id: cardId, set_code: code, rarity, ...(typeof image === "number" && { image_id: image }) } }, signal })),
  });
