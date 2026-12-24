import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

test("selftest: the first oracle fails before any passes", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.first", { path: "/api/v1/auth/me", pick: "role" }, "VIEWER");
});
