import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import {
  ArrowUpRight,
  ArrowUpDown,
  FileText,
  Ticket,
  Search,
  SlidersHorizontal,
  Upload,
  Database,
} from "lucide-react";
import { request, type Evidence } from "./api";
import { Button } from "./components/ui/button";
import { errorText } from "./shared";

type Hit = Evidence & {
  subject?: string;
  ticket_id?: string;
  chunk_id?: string;
  dataset_type?: string;
  priority?: string;
  department?: string;
  category?: string;
  language?: string;
  resolution_snippet?: string;
};
type Visit = { hit: Hit; views: number };
type Results = { hits: Hit[]; latency_ms?: number };
type SortKey = "subject" | "priority" | "department" | "category";
const priorities = ["low", "medium", "high", "critical"];
const topics = {
  documents: ["Kubernetes architecture", "Job monitoring", "Autoscaling"],
  tickets: [
    "Browser login issues",
    "Network connectivity",
    "Subscription cancellation",
  ],
};

export function SearchPage({ open }: { open: (s: Evidence[]) => void }) {
  const { kind } = useParams();
  return <SearchForm key={kind} docs={kind === "documents"} open={open} />;
}

function SearchForm({
  docs,
  open,
}: {
  docs: boolean;
  open: (s: Evidence[]) => void;
}) {
  const root = docs ? "/documents" : "/retrieval";
  const title = docs ? "Document search" : "Ticket search";
  const Icon = docs ? FileText : Ticket;
  const input = useRef<HTMLInputElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const sequence = useRef(0);
  const cache = useQueryClient();
  const visitKey = ["search-visits", root];
  const [visits, setVisits] = useState<Visit[]>(
    () => cache.getQueryData(visitKey) || [],
  );
  const [popular, setPopular] = useState(false);
  const [q, setQ] = useState("");
  const [dataset, setDataset] = useState("");
  const [source, setSource] = useState("");
  const [priority, setPriority] = useState("");
  const [department, setDepartment] = useState("");
  const [category, setCategory] = useState("");
  const [language, setLanguage] = useState("");
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Results | null>(null);
  const [err, setErr] = useState("");
  const [drag, setDrag] = useState(false);
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean } | null>(
    null,
  );
  const health = useQuery({
    queryKey: ["search-index", root],
    staleTime: 60_000,
    queryFn: () =>
      request<{
        status: string;
        chunk_count?: number;
        document_count?: number | null;
      }>(root + "/health"),
  });
  const count =
    health.data?.status === "ok"
      ? docs
        ? health.data.chunk_count
        : health.data.document_count
      : null;
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (
        (e.metaKey || e.ctrlKey) &&
        e.key.toLowerCase() === "k" &&
        !document.querySelector("dialog[open]")
      ) {
        e.preventDefault();
        input.current?.focus();
        input.current?.select();
      }
    }
    window.addEventListener("keydown", shortcut);
    return () => {
      window.removeEventListener("keydown", shortcut);
      sequence.current++;
    };
  }, []);

  async function search(
    query: string,
    override?: { dataset?: string; priority?: string; file?: string },
  ) {
    if (query.trim().length < 3) {
      input.current?.focus();
      return;
    }
    const seq = ++sequence.current;
    const group = override?.dataset ?? dataset;
    const names = override?.file
      ? (group ? [group] : ["true_data", "noisy_data"]).map(
          (d) => d + "/" + override.file,
        )
      : [source.trim()];
    setQ(query);
    setBusy(true);
    setErr("");
    setResult(null);
    setSort(null);
    try {
      const responses = await Promise.all(
        names.map((name) => {
          const values = docs
            ? { dataset_type: group, source: name }
            : {
                priority: override?.priority ?? priority,
                department,
                category,
                language,
              };
          const filters = Object.fromEntries(
            Object.entries(values).filter(([, v]) => v?.trim()),
          );
          return request<Results>(root + "/search", "POST", {
            query: query.trim(),
            filters,
          });
        }),
      );
      if (seq === sequence.current)
        setResult({
          hits: responses.flatMap((r) => r.hits),
          latency_ms:
            responses.length === 1 ? responses[0].latency_ms : undefined,
        });
    } catch (e) {
      if (seq === sequence.current) setErr(errorText(e));
    } finally {
      if (seq === sequence.current) setBusy(false);
    }
  }
  function view(h: Hit) {
    const identity = (item: Hit) =>
      item.ticket_id || item.source || item.chunk_id || item.title;
    const old = visits.find((v) => identity(v.hit) === identity(h));
    const next = [
      { hit: h, views: (old?.views ?? 0) + 1 },
      ...visits.filter((v) => v !== old),
    ].slice(0, 24);
    setVisits(next);
    cache.setQueryData(visitKey, next);
    open([
      {
        ...h,
        title: h.title || h.subject,
        source_record_id: h.ticket_id || h.chunk_id,
      },
      ...(h.resolution_snippet
        ? [
            {
              title: "Support reply",
              source_record_id: h.ticket_id,
              quote: h.resolution_snippet,
            },
          ]
        : []),
    ]);
  }
  function fileLookup(file?: File) {
    if (!file) return;
    if (!/\.(pdf|docx|pptx|txt|html?)$/i.test(file.name)) {
      setErr("Choose a PDF, Word, PowerPoint, text, or HTML file.");
      return;
    }
    setSource("");
    void search(file.name, { file: file.name });
  }
  const hits = [...(result?.hits || [])];
  if (sort)
    hits.sort((a, b) => {
      const key = sort.key;
      const value =
        key === "priority"
          ? priorities.indexOf((a.priority || "").toLowerCase()) -
            priorities.indexOf((b.priority || "").toLowerCase())
          : (a[key] || "").localeCompare(b[key] || "");
      return sort.desc ? -value : value;
    });
  const previews = (
    popular ? [...visits].sort((a, b) => b.views - a.views) : visits
  ).slice(0, 3);
  const changeFilter = (value: string) => {
    if (docs) setDataset(value);
    else setPriority(value);
    if (q.trim().length >= 3)
      void search(q, docs ? { dataset: value } : { priority: value });
  };
  return (
    <section className="search-page">
      <div className="breadcrumb">
        Knowledge workspace <span>/</span> {title}
      </div>
      <div className="search-heading">
        <div>
          <h1>
            <Icon />
            {title}
          </h1>
          <p>
            {docs
              ? "Find evidence in indexed documents, guides, and runbooks."
              : "Explore historical support cases and their documented replies."}
          </p>
        </div>
        <div className="index-stat">
          <Database />
          <div>
            <small>
              {docs ? "Indexed passages" : "Indexed ticket records"}
            </small>
            <strong>
              {count != null
                ? count.toLocaleString()
                : health.isPending
                  ? "Loading…"
                  : "Unavailable"}
            </strong>
          </div>
        </div>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void search(q);
        }}
      >
        <div className="portal-search">
          <Search />
          <input
            ref={input}
            aria-label="Search query"
            required
            minLength={3}
            maxLength={2000}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={
              docs
                ? "Search indexed documents, APIs, or runbooks…"
                : "Search historical tickets by keyword or issue…"
            }
          />
          <kbd>
            {/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K"}
          </kbd>
          <button
            className="filter-toggle"
            type="button"
            aria-label="Search filters"
            aria-expanded={filtersOpen}
            onClick={() => setFiltersOpen(!filtersOpen)}
          >
            <SlidersHorizontal />
          </button>
          <Button disabled={busy}>Search</Button>
        </div>
        <div
          className="filter-chips"
          aria-label={docs ? "Dataset" : "Priority"}
        >
          {(docs
            ? [
                ["", "All sources"],
                ["true_data", "Reference documents"],
                ["noisy_data", "Noisy documents"],
              ]
            : [
                ["", "All priorities"],
                ...priorities.map((p) => [p, p[0].toUpperCase() + p.slice(1)]),
              ]
          ).map(([v, label]) => (
            <button
              type="button"
              aria-pressed={(docs ? dataset : priority) === v}
              key={v}
              onClick={() => changeFilter(v)}
            >
              {label}
            </button>
          ))}
        </div>
        {filtersOpen && (
          <div className="advanced-filters">
            {(docs
              ? ([["Source path", source, setSource]] as const)
              : ([
                  ["Department", department, setDepartment],
                  ["Category", category, setCategory],
                  ["Language", language, setLanguage],
                ] as const)
            ).map(([label, value, set]) => (
              <label key={label}>
                {label}
                <input
                  value={value}
                  onChange={(e) => set(e.target.value)}
                  placeholder={
                    label === "Source path" ? "e.g. true_data/guide.pdf" : "Any"
                  }
                />
              </label>
            ))}
            <Button variant="outline" disabled={busy}>
              Apply filters
            </Button>
          </div>
        )}
      </form>
      {err && (
        <p role="alert" className="search-note">
          {err}
        </p>
      )}
      <p role="status" className="search-response">
        {busy
          ? "Searching…"
          : result
            ? hits.length +
              " results" +
              (result.latency_ms != null
                ? " · " + Math.round(result.latency_ms) + " ms"
                : "")
            : ""}
      </p>
      {result && !hits.length && (
        <div className="empty-results">
          <Search />
          <strong>No matching {docs ? "documents" : "tickets"}</strong>
          <p>Try another phrase or broaden your filters.</p>
        </div>
      )}
      {docs && hits.length > 0 && (
        <div className="doc-results">
          {hits.map((h, i) => (
            <button
              className="doc-preview"
              key={h.chunk_id || i}
              onClick={() => view(h)}
            >
              <FileText />
              <small>{h.source}</small>
              <h3>{h.title}</h3>
              <p>{h.snippet}</p>
              <span className="result-tag">{h.section || "Document"}</span>
            </button>
          ))}
        </div>
      )}
      {!docs && hits.length > 0 && (
        <>
          <div className="ticket-insights">
            <div>
              <strong>{hits.length}</strong> matches returned
            </div>
            <div>
              <strong>
                {hits.filter((h) => h.resolution_snippet?.trim()).length}
              </strong>{" "}
              with a reply excerpt
            </div>
            {result?.latency_ms != null && (
              <div>
                <strong>{Math.round(result.latency_ms)} ms</strong> search time
              </div>
            )}
          </div>
          <div className="table-scroll">
            <table>
              <caption className="sr-only">Historical ticket results</caption>
              <thead>
                <tr>
                  {(
                    ["subject", "priority", "department", "category"] as const
                  ).map((k) => (
                    <th
                      key={k}
                      aria-sort={
                        sort?.key === k
                          ? sort.desc
                            ? "descending"
                            : "ascending"
                          : "none"
                      }
                    >
                      <button
                        onClick={() =>
                          setSort({
                            key: k,
                            desc:
                              sort?.key === k ? !sort.desc : k === "priority",
                          })
                        }
                      >
                        {k === "subject" ? "Ticket" : k}
                        <ArrowUpDown />
                      </button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {hits.map((h, i) => (
                  <tr key={h.ticket_id || i}>
                    <td>
                      <button onClick={() => view(h)}>
                        {h.subject || h.ticket_id}
                        <small>{h.ticket_id}</small>
                      </button>
                    </td>
                    <td>
                      {h.priority ? (
                        <span className="result-tag">{h.priority}</span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>{h.department || "—"}</td>
                    <td>{h.category || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {!result && !busy && (
        <>
          <h2 className="section-label">Suggested searches</h2>
          <div className="topic-grid">
            {topics[docs ? "documents" : "tickets"].map((topic) => (
              <button key={topic} onClick={() => void search(topic)}>
                <Icon />
                <strong>{topic}</strong>
                <ArrowUpRight />
              </button>
            ))}
          </div>
        </>
      )}
      {!!visits.length && (
        <>
          <div className="section-heading">
            <h2 className="section-label">
              {popular ? "Most viewed this session" : "Recently viewed"}
            </h2>
            <button onClick={() => setPopular(!popular)}>
              {popular ? "Show recent" : "Show most viewed"}
            </button>
          </div>
          <div className="topic-grid">
            {previews.map(({ hit, views }, i) => (
              <button key={i} onClick={() => view(hit)}>
                <Icon />
                <div>
                  <strong>{hit.title || hit.subject}</strong>
                  <small>
                    {hit.section || hit.department || hit.source} · {views}{" "}
                    {views === 1 ? "view" : "views"}
                  </small>
                </div>
              </button>
            ))}
          </div>
        </>
      )}
      {docs && (
        <div
          className={"file-lookup" + (drag ? " dragging" : "")}
          onDragOver={(e) => {
            e.preventDefault();
            setDrag(true);
          }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDrag(false);
            fileLookup(e.dataTransfer.files[0]);
          }}
        >
          <Upload />
          <div>
            <strong>Find an indexed file</strong>
            <p>
              Drop a file to look up its name in the selected dataset. Its
              contents stay on your device.
            </p>
          </div>
          <input
            ref={picker}
            type="file"
            hidden
            accept=".pdf,.docx,.pptx,.txt,.html,.htm"
            aria-label="Choose indexed file"
            onChange={(e) => {
              fileLookup(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
          <Button variant="outline" onClick={() => picker.current?.click()}>
            Browse files
          </Button>
        </div>
      )}
    </section>
  );
}
