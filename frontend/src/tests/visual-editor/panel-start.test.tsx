/**
 * The visual editor panel's Start step (#1545): the design as saved, in the
 * experiment page's words; what keeps it from starting; what to check; and
 * two links to the experiment's page in Controlvar, where it is previewed and
 * started. The panel calls no start route and offers no preview link or code
 * of its own.
 */
import React from "react";
import { render, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { RulesSummary } from "@/components/experiments/RulesSummary";
import { splitText } from "@/components/experiments/VisualStartConfirm";
import { count, SITE } from "./panel-env";
import { designEnv, designSession, EXPERIMENT_ID, goTo, openPanel, SEGMENTS, settle } from "./panel-design-env";
import { visualDraft } from "../pages/helpers/visualExperiment";

jest.mock("@/hooks/useSegmentList", () => ({
  useSegmentList: () => ({ state: "idle", segments: [], retry: () => undefined }),
}));

const PAGES = [{ match: "prefix", url: `${SITE}/shop/` }];
const METRIC = {
  id: "m-1",
  name: "Clicks on Button 'Add to cart'",
  event_name: "buy",
  metric_type: "conversion",
  is_primary: true,
  description: null,
};
const RULES = {
  logical_operator: "AND",
  groups: [{ logical_operator: "AND", conditions: [{ attribute: "web_device", operator: "equals", value: "phone" }] }],
};

function variants(bChanges: unknown[], shares: [number, number] = [50, 50]) {
  return [
    { id: "v-control", name: "Control", is_control: true, traffic_allocation: shares[0], visual_changes: null },
    { id: "v-b", name: "Variant B", is_control: false, traffic_allocation: shares[1], visual_changes: { version: 1, changes: bChanges } },
  ];
}

const READY = {
  pages: PAGES,
  targeting_rules: RULES,
  variants: variants([{ op: "hide", selector: ".promo" }, { op: "set_text", selector: "h1", text: "Sale" }], [40, 60]),
  metrics: [METRIC],
  goals: [{ kind: "click", selector: "#buy", page: PAGES[0], event_name: "buy" }],
  mutual_exclusion_group: { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", name: "Homepage tests" },
  holdout: { percentage: 5 },
};

describe("Start: the design as saved", () => {
  it("says who can join, the split, the group, the holdout, each variant's page changes and the metrics", async () => {
    const t = designEnv(designSession(READY));
    await openPanel(t);
    goTo("Start");
    const summary = screen.getByTestId("visual-editor-start-summary");
    expect(summary).toHaveTextContent("Who can join:People who match all of these conditions:Device type is Phone");
    expect(summary).toHaveTextContent("Split: Control 40%, Variant B 60%");
    expect(summary).toHaveTextContent("Exclusion group: Homepage tests");
    expect(summary).toHaveTextContent("5% of new visitors are kept out of every experiment");
    expect(summary).toHaveTextContent("Variant B: 2 page changes");
    expect(summary).toHaveTextContent("Metrics: Clicks on Button 'Add to cart'");
    expect(summary).toHaveTextContent("Success: Clicks on Button 'Add to cart'");
    expect(summary).toHaveTextContent("How the results are judged is shown on the experiment's page.");
    count("blockers", screen.queryAllByTestId("visual-editor-blockers").length, 0);
  });

  it("says Who can join and the split in the experiment page's own words", async () => {
    const t = designEnv(designSession(READY));
    await openPanel(t);
    goTo("Start");
    const panelWho = screen.getByTestId("visual-editor-audience-words").textContent;
    const panelSplit = screen.getByText(/^Split:/).textContent;
    const page = render(<RulesSummary value={RULES} />);
    expect(panelWho).toBe(page.container.textContent);
    page.unmount();
    expect(panelSplit).toBe(`Split: ${splitText(visualDraft({ variants: visualDraft().variants.map((v, i) => ({ ...v, traffic_allocation: [40, 60][i] })) }))}`);
  });

  it("lists what keeps it from starting: no metric, no page changes", async () => {
    const t = designEnv(designSession({ ...READY, metrics: [], goals: [], variants: variants([]) }));
    await openPanel(t);
    goTo("Start");
    expect(within(screen.getByTestId("visual-editor-blockers")).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Choose what counts as success before starting.",
      "No variant has page changes yet. Add them in Page changes.",
    ]);
  });

  it("warns when a variant hides a goal's element, and about a customer ID list", async () => {
    const rules = {
      logical_operator: "AND",
      groups: [{ logical_operator: "AND", conditions: [{ attribute: "segment", operator: "in_segment", value: SEGMENTS[2].id }] }],
    };
    const t = designEnv(designSession({ ...READY, targeting_rules: rules, variants: variants([{ op: "hide", selector: "#buy" }]) }));
    await openPanel(t);
    goTo("Start");
    await settle();
    expect(within(screen.getByTestId("visual-editor-start-warnings")).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Variant B hides this element, so its visitors cannot click it.",
      "'Beta customers' is a list of customer IDs. It matches only visitors your site identifies when they sign in.",
      "Use customer ids that do not identify a person, in this list too.",
    ]);
    expect(screen.getByTestId("visual-editor-audience-words")).toHaveTextContent("segment is in segment Beta customers");
  });
});

describe("Start: where it starts", () => {
  it("links to the experiment's page in a new tab, twice; no preview link, no code, no start request", async () => {
    const t = designEnv(designSession(READY));
    await openPanel(t);
    goTo("Start");
    await settle();
    const step = screen.getByRole("heading", { name: "Start" }).closest("section") as HTMLElement;
    for (const name of ["Preview each variant", "Review and start in Controlvar"]) {
      const link = within(step).getByRole("link", { name });
      expect(link).toHaveAttribute("href", `/experiments/${EXPERIMENT_ID}`);
      expect(link).toHaveAttribute("target", "_blank");
      expect(link).toHaveAttribute("rel", "noopener noreferrer");
    }
    const hrefs = Array.from(document.querySelectorAll("a")).map((a) => a.getAttribute("href") ?? "");
    const preview = hrefs.filter((href) => /controlvar-preview|preview-links/.test(href));
    if (preview.length > 0) throw new Error(`preview link found: ${preview[0]}`);
    count("images", step.querySelectorAll("img, canvas, svg").length, 0);
    count("start requests", t.calls.filter((call) => /\/start\b/.test(call.path)).length, 0);
    count("writes", t.calls.filter((call) => call.method !== "GET" && !call.path.endsWith("/sessions")).length, 0);
  });
});

describe("accessibility", () => {
  it("has no axe issues: ready, and with blockers and warnings", async () => {
    let t = designEnv(designSession(READY));
    await openPanel(t);
    goTo("Start");
    let results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
    document.body.innerHTML = "";
    t = designEnv(designSession({ ...READY, metrics: [], variants: variants([{ op: "hide", selector: "#buy" }]) }));
    await openPanel(t);
    goTo("Start");
    results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
  });
});
