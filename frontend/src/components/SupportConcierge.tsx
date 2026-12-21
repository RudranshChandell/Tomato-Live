import React, { useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Bot,
  Loader2,
  Send,
  ShieldCheck,
  Sparkles,
  Wrench,
  X,
} from "lucide-react";
import { askSupportConcierge } from "../lib/api";
import type { ChatMessage, DelayReason, OrderRecord } from "../types";

interface SupportConciergeProps {
  activeOrder: OrderRecord | null;
}

const DELAY_BADGE_STYLES: Record<DelayReason, string> = {
  ON_TRACK: "border-emerald-400/35 bg-emerald-500/15 text-emerald-300",
  DELIVERED: "border-cyan-400/35 bg-cyan-500/15 text-cyan-300",
  PAYMENT_PENDING: "border-amber-400/35 bg-amber-500/15 text-amber-300",
  RESTAURANT_SLOW: "border-orange-400/35 bg-orange-500/15 text-orange-300",
  NO_RIDER_AVAILABLE: "border-violet-400/35 bg-violet-500/15 text-violet-200",
  OFFER_TIMEOUTS: "border-rose-400/35 bg-rose-500/15 text-rose-200",
  RIDER_FAR: "border-[#FF4B2B]/40 bg-[#FF4B2B]/15 text-[#FF9B87]",
  CANCELLED: "border-red-400/35 bg-red-500/15 text-red-300",
};

const QUICK_PROMPTS = [
  "Where is my order?",
  "Why is it delayed?",
  "What is the rider ETA?",
];

export const SupportConcierge: React.FC<SupportConciergeProps> = ({
  activeOrder,
}) => {
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: "welcome",
      role: "assistant",
      content:
        "Hi! I'm Tomato Live's grounded AI Concierge. Select or launch an order and ask me anything — every answer is backed by live DB/Redis tool calls.",
      timestamp: new Date().toISOString(),
    },
  ]);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const sendQuestion = async (questionText: string) => {
    const trimmed = questionText.trim();
    if (!trimmed || busy) return;

    const userMsg: ChatMessage = {
      id: `u_${Date.now()}`,
      role: "user",
      content: trimmed,
      timestamp: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, userMsg]);
    setInput("");

    if (!activeOrder || !activeOrder.customerToken) {
      setMessages((prev) => [
        ...prev,
        {
          id: `a_${Date.now()}`,
          role: "assistant",
          content:
            "Launch a demo order first using \"Seed & Launch Demo\" so I can inspect live telemetry and delay classification.",
          timestamp: new Date().toISOString(),
          isError: true,
        },
      ]);
      return;
    }

    setBusy(true);
    try {
      const result = await askSupportConcierge({
        orderId: activeOrder.id,
        question: trimmed,
        token: activeOrder.customerToken,
      });
      setMessages((prev) => [
        ...prev,
        {
          id: `a_${Date.now()}`,
          role: "assistant",
          content: result.answer,
          timestamp: new Date().toISOString(),
          meta: result,
        },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          id: `a_${Date.now()}`,
          role: "assistant",
          content:
            err instanceof Error
              ? err.message
              : "Could not reach AI Support Concierge.",
          timestamp: new Date().toISOString(),
          isError: true,
        },
      ]);
    } finally {
      setBusy(false);
      window.setTimeout(() => {
        scrollRef.current?.scrollTo({
          top: scrollRef.current.scrollHeight,
          behavior: "smooth",
        });
      }, 60);
    }
  };

  return (
    <div className="pointer-events-auto fixed bottom-5 right-5 z-40 flex flex-col items-end gap-3">
      <AnimatePresence>
        {open && (
          <motion.div
            key="concierge-panel"
            initial={{ opacity: 0, y: 24, scale: 0.94 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 20, scale: 0.95 }}
            transition={{ type: "spring", stiffness: 250, damping: 24 }}
            className="glass-panel flex h-[470px] w-[calc(100vw-40px)] max-w-[380px] flex-col overflow-hidden rounded-3xl"
          >
            {/* Header */}
            <div className="flex items-center justify-between border-b border-white/10 px-4 py-3">
              <div className="flex items-center gap-2.5">
                <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 to-cyan-500 shadow-[0_0_18px_rgba(124,58,237,0.5)]">
                  <Bot className="h-4 w-4 text-white" />
                </div>
                <div>
                  <div className="flex items-center gap-1.5">
                    <h3 className="font-display text-sm font-bold text-white">
                      AI Concierge
                    </h3>
                    <span className="inline-flex items-center gap-0.5 rounded-full border border-emerald-400/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[9px] text-emerald-300">
                      <ShieldCheck className="h-2.5 w-2.5" />
                      Grounded
                    </span>
                  </div>
                  <p className="font-mono text-[10px] text-white/45">
                    {activeOrder
                      ? `Order ${activeOrder.id.slice(0, 8)} • ${activeOrder.status}`
                      : "No order selected"}
                  </p>
                </div>
              </div>
              <button
                onClick={() => setOpen(false)}
                aria-label="Close AI Concierge"
                className="rounded-xl border border-white/10 bg-white/[0.04] p-1.5 text-white/60 transition hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {/* Messages */}
            <div
              ref={scrollRef}
              className="custom-scroll flex-1 space-y-3 overflow-y-auto px-4 py-3"
            >
              {messages.map((msg) => (
                <div
                  key={msg.id}
                  className={`flex flex-col ${
                    msg.role === "user" ? "items-end" : "items-start"
                  }`}
                >
                  <div
                    className={`max-w-[90%] rounded-2xl px-3.5 py-2.5 text-xs leading-relaxed ${
                      msg.role === "user"
                        ? "bg-gradient-to-br from-[#FF4B2B] to-[#7C3AED] text-white shadow-[0_6px_20px_rgba(255,75,43,0.28)]"
                        : msg.isError
                          ? "border border-rose-400/30 bg-rose-500/10 text-rose-200"
                          : "border border-white/10 bg-white/[0.05] text-white/85"
                    }`}
                  >
                    {msg.content}

                    {msg.meta && (
                      <div className="mt-2.5 space-y-2 border-t border-white/10 pt-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`rounded-full border px-2 py-0.5 font-mono text-[9px] font-semibold ${DELAY_BADGE_STYLES[msg.meta.delay_reason]}`}
                          >
                            {msg.meta.delay_reason}
                          </span>
                          <span className="rounded-full border border-white/12 bg-white/[0.05] px-2 py-0.5 font-mono text-[9px] text-white/75 tabular-nums">
                            {msg.meta.delay_minutes}m delayed
                          </span>
                          {msg.meta.eta_seconds !== null && (
                            <span className="rounded-full border border-cyan-400/25 bg-cyan-500/10 px-2 py-0.5 font-mono text-[9px] text-cyan-200 tabular-nums">
                              ETA ~{Math.max(1, Math.round(msg.meta.eta_seconds / 60))}m
                            </span>
                          )}
                        </div>

                        <div className="flex flex-wrap items-center gap-1">
                          <Wrench className="h-2.5 w-2.5 text-white/40" />
                          {msg.meta.tools_called.map((tool) => (
                            <span
                              key={tool}
                              className="rounded-md bg-white/[0.06] px-1.5 py-0.5 font-mono text-[9px] text-white/55"
                            >
                              {tool}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              ))}

              {busy && (
                <div className="flex items-center gap-2 text-xs text-white/50">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-400" />
                  Querying live DB &amp; Redis tools…
                </div>
              )}
            </div>

            {/* Quick Prompt Chips */}
            <div className="flex gap-1.5 overflow-x-auto px-4 pb-2 custom-scroll">
              {QUICK_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  onClick={() => void sendQuestion(prompt)}
                  disabled={busy}
                  className="whitespace-nowrap rounded-full border border-white/12 bg-white/[0.04] px-2.5 py-1 text-[10px] font-medium text-white/70 transition hover:border-cyan-400/40 hover:bg-cyan-500/10 hover:text-cyan-200"
                >
                  {prompt}
                </button>
              ))}
            </div>

            {/* Input */}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void sendQuestion(input);
              }}
              className="flex items-center gap-2 border-t border-white/10 p-3"
            >
              <input
                type="text"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder="Ask about status, ETA, or delays…"
                className="glass-input flex-1 rounded-xl px-3 py-2 text-xs text-white placeholder:text-white/35"
              />
              <button
                type="submit"
                disabled={busy || !input.trim()}
                className="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-[#FF4B2B] to-[#7C3AED] text-white transition hover:brightness-110 disabled:opacity-40"
              >
                <Send className="h-3.5 w-3.5" />
              </button>
            </form>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Floating Launcher Button */}
      <motion.button
        whileHover={{ scale: 1.05 }}
        whileTap={{ scale: 0.95 }}
        onClick={() => setOpen((prev) => !prev)}
        className="flex items-center gap-2 rounded-full bg-gradient-to-r from-[#7C3AED] via-[#EC4899] to-[#06B6D4] px-4 py-3 font-display text-xs font-semibold text-white shadow-[0_0_32px_rgba(124,58,237,0.5)] transition hover:shadow-[0_0_40px_rgba(6,182,212,0.55)]"
      >
        <Sparkles className="h-4 w-4" />
        <span>{open ? "Hide Concierge" : "AI Support"}</span>
      </motion.button>
    </div>
  );
};
