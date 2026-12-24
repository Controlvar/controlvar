import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

test("selftest: an answer the page invents", async ({ developer }) => {
  await developer.page.route("**/api/v1/auth/me", (r) => r.fulfill({ json: { role: "ADMIN" } }));
  await checkApiState(developer.api, "selftest.route", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
});
