import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

// The selftest renames the developer after the stack's second reset only.
test("selftest: the developer keeps the seeded name", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  await checkApiState(developer.api, "selftest.flaky", { path: "/api/v1/auth/me", pick: "full_name" }, "Dev Demo");
});
