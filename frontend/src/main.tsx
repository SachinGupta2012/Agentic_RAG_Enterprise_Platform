import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  BrowserRouter,
  NavLink,
  Route,
  Routes,
  useNavigate,
} from "react-router-dom";
import {
  QueryClient,
  QueryClientProvider,
  useInfiniteQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  BookOpen,
  ChevronRight,
  Layers3,
  PanelLeftClose,
  PanelLeftOpen,
  MessageSquare,
  Moon,
  Plus,
  Sun,
  Ticket,
} from "lucide-react";
import { ChatRoute } from "./Chat";
import { ConversationActions } from "./ConversationActions";
import { SearchPage } from "./SearchPage";
import { Modal, date, errorText } from "./shared";
import { hosted, signIn, request, type Conversation, type Evidence } from "./api";
import { Button } from "./components/ui/button";
import { Skeleton } from "./components/ui/skeleton";
import "./style.css";
import "highlight.js/styles/github-dark.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: false, refetchOnWindowFocus: false },
    mutations: { retry: false },
  },
});
function Workspace() {
  const [signedIn, setSignedIn] = useState(!hosted);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  if (signedIn) return <App />;
  return <main><form className="compose" onSubmit={async (event) => {
    event.preventDefault();
    if (busy) return;
    const token = new FormData(event.currentTarget).get("token");
    setBusy(true);
    try {
      await signIn(String(token || ""));
      setSignedIn(true);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }}>
    <h1>Sign in to Support Desk</h1>
    <label>Owner access token <input type="password" name="token" autoComplete="current-password" required /></label>
    <Button disabled={busy}>Sign in</Button>
    {error && <p role="alert">{error}</p>}
  </form></main>;
}
function App() {
  const [mobile, setMobile] = useState(false),
    [collapsed, setCollapsed] = useState(
      () => localStorage.getItem("sidebar-collapsed") === "true",
    ),
    [dark, setDark] = useState(localStorage.getItem("theme") === "dark");
  const [q, setQ] = useState(""),
    [err, setErr] = useState(""),
    [busy, setBusy] = useState(false);
  const [sources, setSources] = useState<Evidence[]>([]);
  const navigate = useNavigate(),
    cache = useQueryClient();
  useEffect(() => {
    const screen = window.matchMedia("(max-width: 730px)");
    const close = () => setMobile(false);
    const escape = (e: KeyboardEvent) => {
      if (
        e.key === "Escape" &&
        !e.defaultPrevented &&
        !document.querySelector("dialog[open], .conversation-menu")
      )
        close();
    };
    screen.addEventListener("change", close);
    window.addEventListener("keydown", escape);
    return () => {
      screen.removeEventListener("change", close);
      window.removeEventListener("keydown", escape);
    };
  }, []);
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("theme", dark ? "dark" : "light");
  }, [dark]);
  const list = useInfiniteQuery({
    queryKey: ["conversations", q],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      request<Conversation[]>(
        "/conversations?q=" + encodeURIComponent(q) + "&offset=" + pageParam,
      ),
    getNextPageParam: (page, pages) =>
      page.length === 50 ? pages.length * 50 : undefined,
  });
  async function create() {
    setBusy(true);
    try {
      const c = await request<Conversation>("/conversations", "POST");
      await cache.invalidateQueries({ queryKey: ["conversations"] });
      navigate("/chat/" + c.id);
      setMobile(false);
      setErr("");
    } catch (e) {
      setErr(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className={"shell" + (collapsed ? " collapsed" : "")}>
      <header className="top">
        <button
          className="mobile"
          aria-label="Toggle navigation"
          aria-controls="workspace-navigation"
          aria-expanded={mobile}
          onClick={() => setMobile(!mobile)}
        >
          {mobile ? <PanelLeftClose /> : <PanelLeftOpen />}
        </button>
        <button
          className="desktop-toggle"
          aria-label={collapsed ? "Open sidebar" : "Close sidebar"}
          aria-controls="workspace-navigation"
          aria-expanded={!collapsed}
          onClick={() => {
            setCollapsed(!collapsed);
            localStorage.setItem("sidebar-collapsed", String(!collapsed));
          }}
        >
          {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
        </button>
        <span className="logo">
          <Layers3 />
        </span>
        <strong>Support Desk</strong>
        <span className="divider" />
        <span>Knowledge workspace</span>
        <button
          className="theme"
          aria-label="Toggle theme"
          onClick={() => setDark(!dark)}
        >
          {dark ? <Sun /> : <Moon />}
        </button>
      </header>
      {mobile && (
        <button
          className="sidebar-backdrop"
          aria-label="Close navigation"
          onClick={() => setMobile(false)}
        />
      )}
      <aside id="workspace-navigation" className={mobile ? "shown" : ""}>
        <Button disabled={busy} onClick={create}>
          <Plus />
          New conversation
        </Button>
        <div className="navlabel">Workspace</div>
        <nav onClick={() => setMobile(false)}>
          <NavLink to="/chat">
            <MessageSquare />
            Chat
          </NavLink>
          <NavLink to="/search/documents">
            <BookOpen />
            Document search
          </NavLink>
          <NavLink to="/search/tickets">
            <Ticket />
            Ticket search
          </NavLink>
        </nav>
        <div className="navlabel">Conversations</div>
        <input
          aria-label="Search conversation history"
          placeholder="Find a conversation"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <nav className="history">
          {list.data?.pages.flat().map((c) => (
            <div className="conversation-row" key={c.id}>
              <NavLink onClick={() => setMobile(false)} to={"/chat/" + c.id}>
                {c.title || date(c.created_at)}
              </NavLink>
              <ConversationActions conversation={c} />
            </div>
          ))}
        </nav>
        {list.hasNextPage && (
          <button onClick={() => list.fetchNextPage()}>
            More conversations
          </button>
        )}
        {list.isPending && (
          <div role="status">
            <small>Loading history…</small>
            <Skeleton className="mt-2 h-7 w-full bg-[var(--line)]" />
          </div>
        )}
        {!list.isPending && !list.error && !list.data?.pages.flat().length && (
          <small>No conversations found.</small>
        )}
        {(list.error || err) && (
          <small role="alert">{err || errorText(list.error)}</small>
        )}
      </aside>
      <main>
        <Routes>
          <Route path="/chat/:id" element={<ChatRoute open={setSources} />} />
          <Route
            path="/search/:kind"
            element={<SearchPage open={setSources} />}
          />
          <Route
            path="*"
            element={
              <section className="welcome">
                <span className="heroicon">
                  <MessageSquare />
                </span>
                <h1>Ask your support workspace</h1>
                <p>
                  Find answers in support tickets and reference documents, with
                  evidence you can inspect.
                </p>
                <Button onClick={create} disabled={busy}>
                  <Plus />
                  Start a conversation
                </Button>
                <div className="cards">
                  <NavLink to="/search/documents">
                    <BookOpen />
                    <strong>Explore documents</strong>
                    <ChevronRight />
                  </NavLink>
                  <NavLink to="/search/tickets">
                    <Ticket />
                    <strong>Search tickets</strong>
                    <ChevronRight />
                  </NavLink>
                </div>
              </section>
            }
          />
        </Routes>
      </main>
      {!!sources.length && (
        <Modal title="Source evidence" close={() => setSources([])}>
          {sources.map((s, i) => (
            <article key={i}>
              <small>
                {s.source || s.collection || s.source_record_id || "Source"}
              </small>
              <h3>{s.title || s.source_record_id || s.source_id}</h3>
              <p>Section · {s.section || "Unavailable"}</p>
              {s.position && <p>Position · {s.position}</p>}
              <blockquote>
                {s.quote || s.snippet || "Snapshot unavailable"}
              </blockquote>
            </article>
          ))}
        </Modal>
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={queryClient}>
    <BrowserRouter>
      <Workspace />
    </BrowserRouter>
  </QueryClientProvider>,
);
