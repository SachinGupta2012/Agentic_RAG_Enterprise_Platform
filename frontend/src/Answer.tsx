import { useState } from "react";
import Markdown from "react-markdown";
import type { Root, RootContent, Text } from "mdast";
import highlight from "rehype-highlight";
import { Copy, Check } from "lucide-react";
import { Button } from "./components/ui/button";
import type { Evidence } from "./api";
export function CopyButton({ text, label }: { text: string; label: string }) {
  const [state, set] = useState("");
  return (
    <Button
      variant="ghost"
      aria-label={label}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          set("Copied");
        } catch {
          set("Copy unavailable");
        }
      }}
    >
      {state === "Copied" ? <Check /> : <Copy />}
      {state || label}
    </Button>
  );
}
export function formatCitations(sources: Evidence[]) {
  return () => (root: Root) => {
    function walk(parent: { children: RootContent[] }) {
      parent.children = parent.children.flatMap((n): RootContent[] => {
        if (n.type === "link" || n.type === "code" || n.type === "inlineCode")
          return [n];
        if (n.type !== "text") {
          if ("children" in n) walk(n as { children: RootContent[] });
          return [n];
        }
        return n.value
          .split(/(\[[^\]\n]{1,300}\])/g)
          .map((value): RootContent => {
            const id = value.slice(1, -1);
            const index = sources.findIndex(
              (s) =>
                s.source_record_id === id ||
                s.source_id === id ||
                (s.citation !== undefined && String(s.citation) === id),
            );
            return value.startsWith("[") && index >= 0
              ? {
                  type: "link",
                  url: "#evidence-" + index,
                  children: [{ type: "text", value }],
                }
              : ({ type: "text", value } as Text);
          });
      });
    }
    walk(root);
  };
}
export function Answer({
  text,
  sources,
  open,
}: {
  text: string;
  sources: Evidence[];
  open: (e: Evidence[]) => void;
}) {
  return (
    <div className="markdown">
      <Markdown
        skipHtml
        remarkPlugins={[formatCitations(sources)]}
        rehypePlugins={[highlight]}
        components={{
          img: () => null,
          a: ({ href, children }) => {
            if (href?.startsWith("#evidence-")) {
              const s = sources[Number(href.slice(10))];
              return s ? (
                <button
                  className="cite"
                  onClick={() =>
                    open(
                      sources.filter(
                        (x) =>
                          (x.source_id && x.source_id === s.source_id) ||
                          x === s,
                      ),
                    )
                  }
                >
                  {children}
                </button>
              ) : (
                <>{children}</>
              );
            }
            return (
              <a href={href} rel="noreferrer" target="_blank">
                {children}
              </a>
            );
          },
          pre: ({ node, children }) => (
            <div className="code">
              <CopyButton
                label="Copy code"
                text={
                  node
                    ? node.children
                        .map(function plain(c): string {
                          return "value" in c
                            ? String(c.value)
                            : "children" in c
                              ? c.children.map(plain).join("")
                              : "";
                        })
                        .join("")
                        .trimEnd()
                    : ""
                }
              />
              <pre>{children}</pre>
            </div>
          ),
        }}
      >
        {text}
      </Markdown>
    </div>
  );
}
