/**
 * The visual editor panel's Metrics step with a metric of a type this
 * dashboard does not know (a newer server's, `ratio` here): it is shown as the
 * API sent it, read-only, never as "Conversion"; Save is off with its reason
 * as visible text, even after another metric is added; a draft with only known
 * types saves as before.
 */
import { fireEvent, screen, within } from "@testing-library/react";
import { UNKNOWN_METRIC_SAVE_REFUSAL } from "@/types/experiments";
import { SITE } from "./panel-env";
import { designEnv, designSession, goTo, openPanel, patches, settle } from "./panel-design-env";

const STORED = {
  id: "m-1",
  experiment_id: "e-1",
  name: "Revenue per order",
  description: null,
  event_name: "order",
  metric_type: "conversion",
  is_primary: true,
  aggregation_method: null,
  minimum_sample_size: null,
  expected_effect: null,
  event_value_path: null,
  lower_is_better: false,
  conversion_window_hours: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
};
const PAGES = [{ match: "prefix", url: `${SITE}/shop/` }];

const saveButton = () => screen.getByRole("button", { name: "Save" });
const rows = () => screen.getAllByTestId("visual-editor-metric");

function addEvent(name: string) {
  const input = screen.getByLabelText("An event your site already sends");
  fireEvent.change(input, { target: { value: name } });
  fireEvent.submit(input.closest("form") as HTMLFormElement);
}

describe("Metrics: a type this dashboard does not know", () => {
  it("shows it as the API sent it, never as Conversion, and read-only", async () => {
    const t = designEnv(designSession({ pages: PAGES, metrics: [{ ...STORED, metric_type: "ratio" }] }));
    await openPanel(t);
    goTo("Metrics");
    const [row] = rows();
    expect(within(row).getByTestId("visual-editor-metric-unknown")).toHaveTextContent(
      "ratio (newer than this dashboard: change it through the API)",
    );
    expect(row).not.toHaveTextContent("Conversion");
    expect(within(row).queryAllByRole("radio")).toHaveLength(0);
    expect(within(row).getByLabelText("Name")).toHaveAttribute("readonly");
  });

  it("refuses Save with visible words, even after another metric is added, and sends nothing", async () => {
    const t = designEnv(designSession({ pages: PAGES, metrics: [{ ...STORED, metric_type: "ratio" }] }));
    await openPanel(t);
    goTo("Metrics");
    addEvent("signup");
    expect(rows()).toHaveLength(2);
    expect(saveButton()).toBeDisabled();
    const status = screen.getByTestId("visual-editor-metrics-status");
    expect(status).toHaveTextContent(UNKNOWN_METRIC_SAVE_REFUSAL);
    expect(saveButton()).toHaveAttribute("aria-describedby", status.id);
    expect(screen.getByRole("button", { name: "Remove: Revenue per order" })).toBeDisabled();
    fireEvent.click(saveButton());
    await settle();
    expect(patches(t.calls)).toHaveLength(0);
  });

  it("control: known types still save", async () => {
    const t = designEnv(designSession({ pages: PAGES, metrics: [{ ...STORED, metric_type: "count" }] }));
    await openPanel(t);
    goTo("Metrics");
    addEvent("signup");
    expect(saveButton()).not.toBeDisabled();
    fireEvent.click(saveButton());
    await settle();
    expect(patches(t.calls)).toHaveLength(1);
  });
});
