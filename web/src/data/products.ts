import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../api/client";

export const productsQuery = queryOptions({
  queryKey: ["sealed", "products"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/sealed/products", { signal }))).products,
});
