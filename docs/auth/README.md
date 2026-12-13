# Authentication Documentation

| Page | What it covers |
|------|----------------|
| [How Auth Works](flow.md) | The sign-in, token and password-reset flows |
| [For Users](auth-user-guide.md) | Signing in, managing users and roles, and changing your own password |
| [SSO (SAML and OIDC, the `sso` module)](sso.md) | Single sign-on with a SAML or OIDC provider, and group-to-role mapping |
| [Cognito settings](../cognito_integration.md#required-settings) | Signing in through an Amazon Cognito user pool |
| [Testing Cognito Auth](cognito-auth-testing.md) | Running the Cognito tests |

SAML 2.0 sign-in starts from the dashboard; a sign-in started from the identity provider's portal is refused.
