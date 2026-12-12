import { describe, expect, it } from "vitest";

import { en } from "@/lib/i18n/en";
import { fr } from "@/lib/i18n/fr";

import { shownUserText } from "./user-message";

describe("user message", () => {
  it("names a help request by the short help label and the field label", () => {
    const stored = "Pose-moi une question plus simple à ce sujet: clear_points\nSales";
    expect(shownUserText(stored, fr)).toBe("Question plus simple : Points clairs\nSales");
    expect(shownUserText("Suggest a few answers I can choose from: clear_points", en)).toBe(
      "Suggest answers: What is clear",
    );
  });

  it("keeps the wording of a question without a field, and older help lines", () => {
    expect(
      shownUserText("Propose-moi quelques réponses à choisir: Qui paie ?", fr),
    ).toBe("Proposer des réponses : Qui paie ?");
    expect(shownUserText("Ask me a simpler question about it", en)).toBe("Simpler question");
    expect(shownUserText("A typed note: with a colon", en)).toBe("A typed note: with a colon");
  });
});
