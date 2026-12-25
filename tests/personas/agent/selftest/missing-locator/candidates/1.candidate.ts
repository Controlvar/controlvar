import { test } from "@personas/fixture";
import { checkApiState } from "@personas/oracles";

test("selftest: a click on an element that is not there", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  await developer.page.goto("/");
  await developer.page.getByTestId("selftest-no-such-element").click();
  await checkApiState(developer.api, "selftest.locator", { path: "/api/v1/auth/me", pick: "full_name" }, "Dev Demo");
});
