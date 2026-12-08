import { it, expect } from "vitest";
import { formatCitations } from "./Answer";
import type { Root } from "mdast";
it("links exact record locators and leaves unmapped citations and code alone", () => {
  const tree: Root = {
    type: "root",
    children: [
      {
        type: "paragraph",
        children: [
          { type: "text", value: "See [DOC:abc] and [absent]." },
          { type: "inlineCode", value: "[DOC:abc]" },
        ],
      },
    ],
  };
  formatCitations([{ source_record_id: "DOC:abc", quote: "saved quote" }])()(
    tree,
  );
  const text = JSON.stringify(tree);
  expect(text.match(/#evidence-0/g)).toHaveLength(1);
  expect(text).toContain("[absent]");
  expect(text).toContain('"inlineCode","value":"[DOC:abc]"');
});
