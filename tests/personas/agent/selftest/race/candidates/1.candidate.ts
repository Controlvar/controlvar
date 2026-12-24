import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

// The selftest renames the developer as soon as the API has answered the
// first read of this path: the helper's later reads see the new name.
test("selftest: the developer's new name, read until it settles", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  await checkApiState(
    developer.api,
    "selftest.race",
    { path: "/api/v1/auth/me?selftest=race", pick: "full_name" },
    "Raced Demo",
  );
});
