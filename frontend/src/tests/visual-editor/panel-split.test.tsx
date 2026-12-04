/**
 * The visual editor panel's Split step (#1545): each variant's share, which
 * must add up to 100; the global holdout, read-only; the exclusion group from
 * the session's read, or None; what can be said of who takes part; and Save:
 * one PATCH with the design's version and only the parts that changed, after
 * which the variants' new ids are the ones every later save uses. No step
 * offers the split's balance or names it.
 */
import { fireEvent, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { count } from "./panel-env";
import { designEnv, designExperiment, designSession, ETAG_1, ETAG_2, goTo, openPanel, patches, settle, writes } from "./panel-design-env";

const GROUPS = [
  { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", name: "Homepage tests" },
  { id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", name: "Checkout tests" },
];

function variants(shares: [number, number], ids = ["v-control", "v-b"]) {
  return [
    { id: ids[0], name: "Control", is_control: true, traffic_allocation: shares[0], visual_changes: null },
    { id: ids[1], name: "Variant B", is_control: false, traffic_allocation: shares[1], visual_changes: { version: 1, changes: [{ op: "hide", selector: ".promo" }] } },
  ];
}

const shareField = (name: string) => screen.getByLabelText(`${name}: share of visitors (%)`) as HTMLInputElement;
const saveButton = () => screen.getByRole("button", { name: "Save" });
const groupSelect = () => screen.getByLabelText("Exclusion group") as HTMLSelectElement;

describe("Split: what it shows", () => {
  it("shows each share as stored, the holdout read-only, the groups and None, and who takes part", async () => {
    const t = designEnv(designSession({ variants: variants([50, 50]), holdout: { percentage: 5 } }), { groups: () => ({ status: 200, body: GROUPS }) });
    await openPanel(t);
    goTo("Split");
    await settle();
    expect(shareField("Control").value).toBe("50");
    expect(shareField("Variant B").value).toBe("50");
    expect(screen.getByTestId("visual-editor-holdout")).toHaveTextContent(
      "5% of new visitors are kept out of every experiment, so you can measure them all together. An administrator sets it.",
    );
    expect(screen.queryByLabelText(/holdout/i)).toBeNull();
    expect(Array.from(groupSelect().options).map((o) => o.textContent)).toEqual(["None", "Homepage tests", "Checkout tests"]);
    expect(screen.getByTestId("visual-editor-split-summary")).toHaveTextContent(
      "Of visitors who match, about 95% take part (5% holdout). Half of them see Variant B.",
    );
    fireEvent.change(groupSelect(), { target: { value: GROUPS[0].id } });
    expect(screen.getByTestId("visual-editor-split-summary")).toHaveTextContent("The tests in 'Homepage tests' share them.");
    count("group reads", t.calls.filter((call) => call.path.endsWith("/exclusion-groups")).length, 1);
  });

  it("shows no holdout line when none is active, and the stored share exactly", async () => {
    const t = designEnv(designSession({ variants: variants([20, 80]), holdout: null }));
    await openPanel(t);
    goTo("Split");
    await settle();
    expect(screen.queryByTestId("visual-editor-holdout")).toBeNull();
    for (const [name, saved] of [["Control", 20], ["Variant B", 80]] as const) {
      const shown = shareField(name).value;
      if (shown !== String(saved)) throw new Error(`saved {${saved}}, shown ${shown}%`);
    }
    expect(screen.getByTestId("visual-editor-split-summary")).toHaveTextContent("Every visitor who matches takes part. 80% of them see Variant B.");
  });

  it("with a holdout, shows each share as saved, never rescaled", async () => {
    const t = designEnv(designSession({ variants: variants([50, 50]), holdout: { percentage: 5 } }));
    await openPanel(t);
    goTo("Split");
    await settle();
    for (const name of ["Control", "Variant B"]) {
      const shown = shareField(name).value;
      if (shown !== "50") throw new Error(`saved {50,50}, shown ${shown}%`);
    }
  });

  it("says when the shares do not add up to 100, and does not save", async () => {
    const t = designEnv(designSession({ variants: variants([50, 50]) }));
    await openPanel(t);
    goTo("Split");
    await settle();
    fireEvent.change(shareField("Variant B"), { target: { value: "40" } });
    expect(screen.getByTestId("visual-editor-split-total")).toHaveTextContent("The split adds up to 90%. Make it 100%.");
    expect(screen.queryByTestId("visual-editor-split-summary")).toBeNull();
    fireEvent.click(saveButton());
    fireEvent.submit(saveButton().closest("form") as HTMLFormElement);
    await settle();
    count("writes", writes(t.calls).length, 0);
    if (!saveButton().hasAttribute("disabled")) throw new Error("Save enabled at 90");
  });

  it("a group read with no answer says so in the panel's words, and opening Split again reads the groups again", async () => {
    let reads = 0;
    const t = designEnv(designSession(), {
      groups: () => {
        reads += 1;
        return reads === 1 ? { status: 503 } : { status: 200, body: GROUPS };
      },
    });
    await openPanel(t);
    goTo("Split");
    await settle();
    const said = screen.getByTestId("visual-editor-groups-error").textContent ?? "";
    if (/reload the page/i.test(said)) throw new Error(`asks to reload the page: ${JSON.stringify(said)}`);
    expect(said).toBe("Could not load the exclusion groups. Go to another step and back to Split to try again.");
    goTo("Page changes");
    goTo("Split");
    await settle();
    count("group reads", reads, 2);
    expect(Array.from(groupSelect().options).map((o) => o.textContent)).toEqual(["None", "Homepage tests", "Checkout tests"]);
  });

  it("the group's read refused shows the API's words", async () => {
    const t = designEnv(designSession(), { groups: () => ({ status: 403, body: { detail: "The group read's words." } }) });
    await openPanel(t);
    goTo("Split");
    await settle();
    expect(screen.getByTestId("visual-editor-groups-error")).toHaveTextContent("The group read's words.");
    expect(groupSelect()).toBeDisabled();
  });
});

describe("Split: Save", () => {
  it("sends one PATCH with the version and the shares by the variants' ids; the group only when it changes", async () => {
    const t = designEnv(designSession({ variants: variants([50, 50]) }), { groups: () => ({ status: 200, body: GROUPS }) });
    await openPanel(t);
    goTo("Split");
    await settle();
    fireEvent.change(shareField("Control"), { target: { value: "30" } });
    fireEvent.change(shareField("Variant B"), { target: { value: "70" } });
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
    expect(patches(t.calls)[0].body).toEqual({
      design_etag: ETAG_1,
      variants: [
        { id: "v-control", traffic_allocation: 30 },
        { id: "v-b", traffic_allocation: 70 },
      ],
    });
  });

  it("a group alone sends the group; None sends null to leave it", async () => {
    let current = designExperiment({ variants: variants([50, 50]), mutual_exclusion_group: GROUPS[1] });
    const t = designEnv(designSession(current), {
      groups: () => ({ status: 200, body: GROUPS }),
      patch: (call) => {
        const body = call.body as { mutual_exclusion_group_id?: string | null };
        const group = GROUPS.find((g) => g.id === body.mutual_exclusion_group_id) ?? null;
        current = { ...current, design_etag: ETAG_2, mutual_exclusion_group: group };
        return { status: 200, body: { ...designSession(), experiment: current } };
      },
    });
    await openPanel(t);
    goTo("Split");
    await settle();
    expect(groupSelect().value).toBe(GROUPS[1].id);
    fireEvent.change(groupSelect(), { target: { value: "" } });
    fireEvent.click(saveButton());
    await settle();
    expect(patches(t.calls)[0].body).toEqual({ design_etag: ETAG_1, mutual_exclusion_group_id: null });
    expect(groupSelect().value).toBe("");
    expect(screen.getByTestId("visual-editor-split-status")).toHaveTextContent("All changes saved");
  });

  it("takes the variants' new ids from the answer, so the next page changes save uses them", async () => {
    const after = variants([30, 70], ["v-control-2", "v-b-2"]);
    let ids = ["v-control", "v-b"];
    const t = designEnv(designSession({ variants: variants([50, 50]) }), {
      patch: () => {
        ids = ["v-control-2", "v-b-2"];
        return { status: 200, body: designSession({ design_etag: ETAG_2, variants: after }) };
      },
    });
    // The changes PUT answers 404 for a variant id the experiment no longer has.
    const put = t.env.fetch;
    const statuses: number[] = [];
    t.env.fetch = async (input, init) => {
      if (init.method === "PUT") {
        const id = decodeURIComponent(input.split("/variants/")[1].split("/")[0]);
        statuses.push(ids.includes(id) ? 200 : 404);
        if (!ids.includes(id)) return { status: 404, json: async () => ({ detail: "No such variant." }) } as unknown as Response;
      }
      return put(input, init);
    };
    await openPanel(t);
    goTo("Split");
    await settle();
    fireEvent.change(shareField("Control"), { target: { value: "30" } });
    fireEvent.change(shareField("Variant B"), { target: { value: "70" } });
    fireEvent.click(saveButton());
    await settle();
    goTo("Page changes");
    fireEvent.click(screen.getByRole("button", { name: /Remove: / }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await settle();
    count("changes saves", statuses.length, 1);
    count("changes save after split:", statuses[0], 200);
  });

  it("one Save click is one write, even with a check that trusts the form's submit too", async () => {
    const t = designEnv(designSession({ variants: variants([50, 50]) }), {}, () => true);
    await openPanel(t);
    goTo("Split");
    await settle();
    fireEvent.change(shareField("Control"), { target: { value: "40" } });
    fireEvent.change(shareField("Variant B"), { target: { value: "60" } });
    fireEvent.submit(saveButton().closest("form") as HTMLFormElement);
    await settle();
    count("writes after the form's submit", writes(t.calls).length, 0);
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
  });
});

describe("the split's balance", () => {
  const BANNED = /balance_within|balance the split|\bbalanced\b|stratif/i;

  it("no step shows a balance control or any word of it, even when the server would allow it", async () => {
    const t = designEnv(designSession({ variants: variants([50, 50]), capabilities: { balance_within: true, country: true } }));
    await openPanel(t);
    for (const step of ["Page changes", "Who can join", "Split", "Metrics", "Start"]) {
      goTo(step);
      await settle();
      const main = screen.getByTestId("visual-editor-panel");
      const switches = within(main)
        .queryAllByRole("checkbox")
        .concat(within(main).queryAllByRole("switch"))
        .filter((box) => /balance/i.test(box.getAttribute("aria-label") ?? box.closest("label")?.textContent ?? ""));
      if (switches.length > 0) throw new Error(`${step}: switch present`);
      const words = [main.textContent ?? "", ...Array.from(main.querySelectorAll("*")).flatMap((el) => Array.from(el.attributes).map((a) => a.value))];
      const found = words.map((text) => BANNED.exec(text)?.[0]).filter((hit): hit is string => hit !== undefined);
      if (found.length > 0) throw new Error(`${step}: "${found[0]}" shown`);
    }
    // The words it looks for are found when they are there.
    expect(BANNED.test("Balance the split within Device type")).toBe(true);
  });
});

describe("accessibility", () => {
  it("has no axe issues: the step, with a total that is off, and read-only", async () => {
    const t = designEnv(designSession({ variants: variants([50, 50]), holdout: { percentage: 5 } }), {
      groups: () => ({ status: 200, body: GROUPS }),
      patch: () => ({ status: 400, body: { detail: "This experiment was started." } }),
    });
    await openPanel(t);
    goTo("Split");
    await settle();
    fireEvent.change(shareField("Variant B"), { target: { value: "40" } });
    let results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
    fireEvent.change(shareField("Variant B"), { target: { value: "50" } });
    fireEvent.change(groupSelect(), { target: { value: GROUPS[0].id } });
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("This experiment was started.");
    results = await axe.run(document.body);
    expect(results.violations.map((v) => v.id)).toEqual([]);
  });
});
