/**
 * The visual editor panel's Metrics step (#1545): a click picked on the page
 * ([Use this click] only fills the panel), a page someone visits, or an event
 * the site already sends; what each type counts, in words; the click goal's
 * warnings; and Save: one PATCH with the design's version, the metrics and
 * the goals together, every stored metric field the step does not show sent
 * back as stored.
 */
import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { eventNameFor } from "@/visual-editor/design";
import { count, message, postedOfType, SITE, type TestEnv } from "./panel-env";
import { designEnv, designSession, ETAG_1, ETAG_2, goTo, openPanel, patches, settle, writes } from "./panel-design-env";

const PAGES = [
  { match: "prefix", url: `${SITE}/shop/` },
  { match: "exact", url: `${SITE}/thank-you` },
];
const BUTTON_PICK = {
  selector: "#buy",
  matches: 1,
  tag: "button",
  text: "Add to cart",
  text_only: true,
  attributes: { type: "button" },
  styles: {},
  in_picture: false,
};
const STORED_METRIC = {
  id: "m-1",
  experiment_id: "e-1",
  name: "Purchases",
  description: "Orders placed",
  event_name: "purchase",
  metric_type: "conversion",
  is_primary: true,
  aggregation_method: "sum",
  minimum_sample_size: 400,
  expected_effect: 0.07,
  event_value_path: "amount",
  lower_is_better: false,
  conversion_window_hours: 48,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
};

function variants(bChanges: unknown[]) {
  return [
    { id: "v-control", name: "Control", is_control: true, traffic_allocation: 50, visual_changes: null },
    { id: "v-b", name: "Variant B", is_control: false, traffic_allocation: 50, visual_changes: { version: 1, changes: bChanges } },
  ];
}

function deliver(t: TestEnv, data: unknown): void {
  act(() => {
    t.self.dispatchEvent(message(data, SITE, t.parent));
  });
}

const saveButton = () => screen.getByRole("button", { name: "Save" });
const metricRows = () => screen.queryAllByTestId("visual-editor-metric");
type Sent = { design_etag: string; metrics: Record<string, unknown>[]; goals: Record<string, unknown>[] };

/** Fails naming a goal whose event no metric in the same save measures. */
function goalsMeasured(sent: Sent): void {
  const missing = sent.goals.filter((goal) => !sent.metrics.some((metric) => metric.event_name === goal.event_name));
  if (missing.length > 0) throw new Error(`metrics missing goal's event ${String(missing[0].event_name)}`);
}

/** Opens the Metrics step and makes the page's button a click goal. */
async function pickButtonGoal(t: TestEnv): Promise<void> {
  await openPanel(t);
  goTo("Metrics");
  fireEvent.click(screen.getByRole("button", { name: "Pick a click on the page" }));
  deliver(t, { cv: 1, type: "picked", ...BUTTON_PICK });
  fireEvent.click(screen.getByRole("button", { name: "Use this click" }));
}

describe("Metrics: a click on the page", () => {
  it("[Use this click] makes the pick a metric named after it, with a click goal; nothing is saved", async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await pickButtonGoal(t);
    expect(screen.getByText("Chosen: Button 'Add to cart'. Nothing is saved yet.")).toBeInTheDocument();
    const [row] = metricRows();
    expect((within(row).getByLabelText("Name") as HTMLInputElement).value).toBe("Clicks on Button 'Add to cart'");
    expect(row).toHaveTextContent("Counts clicks on an element of the page.");
    expect(row).toHaveTextContent("Primary metric");
    await settle();
    count("writes", writes(t.calls).length, 0);
  });

  it("says what each type counts: at least once, or how many times", async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await pickButtonGoal(t);
    const radios = within(metricRows()[0]).getAllByRole("radio");
    const words = radios.map((radio) => radio.parentElement?.textContent ?? "");
    if (words[0] !== "The share of visitors in the test who click it at least once") throw new Error(`conversion reads ${JSON.stringify(words[0])}`);
    if (words[1] !== "How many times each visitor clicks it") throw new Error(`count reads ${JSON.stringify(words[1])}`);
    expect((radios[0] as HTMLInputElement).checked).toBe(true);
  });

  it("after a pick from the page outline, focus moves to [Use this click]", async () => {
    const user = userEvent.setup();
    const t = designEnv(designSession({ pages: PAGES }));
    await openPanel(t);
    goTo("Metrics");
    await user.click(screen.getByRole("button", { name: "Page outline" }));
    deliver(t, { cv: 1, type: "outline_result", items: [BUTTON_PICK] });
    await user.click(screen.getByRole("button", { name: "Button 'Add to cart'" }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Use this click" }));
    expect(screen.getByText("Picked: Button 'Add to cart'.")).toBeInTheDocument();
  });

  it('a pick in progress stops when the step changes', async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await openPanel(t);
    fireEvent.click(screen.getByRole('button', { name: 'Pick an element on the page' }));
    goTo('Metrics');
    const modes = postedOfType(t.parent, 'mode').map((post) => (post.message as { mode: string }).mode);
    if (modes[modes.length - 1] !== 'interact') throw new Error(`the page is left in ${modes[modes.length - 1]} mode`);
    expect(screen.getByRole('button', { name: 'Pick a click on the page' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Stop picking' })).toBeNull();
  });

  it('a click goal is counted on the page the last preview ran on', async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await openPanel(t);
    deliver(t, { cv: 1, type: 'applied', report: { path: '/thank-you', results: [] } });
    goTo('Metrics');
    fireEvent.click(screen.getByRole('button', { name: 'Pick a click on the page' }));
    deliver(t, { cv: 1, type: 'picked', ...BUTTON_PICK });
    fireEvent.click(screen.getByRole('button', { name: 'Use this click' }));
    fireEvent.click(saveButton());
    await settle();
    const [goal] = (patches(t.calls)[0].body as Sent).goals;
    if (JSON.stringify(goal.page) !== JSON.stringify(PAGES[1])) throw new Error(`goal counted on ${JSON.stringify(goal.page)}, not the previewed page`);
  });

  it("a pick in the Metrics step leaves the page changes' pick alone", async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await openPanel(t);
    goTo("Metrics");
    fireEvent.click(screen.getByRole("button", { name: "Pick a click on the page" }));
    deliver(t, { cv: 1, type: "picked", ...BUTTON_PICK });
    goTo("Page changes");
    expect(screen.queryByText("Picked: Button 'Add to cart'.")).toBeNull();
  });
});

describe("Metrics: a page someone visits, and an event the site sends", () => {
  it("adds a page-view goal with its metric, and says where it counts", async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await openPanel(t);
    goTo("Metrics");
    fireEvent.change(screen.getByLabelText("A page someone visits"), { target: { value: "1" } });
    fireEvent.click(within(screen.getByLabelText("A page someone visits").closest("form") as HTMLElement).getByRole("button", { name: "Add" }));
    const [row] = metricRows();
    expect((within(row).getByLabelText("Name") as HTMLInputElement).value).toBe(`Visits to ${SITE}/thank-you`);
    expect(row).toHaveTextContent("Visits to /thank-you count only if Controlvar's script is on that page and the page is on shop.example.");
    expect(within(row).getAllByRole("radio")[0].parentElement).toHaveTextContent("The share of visitors in the test who visit it at least once");
  });

  it("adds a metric on an event the site sends, with no goal", async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await openPanel(t);
    goTo("Metrics");
    fireEvent.change(screen.getByLabelText("An event your site already sends"), { target: { value: "signup" } });
    fireEvent.submit(screen.getByLabelText("An event your site already sends").closest("form") as HTMLFormElement);
    fireEvent.click(saveButton());
    await settle();
    const sent = patches(t.calls)[0].body as Sent;
    expect(sent.metrics.map((m) => [m.name, m.event_name])).toEqual([["signup", "signup"]]);
    expect(sent.goals).toEqual([]);
  });
});

describe("Metrics: Save", () => {
  it("sends one PATCH with the version, the metrics and the goals together, each goal's event a metric's", async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await pickButtonGoal(t);
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
    const sent = patches(t.calls)[0].body as Sent;
    expect(Object.keys(sent).sort()).toEqual(["design_etag", "goals", "metrics"]);
    goalsMeasured(sent);
    expect(sent.design_etag).toBe(ETAG_1);
    expect(sent.goals).toEqual([{ kind: "click", selector: "#buy", page: PAGES[0], event_name: "clicks_on_button_add_to_cart" }]);
    expect(sent.metrics[0]).toMatchObject({ name: "Clicks on Button 'Add to cart'", event_name: "clicks_on_button_add_to_cart", metric_type: "conversion", is_primary: true });
  });

  it("sends back every stored field the step does not show", async () => {
    const t = designEnv(designSession({ pages: PAGES, metrics: [STORED_METRIC] }));
    await openPanel(t);
    goTo("Metrics");
    fireEvent.change(within(metricRows()[0]).getByLabelText("Name"), { target: { value: "Orders" } });
    fireEvent.click(saveButton());
    await settle();
    const [metric] = (patches(t.calls)[0].body as Sent).metrics;
    const kept = {
      description: "Orders placed",
      aggregation_method: "sum",
      minimum_sample_size: 400,
      expected_effect: 0.07,
      event_value_path: "amount",
      lower_is_better: false,
      conversion_window_hours: 48,
    };
    for (const [field, value] of Object.entries(kept)) {
      if (metric[field] !== value) throw new Error(`stored field lost: ${field} ${JSON.stringify(metric[field])} != ${JSON.stringify(value)}`);
    }
    expect(metric.name).toBe("Orders");
  });

  it("removing a click metric removes its goal; the next metric becomes the primary one", async () => {
    const goal = { kind: "click", selector: "#buy", page: PAGES[0], event_name: "buy" };
    const metrics = [
      { ...STORED_METRIC, name: "Buys", event_name: "buy" },
      { ...STORED_METRIC, id: "m-2", name: "Signups", event_name: "signup", is_primary: false },
    ];
    const t = designEnv(designSession({ pages: PAGES, metrics, goals: [goal] }));
    await openPanel(t);
    goTo("Metrics");
    fireEvent.click(screen.getByRole("button", { name: "Remove: Buys" }));
    fireEvent.click(saveButton());
    await settle();
    const sent = patches(t.calls)[0].body as Sent;
    expect(sent.goals).toEqual([]);
    expect(sent.metrics.map((m) => [m.event_name, m.is_primary])).toEqual([["signup", true]]);
  });

  it("takes the answer's version and starts the step again from what was stored", async () => {
    const t = designEnv(designSession({ pages: PAGES }), {
      patch: (call) => {
        const body = call.body as Sent;
        return {
          status: 200,
          body: designSession({ pages: PAGES, design_etag: ETAG_2, metrics: body.metrics.map((m, i) => ({ ...m, id: `m-${i}` })), goals: body.goals }),
        };
      },
    });
    await pickButtonGoal(t);
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByTestId("visual-editor-metrics-status")).toHaveTextContent("All changes saved");
    fireEvent.click(within(metricRows()[0]).getAllByRole("radio")[1]);
    fireEvent.click(saveButton());
    await settle();
    expect(patches(t.calls).map((call) => (call.body as Sent).design_etag)).toEqual([ETAG_1, ETAG_2]);
    expect((patches(t.calls)[1].body as Sent).metrics[0].metric_type).toBe("count");
  });

  it("one Save click is one write, even with a check that trusts the form's submit too", async () => {
    const t = designEnv(designSession({ pages: PAGES }), {}, () => true);
    await pickButtonGoal(t);
    fireEvent.submit(saveButton().closest("form") as HTMLFormElement);
    await settle();
    count("writes after the form's submit", writes(t.calls).length, 0);
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
  });
});

describe("Metrics: a click goal's warnings", () => {
  it("says when a variant hides the goal's element", async () => {
    const goal = { kind: "click", selector: "#buy", page: PAGES[0], event_name: "buy" };
    const t = designEnv(
      designSession({ pages: PAGES, variants: variants([{ op: "hide", selector: "#buy" }]), metrics: [{ ...STORED_METRIC, event_name: "buy" }], goals: [goal] }),
    );
    await openPanel(t);
    goTo("Metrics");
    const warnings = screen.queryAllByTestId("visual-editor-goal-warning").map((w) => w.textContent);
    expect(warnings).toEqual(["Variant B hides this element, so its visitors cannot click it."]);
  });

  it("says when the variant's last preview did not find the goal's element", async () => {
    const goal = { kind: "click", selector: "#buy", page: PAGES[0], event_name: "buy" };
    const t = designEnv(
      designSession({
        pages: PAGES,
        variants: variants([{ op: "set_text", selector: "#buy", text: "Buy now" }]),
        metrics: [{ ...STORED_METRIC, event_name: "buy" }],
        goals: [goal],
      }),
    );
    await openPanel(t);
    deliver(t, { cv: 1, type: "applied", report: { path: "/shop/", results: [{ index: 0, outcome: "not_found" }] } });
    goTo("Metrics");
    const warnings = screen.queryAllByTestId("visual-editor-goal-warning").map((w) => w.textContent);
    expect(warnings).toEqual(["Not found in Variant B"]);
  });

  it("says nothing when the variant leaves the element alone", async () => {
    const goal = { kind: "click", selector: "#buy", page: PAGES[0], event_name: "buy" };
    const t = designEnv(
      designSession({ pages: PAGES, variants: variants([{ op: "hide", selector: ".promo" }]), metrics: [{ ...STORED_METRIC, event_name: "buy" }], goals: [goal] }),
    );
    await openPanel(t);
    deliver(t, { cv: 1, type: "applied", report: { path: "/shop/", results: [{ index: 0, outcome: "applied" }] } });
    goTo("Metrics");
    count("goal warnings", screen.queryAllByTestId("visual-editor-goal-warning").length, 0);
  });
});

describe("a new goal's event name", () => {
  it("is lower-case letters, digits and underscores, unique, at most 100 characters, never an exposure's", () => {
    expect(eventNameFor("Clicks on Button 'Add to cart'", [])).toBe("clicks_on_button_add_to_cart");
    expect(eventNameFor("Clicks on Button 'Add to cart'", ["clicks_on_button_add_to_cart"])).toBe("clicks_on_button_add_to_cart_2");
    expect(eventNameFor("Exposure", [])).toBe("exposure_2");
    expect(eventNameFor("Experiment exposure", [])).toBe("experiment_exposure_2");
    expect(eventNameFor("!!!", [])).toBe("goal");
    const long = eventNameFor("x".repeat(300), ["x".repeat(90)]);
    expect(long.length).toBeLessThanOrEqual(100);
    expect(long).toMatch(/^[a-z0-9_]{1,100}$/);
  });

  it("two clicks named alike get two event names", async () => {
    const t = designEnv(designSession({ pages: PAGES }));
    await pickButtonGoal(t);
    fireEvent.click(screen.getByRole("button", { name: "Pick again" }));
    deliver(t, { cv: 1, type: "picked", ...BUTTON_PICK, selector: "#buy-2" });
    fireEvent.click(screen.getByRole("button", { name: "Use this click" }));
    fireEvent.click(saveButton());
    await settle();
    const sent = patches(t.calls)[0].body as Sent;
    expect(sent.metrics.map((m) => m.event_name)).toEqual(["clicks_on_button_add_to_cart", "clicks_on_button_add_to_cart_2"]);
    goalsMeasured(sent);
  });
});

describe("accessibility", () => {
  it("has no axe issues: a pick, the metrics with a warning, and read-only", async () => {
    const goal = { kind: "click", selector: "#buy", page: PAGES[0], event_name: "buy" };
    const t = designEnv(
      designSession({ pages: PAGES, variants: variants([{ op: "hide", selector: "#buy" }]), metrics: [{ ...STORED_METRIC, event_name: "buy" }], goals: [goal] }),
      { patch: () => ({ status: 400, body: { detail: "This experiment was started." } }) },
    );
    await openPanel(t);
    goTo("Metrics");
    fireEvent.click(screen.getByRole("button", { name: "Pick a click on the page" }));
    deliver(t, { cv: 1, type: "picked", ...BUTTON_PICK, selector: "#other" });
    let results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Use this click" }));
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("This experiment was started.");
    results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
  });
});
