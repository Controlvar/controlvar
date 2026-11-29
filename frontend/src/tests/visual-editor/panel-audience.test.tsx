/**
 * The visual editor panel's Who can join step (#1545): the steps, the
 * website details as choices, the operators it offers, saved segments from
 * the session's read, a name the site sends, the campaign tags' check, the
 * customer ID list's sentences, the phones-only line, and Save: one PATCH
 * with the design's version and `targeting_rules`, only from Save's click.
 */
import fs from "fs";
import path from "path";
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import axe from "axe-core";
import { WEB_ATTRIBUTES } from "@/types/targeting";
import { campaignTagKept } from "@/visual-editor/design";
import { RulesSummary } from "@/components/experiments/RulesSummary";
import { VisualStartConfirm } from "@/components/experiments/VisualStartConfirm";
import { AudienceWords } from "@/visual-editor/AudienceStep";
import * as pageWords from "@/utils/experimentTargeting";
import * as panelWords from "@/utils/targetingWords";
import { visualDraft } from "../pages/helpers/visualExperiment";
import { count } from "./panel-env";
import {
  designEnv,
  designSession,
  ETAG_1,
  ETAG_2,
  ETAG_3,
  goTo,
  openPanel,
  patches,
  SEGMENTS,
  settle,
  writes,
} from "./panel-design-env";

jest.mock("@/hooks/useSegmentList", () => ({
  useSegmentList: () => ({ state: "idle", segments: [], retry: () => undefined }),
}));

const REPO = path.join(__dirname, "..", "..", "..", "..");
const DESIGN_CHANGED =
  "This experiment's design changed in Controlvar after the editor loaded it, so this step was not saved. Reload the editor to see the change.";

const PHONES = {
  logical_operator: "AND",
  groups: [{ logical_operator: "AND", conditions: [{ attribute: "web_device", operator: "equals", value: "phone" }] }],
};

const detail = (row = 0) => screen.getAllByLabelText(/condition \d+ detail$/)[row] as HTMLSelectElement;
const operator = (row = 0) => screen.getAllByLabelText(/condition \d+ operator$/)[row] as HTMLSelectElement;
const value = (row = 0) => screen.getAllByLabelText(/condition \d+ value$/)[row] as HTMLSelectElement | HTMLInputElement;
const optionTexts = (select: HTMLSelectElement) => Array.from(select.options).map((option) => option.textContent);
const saveButton = () => screen.getByRole("button", { name: "Save" });

/** Adds a group (one empty condition) in the step's builder. */
function addGroup(): void {
  fireEvent.click(screen.getAllByTestId("add-group")[0]);
}

/** "Device type is Phone", chosen in the builder. */
function choosePhones(): void {
  addGroup();
  fireEvent.change(detail(), { target: { value: "web_device" } });
  fireEvent.change(value(), { target: { value: "phone" } });
}

describe("the steps", () => {
  it("lists the steps, marks the one shown, and moves focus to a step's heading", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    const nav = screen.getByRole("navigation", { name: "Steps" });
    expect(within(nav).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "1. Page changes",
      "2. Who can join",
      "3. Split",
      "4. Metrics",
      "5. Start",
    ]);
    expect(within(nav).getByRole("button", { name: "1. Page changes" })).toHaveAttribute("aria-current", "step");
    goTo("Who can join");
    expect(within(nav).getByRole("button", { name: "2. Who can join" })).toHaveAttribute("aria-current", "step");
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Who can join" }));
  });
});

describe("Who can join: what it offers", () => {
  it("offers the website details by name, a saved segment and a name the site sends, never an app attribute", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    expect(screen.getByText("Everyone on these pages")).toBeInTheDocument();
    addGroup();
    expect(optionTexts(detail())).toEqual([
      "Choose a detail",
      ...WEB_ATTRIBUTES.map((attr) => attr.label),
      "Saved segment",
      "Sent by your site",
    ]);
    expect(screen.queryByText("Device Type")).toBeNull();
  });

  it("takes a closed set's value as a choice, and offers is, is not, is one of, starts with and contains", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    addGroup();
    fireEvent.change(detail(), { target: { value: "web_device" } });
    expect(value().tagName).toBe("SELECT");
    expect(optionTexts(value() as HTMLSelectElement)).toEqual(["Choose a value", "Phone", "Tablet", "Desktop"]);
    expect(optionTexts(operator())).toEqual(["is", "is not", "is one of", "starts with", "contains"]);
    fireEvent.change(operator(), { target: { value: "in" } });
    const values = screen.getByRole("group", { name: /condition 1 values$/ });
    expect(within(values).getAllByRole("checkbox").map((box) => box.parentElement?.textContent)).toEqual(["Phone", "Tablet", "Desktop"]);
    fireEvent.change(detail(), { target: { value: "web_utm_source" } });
    expect(value().tagName).toBe("INPUT");
  });

  it("a saved segment offers only is in segment and is not in segment, from the session's read", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    addGroup();
    count("segment reads before a segment condition", t.calls.filter((call) => call.path.endsWith("/segments")).length, 0);
    fireEvent.change(detail(), { target: { value: "segment" } });
    await settle();
    count("segment reads", t.calls.filter((call) => call.path.endsWith("/segments")).length, 1);
    expect(optionTexts(operator())).toEqual(["is in segment", "is not in segment"]);
    const picker = screen.getByLabelText(/condition 1 segment$/) as HTMLSelectElement;
    const byName = (name: string) => Array.from(picker.options).find((option) => option.textContent?.startsWith(name));
    expect(byName("Returning buyers")?.disabled).toBe(false);
    expect(byName("Old rules")?.disabled).toBe(true);
    expect(byName("Old rules")?.textContent).toContain("(rules not valid)");
  });

  it("a name the site sends is typed", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    addGroup();
    fireEvent.change(detail(), { target: { value: ":custom" } });
    fireEvent.change(screen.getByLabelText(/condition 1 name your site sends$/), { target: { value: "plan" } });
    fireEvent.change(value(), { target: { value: "pro" } });
    fireEvent.click(saveButton());
    await settle();
    expect((patches(t.calls)[0].body as { targeting_rules: unknown }).targeting_rules).toEqual({
      logical_operator: "AND",
      groups: [{ logical_operator: "AND", conditions: [{ attribute: "plan", operator: "equals", value: "pro" }] }],
    });
  });

  it("says country is not available", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    expect(screen.getByText("Country is not available: your Controlvar server does not receive it.")).toBeInTheDocument();
  });
});

describe("Who can join: campaign tags", () => {
  const vectors = JSON.parse(fs.readFileSync(path.join(REPO, "tests/sdk-contract/visual-visitor-vectors.json"), "utf-8")) as {
    utm_queries: { id: string; kept: boolean; value: string }[];
  };

  it("keeps exactly the tags the page script and the server keep (the shared vectors)", () => {
    expect(vectors.utm_queries.length).toBeGreaterThanOrEqual(10);
    const wrong = vectors.utm_queries.filter((vector) => campaignTagKept(vector.value) !== vector.kept).map((vector) => vector.id);
    expect(wrong).toEqual([]);
  });

  it("refuses a tag no visit is recorded with, and says tags match exactly", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    addGroup();
    fireEvent.change(detail(), { target: { value: "web_utm_campaign" } });
    expect(screen.getByText("Tags match exactly, capital letters included.")).toBeInTheDocument();
    fireEvent.change(value(), { target: { value: "spring sale" } });
    expect(screen.getByTestId("visual-editor-campaign-refused")).toHaveTextContent(
      "Campaign tags can use letters, digits and . _ ~ - (no spaces or @), up to 100 characters. Visits with any other tag are recorded with no campaign.",
    );
    expect(saveButton()).toBeDisabled();
    fireEvent.change(value(), { target: { value: "spring-sale" } });
    expect(screen.queryByTestId("visual-editor-campaign-refused")).toBeNull();
    expect(saveButton()).toBeEnabled();
  });
});

describe("Who can join: a customer ID list", () => {
  it("says it matches only visitors the site identifies, and to use ids that do not identify a person", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    addGroup();
    fireEvent.change(detail(), { target: { value: "segment" } });
    await settle();
    fireEvent.change(screen.getByLabelText(/condition 1 segment$/), { target: { value: SEGMENTS[2].id } });
    const said = screen.getByTestId("visual-editor-id-list");
    expect(said).toHaveTextContent(
      "'Beta customers' is a list of customer IDs. It matches only visitors your site identifies when they sign in.",
    );
    expect(said).toHaveTextContent("Use customer ids that do not identify a person, in this list too.");
    fireEvent.change(screen.getByLabelText(/condition 1 segment$/), { target: { value: SEGMENTS[0].id } });
    expect(screen.queryByTestId("visual-editor-id-list")).toBeNull();
  });
});

describe("Who can join: Save", () => {
  it("sends one PATCH with the design's version and the rules, the same rule the phone spec seeds", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
    const [sent] = patches(t.calls);
    expect(sent.path).toBe("/api/v1/visual-editor/sessions/current/experiment");
    expect(Object.keys(sent.body as object).sort()).toEqual(["design_etag", "targeting_rules"]);
    expect((sent.body as { design_etag: string }).design_etag).toBe(ETAG_1);
    // The rule the real-API phone spec seeds for "Device type is Phone".
    const spec = fs.readFileSync(path.join(REPO, "frontend/tests/e2e/runtime/real-api-details.runtime.spec.ts"), "utf-8");
    const literal = /const PHONES_ONLY = (\{[\s\S]*?\n\});/.exec(spec);
    expect(literal).not.toBeNull();
    const seeded = new Function(`return ${(literal as RegExpExecArray)[1]}`)();
    const saved = (sent.body as { targeting_rules: unknown }).targeting_rules;
    if (JSON.stringify(saved) !== JSON.stringify(seeded)) {
      throw new Error(`saved ${JSON.stringify(saved)} != seeded ${JSON.stringify(seeded)}`);
    }
  });

  it("takes the answer's version, so the next save sends it", async () => {
    // The API as the server answers: a save with an older version is refused (409).
    let current = ETAG_1;
    const statuses: number[] = [];
    const t = designEnv(designSession(), {
      patch: (call) => {
        const body = call.body as { design_etag: string; targeting_rules: unknown };
        if (body.design_etag !== current) {
          statuses.push(409);
          return { status: 409, body: { detail: DESIGN_CHANGED } };
        }
        current = current === ETAG_1 ? ETAG_2 : ETAG_3;
        statuses.push(200);
        return { status: 200, body: designSession({ design_etag: current, targeting_rules: body.targeting_rules }) };
      },
    });
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByTestId("visual-editor-audience-status")).toHaveTextContent("All changes saved");
    fireEvent.change(value(), { target: { value: "tablet" } });
    fireEvent.click(saveButton());
    await settle();
    count("saves", statuses.length, 2);
    count("second save:", statuses[1], 200);
  });

  it("another step's save keeps Who can join as edited", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    goTo("Split");
    await settle();
    fireEvent.change(screen.getByLabelText("Control: share of visitors (%)"), { target: { value: "40" } });
    fireEvent.change(screen.getByLabelText("Variant B: share of visitors (%)"), { target: { value: "60" } });
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
    goTo("Who can join");
    const kept = (screen.queryAllByLabelText(/condition \d+ value$/)[0] as HTMLSelectElement | undefined)?.value;
    if (kept !== "phone") throw new Error(`Who can join after the split's save: ${JSON.stringify(kept)} != "phone"`);
    expect(screen.getByTestId("visual-editor-audience-status").textContent).toBe("");
  });

  it("one Save click is one write, even with a check that trusts the form's submit too", async () => {
    // A browser trusts both the click Enter makes on Save and the submit that follows it.
    const t = designEnv(designSession(), {}, () => true);
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    fireEvent.submit(saveButton().closest("form") as HTMLFormElement);
    await settle();
    count("writes after the form's submit", writes(t.calls).length, 0);
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
  });

  it("saves only from Save's click: not from the form's submit, nor from a click the check refuses", async () => {
    const t = designEnv(designSession(), {}, (event) => event.type === "click" && (event as MouseEvent).detail !== 99);
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    fireEvent.submit(saveButton().closest("form") as HTMLFormElement);
    fireEvent.click(saveButton(), { detail: 99 });
    await settle();
    count("writes after a submit and a refused click", writes(t.calls).length, 0);
    fireEvent.click(saveButton());
    await settle();
    count("writes after Save", writes(t.calls).length, 1);
  });

  it("a 409 shows the API's words, focused, and Reload reads the session and starts again from it", async () => {
    let reads = 0;
    const t = designEnv(designSession(), {
      patch: () => ({ status: 409, body: { detail: DESIGN_CHANGED } }),
      read: () => {
        reads += 1;
        return { status: 200, body: designSession({ design_etag: ETAG_2, targeting_rules: PHONES }) };
      },
    });
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    fireEvent.change(value(), { target: { value: "desktop" } });
    fireEvent.click(saveButton());
    await settle();
    const alert = screen.getByRole("alert");
    if (!(alert.textContent ?? "").includes(DESIGN_CHANGED)) throw new Error("detail not shown");
    expect(document.activeElement).toBe(alert);
    expect(saveButton()).toBeDisabled();
    fireEvent.click(within(alert).getByRole("button", { name: "Reload the editor" }));
    await settle();
    count("session reads after Reload", reads, 1);
    count("writes", writes(t.calls).length, 1);
    expect(screen.queryByRole("alert")).toBeNull();
    // The form now shows what is stored: Device type is Phone.
    expect((value() as HTMLSelectElement).value).toBe("phone");
    expect(screen.getByTestId("visual-editor-audience-status")).toHaveTextContent("All changes saved");
  });

  it("a 422 shows the API's words as they are; a save with no answer is not sent again", async () => {
    const t = designEnv(designSession(), {
      patch: (_call, n) => (n === 0 ? { status: 422, body: { detail: [{ loc: ["body", "targeting_rules"], msg: "the rule's words" }] } } : { status: 503 }),
    });
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("the rule's words");
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByTestId("visual-editor-audience-status")).toHaveTextContent("Not saved: Controlvar could not be reached.");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    count("writes", writes(t.calls).length, 2);
  });

  it("a 400 turns the editor read-only, with the line that says where who can join changes", async () => {
    const t = designEnv(designSession(), { patch: () => ({ status: 400, body: { detail: "This experiment was started." } }) });
    await openPanel(t);
    goTo("Who can join");
    choosePhones();
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("This experiment was started.");
    expect(screen.getByText("Who can join can be changed while the experiment is paused, on its page in Controlvar.")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });
});

describe("Who can join: what is stored", () => {
  it("rules the step cannot show as they are read in words, with where to change them, and no Save", async () => {
    const stored = {
      logical_operator: "AND",
      groups: [{ logical_operator: "AND", conditions: [{ attribute: "web_referrer", operator: "regex", value: "goo" }] }],
    };
    const t = designEnv(designSession({ targeting_rules: stored }));
    await openPanel(t);
    goTo("Who can join");
    expect(screen.getByTestId("visual-editor-audience-words")).toHaveTextContent("Came from matches regex goo");
    expect(screen.getByText("These rules use conditions the editor does not offer. Change them on the experiment's page in Controlvar.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("shows the phones-only line for a phones-only test", async () => {
    const t = designEnv(designSession({ targeting_rules: PHONES }));
    await openPanel(t);
    count("phones notice", screen.queryAllByTestId("visual-editor-phones").length, 1);
    expect(screen.getByTestId("visual-editor-phones")).toHaveTextContent(
      "This test is for phones. Phone previews and the code for your phone are on the experiment's page.",
    );
    const link = within(screen.getByTestId("visual-editor-phones")).getByRole("link", { name: "Open the experiment's page in Controlvar" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("no phones-only line for a desktop test", async () => {
    const desktop = JSON.parse(JSON.stringify(PHONES).replace('"phone"', '"desktop"'));
    const t = designEnv(designSession({ targeting_rules: desktop }));
    await openPanel(t);
    count("phones notice", screen.queryAllByTestId("visual-editor-phones").length, 0);
  });

  it("no phones-only line for phones and tablets; one for 'is one of phone' alone", async () => {
    const oneOf = (value: string[]) => ({
      logical_operator: "AND",
      groups: [{ logical_operator: "AND", conditions: [{ attribute: "web_device", operator: "in", value }] }],
    });
    const both = designEnv(designSession({ targeting_rules: oneOf(["phone", "tablet"]) }));
    const first = await openPanel(both);
    count("phones notice (phone, tablet)", screen.queryAllByTestId("visual-editor-phones").length, 0);
    first.unmount();
    const phoneAlone = designEnv(designSession({ targeting_rules: oneOf(["phone"]) }));
    await openPanel(phoneAlone);
    count("phones notice (phone)", screen.queryAllByTestId("visual-editor-phones").length, 1);
  });
});

describe("the panel's copy of the words is the experiment page's", () => {
  const corpus: Record<string, unknown>[] = [
    ...WEB_ATTRIBUTES.flatMap((attr) => [
      { attribute: attr.value, operator: "equals", value: attr.values?.[0].value ?? "news" },
      { attribute: attr.value, operator: "not_equals", value: attr.values?.[1].value ?? "mail" },
      { attribute: attr.value, operator: "in", value: (attr.values ?? [{ value: "a" }, { value: "b" }]).map((v) => v.value) },
      { attribute: attr.value, operator: "starts_with", value: "sp" },
      { attribute: attr.value, operator: "contains", value: "x" },
      { attribute: attr.value, operator: "regex", value: "^a" },
      { attribute: attr.value, operator: "is_null", value: null },
      { attribute: attr.value, operator: "in", value: "a, b" },
    ]),
    { attribute: "segment", operator: "in_segment", value: SEGMENTS[0].id },
    { attribute: "segment", operator: "not_in_segment", value: SEGMENTS[2].id },
    { attribute: "plan", operator: "equals", value: "pro" },
    { attribute: "device_type", operator: "in", value: ["mobile", "tablet"] },
    { attribute: "account_age_days", operator: "greater_than", value: 30 },
    { attribute: "app_version", operator: "semver_gte", value: "2.0.0" },
    { attribute: "user.tags", operator: "is_not_null", value: null },
    { attribute: "x", operator: "made_up", value: true },
    {},
  ];
  const name = (id: string) => `name of ${id}`;

  it("describeCondition gives the same words for every condition, with and without segment names", () => {
    const differ = corpus.filter(
      (c) =>
        pageWords.describeCondition(c) !== panelWords.describeCondition(c) ||
        pageWords.describeCondition(c, name) !== panelWords.describeCondition(c, name),
    );
    expect(corpus.length).toBeGreaterThan(70);
    expect(differ).toEqual([]);
  });

  it("combineWord gives the same word for every operator", () => {
    for (const op of ["AND", "OR", undefined, null, "NOT", ""]) {
      expect(panelWords.combineWord(op)).toBe(pageWords.combineWord(op));
    }
  });
});

describe("the same words in the panel and on the experiment page", () => {
  it("reads Device type is Phone in the panel, the experiment page's Who can join and the Start confirm", () => {
    const shown: string[] = [];
    const panel = render(<AudienceWords stored={PHONES} segmentName={(id) => id} />);
    shown.push(panel.container.textContent ?? "");
    panel.unmount();
    const page = render(<RulesSummary value={PHONES} />);
    shown.push(page.container.textContent ?? "");
    page.unmount();
    const confirm = render(<VisualStartConfirm experiment={visualDraft({ targeting_rules: PHONES })} questionId="q" />);
    shown.push(screen.getByTestId("visual-start-who").textContent ?? "");
    confirm.unmount();
    for (const text of shown) {
      if (text.includes("web_device equals phone")) throw new Error("'web_device equals phone' shown");
      expect(text).toContain("Device type is Phone");
    }
  });

  it("reads Device type is Phone, never the key, in both places; the app's device_type reads apart", () => {
    const rules = {
      logical_operator: "AND",
      groups: [
        {
          logical_operator: "OR",
          conditions: [
            { attribute: "web_device", operator: "in", value: ["phone", "tablet"] },
            { attribute: "device_type", operator: "equals", value: "mobile" },
          ],
        },
      ],
    };
    const panel = render(<AudienceWords stored={rules} segmentName={(id) => id} />);
    const panelText = panel.container.textContent;
    panel.unmount();
    const page = render(<RulesSummary value={rules} />);
    const pageText = page.container.textContent;
    expect(panelText).toBe(pageText);
    expect(pageText).toContain("Device type is one of Phone, Tablet");
    expect(pageText).toContain("device_type equals mobile");
    expect(pageText).not.toContain("web_device");
  });
});

describe("accessibility", () => {
  it("has no axe issues: the step, with a refused tag, and read-only", async () => {
    const t = designEnv(designSession(), { patch: () => ({ status: 400, body: { detail: "This experiment was started." } }) });
    await openPanel(t);
    goTo("Who can join");
    addGroup();
    fireEvent.change(detail(), { target: { value: "web_utm_source" } });
    fireEvent.change(value(), { target: { value: "a b" } });
    let results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
    fireEvent.change(value(), { target: { value: "news" } });
    fireEvent.click(saveButton());
    await settle();
    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
    results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
  });
});
