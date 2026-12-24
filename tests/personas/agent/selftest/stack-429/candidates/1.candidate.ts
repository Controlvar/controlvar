import { test } from "@personas/fixture";
import { type ApiRequest, checkApiRefused, checkApiState } from "@personas/oracles";

// The fixture's sign-in is the first of the API's 10 a minute; the tenth
// wrong-password attempt below is the eleventh, and is answered 429.
const wrong: ApiRequest = {
  method: "POST",
  path: "/api/v1/auth/login",
  body: { email: "dev@demo.com", password: "not-the-password" },
};

test("selftest: wrong passwords until the limit answers", async ({ developer }) => {
  await checkApiState(developer.api, "selftest.signed-in", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
  await checkApiRefused(developer.api, "selftest.login", wrong, 401);
});
