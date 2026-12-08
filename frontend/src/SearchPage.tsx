import { useState } from "react";
import { useParams } from "react-router-dom";
import { BookOpen, Ticket, Search as SearchIcon } from "lucide-react";
import { request, type Evidence } from "./api";
import { Button } from "./components/ui/button";
import { errorText } from "./shared";
export function SearchPage({ open }: { open: (s: Evidence[]) => void }) {
  const { kind } = useParams();
  return <SearchForm key={kind} docs={kind === "documents"} open={open} />;
}
type Hit = Evidence & {
  subject?: string;
  ticket_id?: string;
  resolution_snippet?: string;
  chunk_id?: string;
};
function SearchForm({
  docs,
  open,
}: {
  docs: boolean;
  open: (s: Evidence[]) => void;
}) {
  const [q, setQ] = useState(""),
    [hits, setHits] = useState<Hit[] | null>(null),
    [busy, setBusy] = useState(false),
    [err, setErr] = useState("");
  return (
    <section className="page">
      <div className="kicker">
        {docs ? <BookOpen /> : <Ticket />}Knowledge search
      </div>
      <h1>{docs ? "Document" : "Ticket"} search</h1>
      <form
        className="searchbar"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setErr("");
          setHits(null);
          try {
            const r = await request<{ hits: Hit[] }>(
              docs ? "/documents/search" : "/retrieval/search",
              "POST",
              { query: q },
            );
            setHits(r.hits);
          } catch (x) {
            setErr(errorText(x));
          } finally {
            setBusy(false);
          }
        }}
      >
        <SearchIcon />
        <input
          aria-label="Search query"
          required
          minLength={3}
          maxLength={2000}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={
            docs ? "Search indexed documents…" : "Search historical tickets…"
          }
        />
        <Button disabled={busy}>Search</Button>
      </form>
      <p role="status">
        {busy
          ? "Searching…"
          : err || (hits === null ? "" : hits.length + " results")}
      </p>
      {hits?.map((h, i) => (
        <button
          className="hit"
          key={i}
          onClick={() =>
            open([
              {
                ...h,
                title: h.title || h.subject,
                source_record_id: h.ticket_id || h.chunk_id,
              },
            ])
          }
        >
          <small>{h.source || h.ticket_id}</small>
          <h3>{h.title || h.subject}</h3>
          <p>{h.snippet}</p>
        </button>
      ))}
    </section>
  );
}
