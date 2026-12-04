/**
 * `isolated` is the visual editor's panel and nothing else (#1545): every
 * other page keeps its kind and is still rendered inside AuthProvider, and
 * the panel's path is matched exactly, never as a prefix.
 */
import fs from "fs";
import path from "path";
import React from "react";
import { render } from "@testing-library/react";
import type { AppProps } from "next/app";
import { routeKind, type RouteKind } from "@/utils/routes";

const rendered: string[] = [];

function recording(name: string) {
  const Wrapper = ({ children }: { children?: React.ReactNode }) => {
    rendered.push(name);
    return <>{children}</>;
  };
  Wrapper.displayName = name;
  return Wrapper;
}

jest.mock("@/styles/globals.css", () => ({}));
jest.mock("@/contexts/ModulesContext", () => ({ ModulesProvider: recording("ModulesProvider") }));
jest.mock("@/contexts/AuthConfigContext", () => ({ AuthConfigProvider: recording("AuthConfigProvider") }));
jest.mock("@/contexts/AuthContext", () => ({ AuthProvider: recording("AuthProvider") }));
jest.mock("@/contexts/EffectivePermissionsContext", () => ({
  EffectivePermissionsProvider: recording("EffectivePermissionsProvider"),
}));
jest.mock("@/contexts/FlagEnvironmentContext", () => ({ FlagEnvironmentProvider: recording("FlagEnvironmentProvider") }));
jest.mock("@/contexts/NotificationContext", () => ({ NotificationProvider: recording("NotificationProvider") }));
jest.mock("@/components/AppShell", () => ({ AppShell: recording("AppShell") }));
jest.mock("@/components/RequireAuth", () => ({ RequireAuth: recording("RequireAuth") }));
jest.mock("@/components/ToastContainer", () => ({ ToastContainer: recording("ToastContainer") }));

import App from "@/pages/_app";

const PAGES_DIR = path.join(__dirname, "..", "..", "pages");
const PANEL = "/visual-editor/panel";

/** Every page's route pattern, from the files under src/pages. */
function pages(dir = PAGES_DIR): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return pages(full);
    if (!/\.tsx?$/.test(entry.name) || /^_(app|document)\./.test(entry.name)) return [];
    const route = "/" + path.relative(PAGES_DIR, full).replace(/\.tsx?$/, "").split(path.sep).join("/");
    return [route.replace(/\/index$/, "") || "/"];
  });
}

/** The kind of every page there was before the panel, as it was. */
const KINDS_BEFORE: Record<string, RouteKind> = {
  "/": "bare",
  "/login": "bare",
  "/sso/complete": "bare",
  "/auth/callback": "bare",
  "/404": "open",
  "/books": "open",
  "/docs": "open",
  "/power-calculator": "open",
  "/privacy": "open",
  "/walkthroughs": "open",
  "/account/api-keys": "protected",
  "/account/password": "protected",
  "/account/two-factor": "protected",
  "/admin": "protected",
  "/admin/api-keys": "protected",
  "/admin/audit": "protected",
  "/admin/notifications": "protected",
  "/admin/roles": "protected",
  "/admin/safety": "protected",
  "/admin/scheduler": "protected",
  "/admin/users": "protected",
  "/experiments": "protected",
  "/experiments/[id]": "protected",
  "/experiments/exclusion-groups": "protected",
  "/experiments/exclusion-groups/[id]": "protected",
  "/experiments/holdouts": "protected",
  "/experiments/interactions": "protected",
  "/experiments/new": "protected",
  "/feature-flags": "protected",
  "/feature-flags/[id]": "protected",
  "/feature-flags/approvals": "protected",
  "/feature-flags/new": "protected",
  "/results": "protected",
  "/results/[id]": "protected",
  "/segments": "protected",
  "/segments/[id]": "protected",
  "/segments/new": "protected",
  "/warehouse": "protected",
  "/warehouse/connections/[id]": "protected",
  "/warehouse/connections/new": "protected",
  "/warehouse/sources/[id]": "protected",
  "/warehouse/sources/new": "protected",
  "/workspaces": "protected",
  "/workspaces/[id]": "protected",
  "/workspaces/[id]/members": "protected",
  "/workspaces/invites/[token]": "protected",
  "/workspaces/new": "protected",
};

/** Paths that start like the panel's and are not it. */
const NEAR_MISSES = [
  "/visual-editor",
  "/visual-editor/",
  "/visual-editor/panel/",
  "/visual-editor/panel/[id]",
  "/visual-editor/panelx",
  "/visual-editor/other",
  "/visual-editor/panel.html",
  "/x/visual-editor/panel",
];

function Page() {
  return <p>page</p>;
}

function renderAt(pathname: string) {
  rendered.length = 0;
  const router = { pathname, asPath: pathname } as AppProps["router"];
  render(<App Component={Page} pageProps={{}} router={router} />);
  return [...rendered];
}

describe("R12: isolated is the panel only", () => {
  it("sees the dashboard's pages, the panel among them", () => {
    const found = pages();
    expect(found.length).toBeGreaterThan(40);
    expect(found).toContain(PANEL);
  });

  it("keeps the kind of every page there was before the panel", () => {
    const changed = Object.entries(KINDS_BEFORE)
      .filter(([route, kind]) => routeKind(route) !== kind)
      .map(([route, kind]) => `${route}: ${routeKind(route)} != ${kind}`);
    expect(changed).toEqual([]);
  });

  it("makes the panel, and only the panel, isolated", () => {
    expect(routeKind(PANEL)).toBe("isolated");
    const isolated = [...pages(), ...NEAR_MISSES].filter((route) => route !== PANEL && routeKind(route) === "isolated");
    expect(isolated).toEqual([]);
  });

  it("still renders every other page inside AuthProvider", () => {
    const outside = pages()
      .filter((route) => route !== PANEL)
      .filter((route) => !renderAt(route).includes("AuthProvider"));
    expect(outside).toEqual([]);
  });

  it("renders the panel inside none of them", () => {
    expect(renderAt(PANEL)).toEqual([]);
  });
});
