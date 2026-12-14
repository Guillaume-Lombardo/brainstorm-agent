import { describe, expect, it } from "vitest";

import { shownUserText } from "./user-message";

describe("user message", () => {
  it("names a help request by the short help label and the field label", () => {
    const stored = "Pose-moi une question plus simple à ce sujet: clear_points\nSales";
    expect(shownUserText(stored, "fr")).toBe("Question plus simple : Points clairs\nSales");
    expect(shownUserText("Suggest a few answers I can choose from: clear_points", "en")).toBe(
      "Suggest answers: What is clear",
    );
  });

  it("names the field of a stored unknown without exposing internal names", () => {
    expect(shownUserText("Je ne sais pas encore: pitch_summary", "fr")).toBe(
      "Je ne sais pas encore : Résumé du pitch",
    );
    expect(shownUserText("I don't know yet: Who pays?", "en")).toBe("I don't know yet: Who pays?");
  });

  it("keeps the wording of a question without a field, and older help lines", () => {
    expect(shownUserText("Propose-moi quelques réponses à choisir: Qui paie ?", "fr")).toBe(
      "Proposer des réponses : Qui paie ?",
    );
    expect(shownUserText("Ask me a simpler question about it", "en")).toBe("Simpler question");
    expect(shownUserText("A typed note: with a colon", "en")).toBe("A typed note: with a colon");
  });
});
