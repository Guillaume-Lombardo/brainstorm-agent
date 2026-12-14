import { describe, expect, it } from "vitest";

import { STAGE_FIELDS } from "@/lib/backend/generated/stage-fields";

import { checkText, MESSAGES, serverText } from ".";
import { resolveLocale } from "./locale";

describe("resolveLocale", () => {
  it("prefers the saved choice, then the browser languages, then English", () => {
    expect(resolveLocale("fr", "en-GB")).toBe("fr");
    expect(resolveLocale("en", "fr-FR")).toBe("en");
    expect(resolveLocale(undefined, "de, fr-CA;q=0.8, en;q=0.5")).toBe("fr");
    expect(resolveLocale(undefined, "en;q=0.5, fr;q=0.9")).toBe("fr");
    expect(resolveLocale("xx", "de")).toBe("en");
    expect(resolveLocale(undefined, null)).toBe("en");
  });
});

describe("field labels", () => {
  it("are written for every field of the stage contracts, in each language", () => {
    const names = Object.values(STAGE_FIELDS).flatMap((fields) => fields.map(({ name }) => name));
    expect(names.filter((name) => !MESSAGES.fr.fields[name])).toEqual([]);
    expect(names.filter((name) => !MESSAGES.en.fields[name])).toEqual([]);
  });
});

describe("serverText", () => {
  it("translates known errors and leaves the rest as received", () => {
    expect(serverText("Unexpected error.", MESSAGES.fr)).toBe("Erreur inattendue.");
    expect(serverText("Something new: A", MESSAGES.fr)).toBe("Something new: A");
    expect(serverText("Unexpected error.", MESSAGES.en)).toBe("Unexpected error.");
  });
});

describe("checkText", () => {
  it("preserves uncoded checks from an older server", () => {
    const check = {
      id: "contradictions",
      passed: false,
      message: "Unresolved contradictions: A / B",
    };
    expect(checkText(check, MESSAGES.fr)).toBe(check.message);
  });

  it("uses the distinct wording for a rule that did not apply", () => {
    const check = {
      id: "relevant_events",
      passed: true,
      code: "relevant_events.not_applicable",
      message: "Reworded",
    };
    expect(checkText(check, MESSAGES.fr)).toContain("aucun événement métier");
  });

  it("uses codes independently of the server wording and keeps the original detail", () => {
    const check = {
      id: "contradictions",
      passed: false,
      code: "contradictions.failed",
      detail: "A: B; C",
      message: "Reworded",
    };
    expect(checkText(check, MESSAGES.fr)).toBe("Contradictions non résolues\u00a0: A: B; C");
    expect(checkText(check, MESSAGES.en)).toBe("Unresolved contradictions: A: B; C");
    expect(checkText({ ...check, code: "future.failed" }, MESSAGES.fr)).toBe("Reworded");
  });
});
