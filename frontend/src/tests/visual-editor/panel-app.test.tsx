/**
 * The visual editor's panel renders with none of the dashboard's providers
 * (#1545). `_app.tsx` returns it inside the ErrorBoundary only: every
 * provider and wrapper below is mocked to record itself and throw once
 * mounted (so each one _app reaches is named, outermost first), the
 * dashboard's API client counts its calls, and the router counts navigations.
 */
import React from "react";
import { render, screen } from "@testing-library/react";
import type { AppProps } from "next/app";

const rendered: string[] = [];

function throwing(name: string) {
  const Provider = ({ children }: { children?: React.ReactNode }) => {
    const message = `${name} rendered for the panel`;
    rendered.push(message);
    React.useLayoutEffect(() => {
      throw new Error(message);
    });
    return <>{children}</>;
  };
  Provider.displayName = name;
  return Provider;
}

jest.mock("@/styles/globals.css", () => ({}));
jest.mock("@/contexts/ModulesContext", () => ({ ModulesProvider: throwing("ModulesProvider") }));
jest.mock("@/contexts/AuthConfigContext", () => ({ AuthConfigProvider: throwing("AuthConfigProvider") }));
jest.mock("@/contexts/AuthContext", () => ({ AuthProvider: throwing("AuthProvider") }));
jest.mock("@/contexts/EffectivePermissionsContext", () => ({
  EffectivePermissionsProvider: throwing("EffectivePermissionsProvider"),
}));
jest.mock("@/contexts/FlagEnvironmentContext", () => ({ FlagEnvironmentProvider: throwing("FlagEnvironmentProvider") }));
jest.mock("@/contexts/NotificationContext", () => ({ NotificationProvider: throwing("NotificationProvider") }));
jest.mock("@/components/AppShell", () => ({ AppShell: throwing("AppShell") }));
jest.mock("@/components/RequireAuth", () => ({ RequireAuth: throwing("RequireAuth") }));
jest.mock("@/components/ToastContainer", () => ({ ToastContainer: throwing("ToastContainer") }));

const mockApiFetch = jest.fn();
jest.mock("@/services/api", () => ({ apiFetch: (...args: unknown[]) => mockApiFetch(...args) }));

const mockPush = jest.fn();
const mockReplace = jest.fn();
jest.mock("next/router", () => ({
  useRouter: () => ({ pathname: "/visual-editor/panel", asPath: "/visual-editor/panel", push: mockPush, replace: mockReplace }),
}));

import App from "@/pages/_app";
import PanelPage from "@/pages/visual-editor/panel";
import { PANEL_TEST_ID, PANEL_READY_TEST_ID } from "@/visual-editor/PanelApp";

const fetchSpy = jest.fn();

beforeEach(() => {
  rendered.length = 0;
  mockApiFetch.mockReset();
  mockPush.mockReset();
  mockReplace.mockReset();
  fetchSpy.mockReset();
  global.fetch = fetchSpy as unknown as typeof fetch;
  jest.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  (console.error as jest.Mock).mockRestore();
});

function renderPanel() {
  const router = { pathname: "/visual-editor/panel", asPath: "/visual-editor/panel" } as AppProps["router"];
  return render(<App Component={PanelPage} pageProps={{}} router={router} />);
}

describe("V76: the panel renders outside the dashboard's providers", () => {
  it("renders the panel with no provider, no shell and no dashboard API call", async () => {
    renderPanel();
    expect(rendered).toEqual([]);
    expect(screen.getByTestId(PANEL_TEST_ID)).toBeInTheDocument();
    expect(await screen.findByTestId(PANEL_READY_TEST_ID)).toBeInTheDocument();
    expect(mockApiFetch).toHaveBeenCalledTimes(0);
    expect(fetchSpy).toHaveBeenCalledTimes(0);
  });

  it("never renders another route", async () => {
    const { container } = renderPanel();
    await screen.findByTestId(PANEL_READY_TEST_ID);
    expect(mockPush).toHaveBeenCalledTimes(0);
    expect(mockReplace).toHaveBeenCalledTimes(0);
    expect(container.querySelectorAll("main")).toHaveLength(1);
    expect(container.querySelector("form")).toBeNull();
    expect(container.querySelector("input[type=password]")).toBeNull();
  });
});
