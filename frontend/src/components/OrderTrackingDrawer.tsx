import React, { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Activity,
  Bike,
  Check,
  Clock,
  Compass,
  Gauge,
  Layers,
  Loader2,
  MapPin,
  Sparkles,
  X,
  XCircle,
} from "lucide-react";
import type {
  EvalRider,
  OrderRecord,
  OrderStatus,
  TrackingEvent,
} from "../types";

interface OrderTrackingDrawerProps {
  order: OrderRecord | null;
  rider: EvalRider | null;
  sseStatus: "connecting" | "live" | "closed";
  events: TrackingEvent[];
  actionBusy: boolean;
  onClose: () => void;
  onMarkReady: (order: OrderRecord) => void;
  onAutoAcceptOffer: (order: OrderRecord) => void;
  onMarkPickedUp: (order: OrderRecord) => void;
  onMarkDelivered: (order: OrderRecord) => void;
  onCancelOrder: (order: OrderRecord) => void;
}

const PIPELINE_STEPS: OrderStatus[] = [
  "PLACED",
  "ACCEPTED",
  "READY",
  "PICKED_UP",
  "DELIVERED",
];

function formatCountdown(seconds: number | null): string {
  if (seconds === null || seconds < 0) return "--:--";
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export const OrderTrackingDrawer: React.FC<OrderTrackingDrawerProps> = ({
  order,
  rider,
  sseStatus,
  events,
  actionBusy,
  onClose,
  onMarkReady,
  onAutoAcceptOffer,
  onMarkPickedUp,
  onMarkDelivered,
  onCancelOrder,
}) => {
  const [countdown, setCountdown] = useState<number | null>(
    order?.eta_seconds ?? null
  );

  // Sync local 1s countdown whenever backend ETA updates via SSE
  useEffect(() => {
    setCountdown(order?.eta_seconds ?? null);
  }, [order?.id, order?.eta_seconds]);

  useEffect(() => {
    if (
      !order ||
      countdown === null ||
      countdown <= 0 ||
      order.status === "DELIVERED" ||
      order.status === "CANCELLED"
    ) {
      return;
    }
    const timer = window.setInterval(() => {
      setCountdown((prev) => (prev !== null && prev > 0 ? prev - 1 : prev));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [order?.id, order?.status, countdown === null]);

  const currentIdx = order
    ? PIPELINE_STEPS.indexOf(order.status)
    : -1;
  const isCancelled = order?.status === "CANCELLED";

  return (
    <AnimatePresence>
      {order && (
        <motion.section
          key="tracking-drawer"
          initial={{ x: 400, opacity: 0 }}
          animate={{ x: 0, opacity: 1 }}
          exit={{ x: 400, opacity: 0 }}
          transition={{ type: "spring", stiffness: 220, damping: 26 }}
          className="pointer-events-auto glass-panel flex max-h-[calc(100vh-140px)] w-full max-w-[390px] flex-col gap-3.5 overflow-hidden rounded-3xl p-4 sm:p-5"
        >
          {/* Header */}
          <div className="flex items-start justify-between gap-2">
            <div>
              <div className="flex items-center gap-2">
                <h2 className="font-display text-base font-bold text-white">
                  {order.label || `Order ${order.id.slice(0, 8)}`}
                </h2>
                <span
                  className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wide ${
                    sseStatus === "live"
                      ? "border-emerald-400/30 bg-emerald-500/15 text-emerald-300"
                      : sseStatus === "connecting"
                        ? "border-amber-400/30 bg-amber-500/15 text-amber-300"
                        : "border-white/15 bg-white/5 text-white/50"
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      sseStatus === "live"
                        ? "bg-emerald-400 animate-pulse shadow-[0_0_8px_#34D399]"
                        : sseStatus === "connecting"
                          ? "bg-amber-400 animate-pulse"
                          : "bg-white/35"
                    }`}
                  />
                  {sseStatus === "live"
                    ? "SSE Live"
                    : sseStatus === "connecting"
                      ? "Syncing"
                      : "Closed"}
                </span>
              </div>
              <p className="mt-0.5 font-mono text-[10px] text-white/40">
                ID: {order.id}
              </p>
            </div>
            <button
              onClick={onClose}
              aria-label="Close tracking drawer"
              className="rounded-xl border border-white/10 bg-white/[0.04] p-1.5 text-white/60 transition hover:border-white/25 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="custom-scroll flex-1 space-y-3.5 overflow-y-auto pr-1">
            {/* Dynamic ETA Hero Card */}
            <div className="relative overflow-hidden rounded-2xl border border-white/10 bg-gradient-to-br from-[#FF4B2B]/15 via-[#7C3AED]/10 to-[#06B6D4]/15 p-4">
              <div className="flex items-end justify-between">
                <div>
                  <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-white/60">
                    <Clock className="h-3.5 w-3.5 text-cyan-300" />
                    Live Dynamic ETA
                  </div>
                  <div className="mt-1 font-display text-3xl font-bold tracking-tight text-white tabular-nums">
                    {order.status === "DELIVERED"
                      ? "Arrived"
                      : order.status === "CANCELLED"
                        ? "Cancelled"
                        : formatCountdown(countdown)}
                  </div>
                </div>
                <div className="text-right">
                  <div className="text-[10px] uppercase tracking-wider text-white/45">
                    Total
                  </div>
                  <div className="font-mono text-lg font-semibold text-white tabular-nums">
                    ${order.total.toFixed(2)}
                  </div>
                </div>
              </div>

              {/* Animated Order State Pipeline */}
              <div className="mt-4">
                {isCancelled ? (
                  <div className="flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/15 px-3 py-2 text-xs font-medium text-rose-200">
                    <XCircle className="h-4 w-4" />
                    Order was cancelled before pickup
                  </div>
                ) : (
                  <div className="relative flex items-center justify-between">
                    {/* Track base */}
                    <div className="absolute left-3 right-3 top-3 h-[2px] bg-white/10" />
                    {/* Animated active track */}
                    <motion.div
                      className="absolute left-3 top-3 h-[2px] bg-gradient-to-r from-[#FF4B2B] via-[#EC4899] to-[#06B6D4]"
                      initial={false}
                      animate={{
                        width: `${Math.max(0, currentIdx) / (PIPELINE_STEPS.length - 1) * 92}%`,
                      }}
                      transition={{ type: "spring", stiffness: 120, damping: 20 }}
                      style={{ boxShadow: "0 0 12px rgba(6,182,212,0.7)" }}
                    />
                    {PIPELINE_STEPS.map((step, idx) => {
                      const done = idx < currentIdx || order.status === "DELIVERED";
                      const active = idx === currentIdx && order.status !== "DELIVERED";
                      return (
                        <div
                          key={step}
                          className="relative z-10 flex flex-col items-center gap-1.5"
                        >
                          <motion.div
                            animate={{ scale: active ? 1.15 : 1 }}
                            className={`flex h-6 w-6 items-center justify-center rounded-full border text-[10px] font-bold transition-colors ${
                              done
                                ? "border-emerald-300/70 bg-emerald-500 text-black shadow-[0_0_14px_rgba(52,211,153,0.7)]"
                                : active
                                  ? "border-white bg-gradient-to-br from-[#FF4B2B] to-[#7C3AED] text-white shadow-[0_0_18px_rgba(255,75,43,0.8)]"
                                  : "border-white/20 bg-[#0B0D14] text-white/35"
                            }`}
                          >
                            {done ? (
                              <Check className="h-3.5 w-3.5 stroke-[3]" />
                            ) : (
                              idx + 1
                            )}
                          </motion.div>
                          <span
                            className={`text-[9px] font-semibold uppercase tracking-wide ${
                              active
                                ? "text-white"
                                : done
                                  ? "text-emerald-300"
                                  : "text-white/35"
                            }`}
                          >
                            {step.replace("_", " ")}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>

            {/* Interactive Lifecycle Action Bar */}
            {order.status !== "DELIVERED" && order.status !== "CANCELLED" && (
              <div className="rounded-2xl border border-white/8 bg-white/[0.025] p-3">
                <div className="mb-2 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-white/45">
                  <Sparkles className="h-3 w-3 text-[#FF4B2B]" />
                  Live Lifecycle Controls
                </div>
                <div className="flex flex-wrap gap-2">
                  {order.status === "ACCEPTED" && (
                    <button
                      disabled={actionBusy}
                      onClick={() => onMarkReady(order)}
                      className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-cyan-500/20 border border-cyan-400/35 px-3 py-2 text-xs font-semibold text-cyan-200 transition hover:bg-cyan-500/30 disabled:opacity-50"
                    >
                      {actionBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                      Mark READY
                    </button>
                  )}

                  {order.status === "READY" && !order.assigned_rider_id && (
                    <button
                      disabled={actionBusy}
                      onClick={() => onAutoAcceptOffer(order)}
                      className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-violet-500/25 border border-violet-400/40 px-3 py-2 text-xs font-semibold text-violet-100 transition hover:bg-violet-500/35 disabled:opacity-50"
                    >
                      {actionBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                      Accept Offer
                    </button>
                  )}

                  {order.status === "READY" && order.assigned_rider_id && (
                    <button
                      disabled={actionBusy}
                      onClick={() => onMarkPickedUp(order)}
                      className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-[#FF4B2B]/25 border border-[#FF4B2B]/45 px-3 py-2 text-xs font-semibold text-[#FF9B87] transition hover:bg-[#FF4B2B]/35 disabled:opacity-50"
                    >
                      {actionBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                      Mark PICKED_UP
                    </button>
                  )}

                  {order.status === "PICKED_UP" && (
                    <button
                      disabled={actionBusy}
                      onClick={() => onMarkDelivered(order)}
                      className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-emerald-500/25 border border-emerald-400/45 px-3 py-2 text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/35 disabled:opacity-50"
                    >
                      {actionBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                      Mark DELIVERED
                    </button>
                  )}

                  {(order.status === "PLACED" ||
                    order.status === "ACCEPTED" ||
                    order.status === "READY") && (
                    <button
                      disabled={actionBusy}
                      onClick={() => onCancelOrder(order)}
                      className="rounded-xl border border-white/12 bg-white/[0.04] px-3 py-2 text-xs font-medium text-white/60 transition hover:border-rose-400/40 hover:bg-rose-500/15 hover:text-rose-200 disabled:opacity-50"
                    >
                      Cancel
                    </button>
                  )}
                </div>
              </div>
            )}

            {/* Assigned Rider Telemetry Card */}
            <div className="rounded-2xl border border-white/10 bg-white/[0.03] p-3.5">
              <div className="mb-2 flex items-center justify-between">
                <span className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-white/50">
                  <Bike className="h-3.5 w-3.5 text-[#FF4B2B]" />
                  Assigned Courier
                </span>
                {order.is_batched && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-violet-400/30 bg-violet-500/15 px-2 py-0.5 text-[9px] font-semibold text-violet-200">
                    <Layers className="h-2.5 w-2.5" />
                    Batched
                  </span>
                )}
              </div>
              {order.assigned_rider_id ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-xs font-semibold text-white">
                      Rider #{order.assigned_rider_id.slice(0, 8)}
                    </span>
                    <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                      EN ROUTE
                    </span>
                  </div>
                  <div className="grid grid-cols-3 gap-2 font-mono text-[10px]">
                    <div className="flex items-center gap-1 rounded-xl bg-white/[0.03] px-2 py-1.5 text-white/75 tabular-nums">
                      <Gauge className="h-3 w-3 text-cyan-300" />
                      {rider ? `${rider.speed_kmh.toFixed(0)} km/h` : "24 km/h"}
                    </div>
                    <div className="flex items-center gap-1 rounded-xl bg-white/[0.03] px-2 py-1.5 text-white/75 tabular-nums">
                      <Compass className="h-3 w-3 text-violet-300" />
                      {rider ? `${Math.round(rider.heading)}°` : "--"}
                    </div>
                    <div className="flex items-center gap-1 rounded-xl bg-white/[0.03] px-2 py-1.5 text-white/75 tabular-nums">
                      <MapPin className="h-3 w-3 text-[#FF7B63]" />
                      {rider ? rider.lat.toFixed(3) : "--"}
                    </div>
                  </div>
                </div>
              ) : (
                <p className="text-xs text-white/45">
                  Awaiting dispatch worker offer acceptance…
                </p>
              )}
            </div>

            {/* Real-Time SSE Event Timeline */}
            <div>
              <div className="mb-2 flex items-center justify-between px-1">
                <span className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-white/50">
                  <Activity className="h-3.5 w-3.5 text-cyan-400" />
                  Live Event Stream
                </span>
                <span className="font-mono text-[10px] text-white/35 tabular-nums">
                  {events.length} events
                </span>
              </div>
              <div className="space-y-2 border-l border-white/10 pl-3">
                {events.length === 0 ? (
                  <p className="text-[11px] text-white/35">
                    Listening on <span className="font-mono">order:{order.id.slice(0, 6)}:events</span>…
                  </p>
                ) : (
                  events.slice(0, 20).map((evt) => (
                    <motion.div
                      key={evt.id}
                      initial={{ opacity: 0, y: -6 }}
                      animate={{ opacity: 1, y: 0 }}
                      className="relative rounded-xl border border-white/8 bg-white/[0.025] px-2.5 py-2"
                    >
                      <span className="absolute -left-[17px] top-3 h-2 w-2 rounded-full bg-cyan-400 shadow-[0_0_8px_#06B6D4]" />
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[10px] font-semibold text-cyan-300">
                          {evt.event}
                        </span>
                        <span className="font-mono text-[9px] text-white/35 tabular-nums">
                          {new Date(evt.timestamp).toLocaleTimeString()}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] text-white/70">
                        {evt.summary}
                      </p>
                    </motion.div>
                  ))
                )}
              </div>
            </div>
          </div>
        </motion.section>
      )}
    </AnimatePresence>
  );
};
