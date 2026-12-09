import type { Message } from "./api";

const legacyFallback =
  "No verified answer was produced. Use the reason code to clarify or route this request.";

export function answerText(message: Message) {
  if (message.content !== legacyFallback) return message.content;
  switch (message.result?.result.reason) {
    case "provider_quota":
      return "The AI provider’s usage limit has been reached. Please retry after the cooldown.";
    case "provider_configuration":
    case "provider_unavailable":
      return "The generation service is temporarily unavailable.";
    case "unverified_evidence":
    case "qa_rejected":
      return "A reliable answer could not be verified against the retrieved sources.";
    case "retrieval_unavailable":
      return "The knowledge search service is temporarily unavailable.";
    case "no_context":
    case "insufficient_evidence":
    case "model_abstained":
      return "The retrieved sources do not contain enough information to answer this request.";
    default:
      return "The support workflow could not complete this request.";
  }
}
