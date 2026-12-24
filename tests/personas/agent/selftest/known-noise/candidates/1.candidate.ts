import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

// This session lists one known-noise entry that nothing here produces.
test("selftest: no page visited, no noise met", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  await checkApiState(developer.api, "selftest.noise", { path: "/api/v1/auth/me", pick: "email" }, "dev@demo.com");
});
