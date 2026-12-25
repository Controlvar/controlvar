import { test } from "@personas/fixture";
import { OracleError, checkApiState } from "@personas/oracles";

// The lint refuses this file; the selftest runs it with the lint off, to show
// the gate itself refuses an oracle error that no helper decided.
test("selftest: an oracle error thrown by hand", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  throw new OracleError("selftest.forged", "expected DEVELOPER, got ADMIN");
});
