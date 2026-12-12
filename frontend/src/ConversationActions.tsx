import { useEffect, useRef, useState } from "react";
import { Ellipsis, Pencil, Trash2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useMatch, useNavigate } from "react-router-dom";
import { type Conversation, request } from "./api";
import { Modal, date, errorText } from "./shared";
import { Button } from "./components/ui/button";

export function ConversationActions({
  conversation,
}: {
  conversation: Conversation;
}) {
  const [open, setOpen] = useState(false);
  const [action, setAction] = useState<"Rename" | "Delete" | null>(null);
  const [title, setTitle] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const cache = useQueryClient();
  const navigate = useNavigate();
  const active = useMatch("/chat/:id")?.params.id === conversation.id;
  const label = conversation.title || date(conversation.created_at);
  useEffect(() => {
    if (!open) return;
    function outside(e: Event) {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [open]);
  async function save() {
    if (!action || saving) return;
    setSaving(true);
    try {
      const path = "/conversations/" + conversation.id;
      if (action === "Rename") {
        await request(path, "PATCH", { title: title.trim() });
        await cache.invalidateQueries({
          queryKey: ["history", conversation.id],
        });
      } else {
        await request(path, "DELETE");
          sessionStorage.removeItem("support.turn." + conversation.id);
        if (active) navigate("/chat", { replace: true });
        cache.removeQueries({ queryKey: ["history", conversation.id] });
      }
      setAction(null);
      trigger.current?.focus();
      await cache.invalidateQueries({ queryKey: ["conversations"] });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(false);
    }
  }
  return (
    <div
      className="conversation-actions"
      ref={root}
      onKeyDown={(e) => {
        if (open && e.key === "Escape") {
          e.stopPropagation();
          e.preventDefault();
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <button
        ref={trigger}
        className="more-actions"
        aria-label={"Actions for " + label}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Ellipsis />
      </button>
      {open && (
        <div
          className="conversation-menu"
          role="group"
          aria-label="Conversation actions"
        >
          {(["Rename", "Delete"] as const).map((option) => (
            <button
              key={option}
              onClick={() => {
                trigger.current?.focus();
                setTitle(conversation.title || "");
                setError("");
                setOpen(false);
                setAction(option);
              }}
            >
              {option === "Rename" ? <Pencil /> : <Trash2 />}
              {option}
            </button>
          ))}
        </div>
      )}
      {action && (
        <Modal
          title={action + " conversation"}
          close={() => {
            if (!saving) {
              setAction(null);
              trigger.current?.focus();
            }
          }}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            {action === "Rename" ? (
              <input
                aria-label="Conversation title"
                value={title}
                maxLength={100}
                onChange={(e) => setTitle(e.target.value)}
                autoFocus
              />
            ) : (
              <p>
                Permanently delete “{label}” and its messages, citations and
                feedback?
              </p>
            )}
            {error && <p role="alert">{error}</p>}
            <Button disabled={saving || (action === "Rename" && !title.trim())}>
              {action === "Rename" ? "Save title" : "Delete permanently"}
            </Button>
          </form>
        </Modal>
      )}
    </div>
  );
}
