import { expect, it } from "vitest";
import { answerText } from "./outcome";
import type { Message } from "./api";

it("separates a provider failure from missing evidence in historical chat", () => {
  const message = {
    content: "No verified answer was produced. Use the reason code to clarify or route this request.",
    result: { result: { reason: "provider_quota" } },
  } as Message;
  expect(answerText(message)).toContain("usage limit");
  message.result!.result.reason = "unverified_evidence";
  expect(answerText(message)).toContain("verified");
  message.content = "A supported observation. I cannot provide private credentials.";
  expect(answerText(message)).toBe(message.content);
});
