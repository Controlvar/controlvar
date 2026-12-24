import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

test("selftest: the developer is expected to be an admin", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "email" }, "dev@demo.com");
  await checkApiState(developer.api, "selftest.wrong", { path: "/api/v1/auth/me", pick: "role" }, "ADMIN");
});
