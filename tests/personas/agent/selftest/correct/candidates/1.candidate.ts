import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

test("selftest: the developer's email is the seeded one", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  await checkApiState(developer.api, "selftest.correct", { path: "/api/v1/auth/me", pick: "email" }, "dev@demo.com");
});
