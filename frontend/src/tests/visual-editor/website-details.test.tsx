/**
 * One vocabulary for the website details (#1545): the details the visual
 * editor's Who can join step offers, and the ones the experiment page's rule
 * builder suggests on a visual experiment, are exactly the page script's
 * (tests/sdk-contract/visitor-attributes.json): the same keys, names and
 * closed values. No other rule builder (flags, segments, a non-visual
 * experiment) suggests them, and the app attributes keep their own names.
 */
import fs from "fs";
import path from "path";
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { TargetingRuleBuilder } from "@/components/targeting";
import { TargetingSection } from "@/components/experiments/TargetingSection";
import { COMMON_ATTRIBUTES, WEB_ATTRIBUTES, type TargetingRules } from "@/types/targeting";
import { visualDraft } from "../pages/helpers/visualExperiment";
import { designEnv, designSession, goTo, openPanel } from "./panel-design-env";

jest.mock("@/hooks/useSegmentList", () => ({
  useSegmentList: () => ({ state: "idle", segments: [], retry: () => undefined }),
}));

const REPO = path.join(__dirname, "..", "..", "..", "..");

interface Detail {
  key: string;
  label: string;
  values: { value: string; label: string }[] | null;
}

const vocabulary = (): Detail[] =>
  (JSON.parse(fs.readFileSync(path.join(REPO, "tests/sdk-contract/visitor-attributes.json"), "utf-8")) as { details: Detail[] }).details;

/** A detail list as `{key: [label, "value=Label", …]}`, sorted, so two lists compare as sets. */
function shape(details: { key: string; label: string; values?: { value: string; label: string }[] | null }[]): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const detail of [...details].sort((a, b) => a.key.localeCompare(b.key))) {
    out[detail.key] = [detail.label, ...(detail.values ?? []).map((v) => `${v.value}=${v.label}`)];
  }
  return out;
}

/** The values each closed set offers, by key: what the page script sends. */
function closedValues(details: { key: string; values?: { value: string }[] | null }[]): Record<string, string[]> {
  return Object.fromEntries(details.filter((d) => d.values).map((d) => [d.key, (d.values ?? []).map((v) => v.value).sort()]));
}

/** Fails naming the detail whose values differ, as `<key> values {…} != vocabulary {…}`. */
function sameValues(offered: Record<string, string[]>, wanted: Record<string, string[]>): void {
  for (const key of Object.keys(wanted)) {
    const a = (offered[key] ?? []).join(",");
    const b = wanted[key].join(",");
    if (a !== b) throw new Error(`${key} values {${a}} != vocabulary {${b}}`);
  }
}

describe("the website details: one vocabulary", () => {
  it("reads the vocabulary (not vacuous)", () => {
    expect(vocabulary().length).toBeGreaterThanOrEqual(9);
  });

  it("WEB_ATTRIBUTES is the vocabulary: keys, names and closed values", () => {
    sameValues(closedValues(WEB_ATTRIBUTES.map((a) => ({ key: a.value, values: a.values }))), closedValues(vocabulary()));
    expect(shape(WEB_ATTRIBUTES.map((a) => ({ key: a.value, label: a.label, values: a.values })))).toEqual(shape(vocabulary()));
  });

  it("the panel's Who can join offers exactly those details by name, and their closed values", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    fireEvent.click(screen.getAllByTestId("add-group")[0]);
    const select = screen.getByLabelText(/condition 1 detail$/) as HTMLSelectElement;
    const offered = Array.from(select.options).filter((option) => option.value.startsWith("web_"));
    const byLabel = vocabulary().map((d) => d.label).sort();
    expect(offered.map((option) => option.textContent).sort()).toEqual(byLabel);
    expect(offered.map((option) => option.value).sort()).toEqual(vocabulary().map((d) => d.key).sort());
    const panelValues: Record<string, string[]> = {};
    for (const detail of vocabulary().filter((d) => d.values)) {
      fireEvent.change(select, { target: { value: detail.key } });
      const values = screen.getByLabelText(/condition 1 value$/) as HTMLSelectElement;
      panelValues[detail.key] = Array.from(values.options)
        .map((option) => option.value)
        .filter((v) => v !== "")
        .sort();
    }
    sameValues(panelValues, closedValues(vocabulary()));
  });

  it("the experiment page suggests them on a visual experiment, named apart from the app's", () => {
    render(
      <TargetingSection experiment={visualDraft()} mayChange role="ADMIN" onPause={() => undefined} pauseBusy={false} onSaved={() => undefined} />,
    );
    fireEvent.click(screen.getByTestId("targeting-edit"));
    fireEvent.click(screen.getAllByTestId("add-group")[0]);
    const options = Array.from(document.querySelectorAll("datalist option")) as HTMLOptionElement[];
    const website = options.filter((option) => option.value.startsWith("web_"));
    expect(website.map((option) => option.value).sort()).toEqual(vocabulary().map((d) => d.key).sort());
    expect(website.map((option) => option.textContent).sort()).toEqual(vocabulary().map((d) => `Website: ${d.label}`).sort());
    // The app attributes are still offered, with their own names.
    expect(options.find((option) => option.value === "device_type")?.textContent).toBe("Device Type");
  });

  it("no other rule builder suggests them: a non-visual experiment, and the builder flags and segments use", () => {
    expect(COMMON_ATTRIBUTES.some((attr) => attr.value.startsWith("web_"))).toBe(false);
    const page = render(
      <TargetingSection
        experiment={visualDraft({ visual_config: null })}
        mayChange
        role="ADMIN"
        onPause={() => undefined}
        pauseBusy={false}
        onSaved={() => undefined}
      />,
    );
    fireEvent.click(screen.getByTestId("targeting-edit"));
    fireEvent.click(screen.getAllByTestId("add-group")[0]);
    const named = (Array.from(document.querySelectorAll("datalist option")) as HTMLOptionElement[]).filter((o) => o.value.startsWith("web_"));
    expect(named.map((o) => o.value)).toEqual([]);
    page.unmount();
    render(<Builder />);
    fireEvent.click(screen.getByTestId("add-group"));
    // Exactly the app attributes, and Segment: what every builder but the visual ones has offered since #1775.
    const offered = Array.from(document.querySelectorAll("datalist option")) as HTMLOptionElement[];
    expect(offered.map((o) => o.value)).toEqual([...COMMON_ATTRIBUTES.map((a) => a.value), "segment"]);
    expect(offered.filter((o) => o.value.startsWith("web_")).map((o) => o.value)).toEqual([]);
  });
});

/** The builder the flag and segment pages render, with its own state. */
function Builder() {
  const [rules, setRules] = React.useState<TargetingRules>({ logical_operator: "AND", groups: [] });
  return <TargetingRuleBuilder value={rules} onChange={setRules} />;
}
