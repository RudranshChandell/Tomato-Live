import React from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Bike,
  ChevronLeft,
  ChevronRight,
  Navigation,
  Plus,
  Radio,
  ShoppingBag,
} from "lucide-react";
import type { EvalRider, OrderRecord, OrderStatus } from "../types";

interface OrdersSidebarProps {
  orders: OrderRecord[];
  riders: EvalRider[];
  selectedOrderId: string | null;
  autoPilot: boolean;
  canCreateOrder: boolean;
  isCreatingOrder: boolean;
  collapsed: boolean;
  onToggleCollapse: () => void;
  onToggleAutoPilot: () => void;
  onSelectOrder: (orderId: string) => void;
  onCreateExtraOrder: () => void;
}

const STATUS_STYLE: Record<OrderStatus, string> = {
  PLACED: "bg-amber-500/15 text-amber-300 border-amber-400/25",
  ACCEPTED: "bg-violet-500/15 text-violet-300 border-violet-400/25",
  READY: "bg-cyan-500/15 text-cyan-300 border-cyan-400/25",
  PICKED_UP: "bg-[#FF4B2B]/15 text-[#FF8066] border-[#FF4B2B]/30",
  DELIVERED: "bg-emerald-500/15 text-emerald-300 border-emerald-400/25",
  CANCELLED: "bg-rose-500/15 text-rose-300 border-rose-400/25",
};

export const OrdersSidebar: React.FC<OrdersSidebarProps> = ({
  orders,
  riders,
  selectedOrderId,
  autoPilot,
  canCreateOrder,
  isCreatingOrder,
  collapsed,
  onToggleCollapse,
  onToggleAutoPilot,
  onSelectOrder,
  onCreateExtraOrder,
}) => {
  const activeOrders = orders.filter(
    (o) => o.status !== "DELIVERED" && o.status !== "CANCELLED"
  ).length;
  const busyRiders = riders.filter((r) => Boolean(r.activeOrderId)).length;

  return (
    <motion.aside
      initial={{ x: -24, opacity: 0 }}
      animate={{ x: 0, opacity: 1 }}
      transition={{ type: "spring", stiffness: 200, damping: 24, delay: 0.08 }}
      className="pointer-events-auto relative flex flex-col"
    >
      <button
        onClick={onToggleCollapse}
        aria-label={collapsed ? "Expand orders panel" : "Collapse orders panel"}
        className="glass-pill absolute -right-3 top-5 z-20 flex h-7 w-7 items-center justify-center rounded-full text-white/70 transition hover:border-white/30 hover:text-white"
      >
        {collapsed ? (
          <ChevronRight className="h-3.5 w-3.5" />
        ) : (
          <ChevronLeft className="h-3.5 w-3.5" />
        )}
      </button>

      <AnimatePresence mode="wait">
        {collapsed ? (
          <motion.div
            key="collapsed"
            initial={{ opacity: 0, width: 52 }}
            animate={{ opacity: 1, width: 56 }}
            exit={{ opacity: 0, width: 52 }}
            className="glass-panel flex flex-col items-center gap-4 rounded-3xl py-4"
          >
            <div className="flex flex-col items-center gap-1">
              <ShoppingBag className="h-4 w-4 text-[#FF4B2B]" />
              <span className="font-mono text-[11px] font-semibold tabular-nums">
                {activeOrders}
              </span>
            </div>
            <div className="flex flex-col items-center gap-1">
              <Bike className="h-4 w-4 text-cyan-400" />
              <span className="font-mono text-[11px] font-semibold tabular-nums">
                {riders.length}
              </span>
            </div>
          </motion.div>
        ) : (
          <motion.div
            key="expanded"
            initial={{ opacity: 0, x: -12 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: -12 }}
            transition={{ duration: 0.2 }}
            className="glass-panel flex max-h-[calc(100vh-140px)] w-[290px] flex-col gap-3.5 overflow-hidden rounded-3xl p-4 sm:w-[310px]"
          >
            {/* Fleet Telemetry Grid */}
            <div className="grid grid-cols-3 gap-2">
              <div className="rounded-2xl border border-white/8 bg-white/[0.03] px-2.5 py-2 text-center">
                <div className="font-display text-lg font-bold text-white tabular-nums">
                  {activeOrders}
                </div>
                <div className="text-[10px] uppercase tracking-wider text-white/45">
                  Active
                </div>
              </div>
              <div className="rounded-2xl border border-white/8 bg-white/[0.03] px-2.5 py-2 text-center">
                <div className="font-display text-lg font-bold text-cyan-300 tabular-nums">
                  {riders.length}
                </div>
                <div className="text-[10px] uppercase tracking-wider text-white/45">
                  Riders
                </div>
              </div>
              <div className="rounded-2xl border border-white/8 bg-white/[0.03] px-2.5 py-2 text-center">
                <div className="font-display text-lg font-bold text-[#FF7B63] tabular-nums">
                  {busyRiders}
                </div>
                <div className="text-[10px] uppercase tracking-wider text-white/45">
                  On Trip
                </div>
              </div>
            </div>

            {/* Auto-Pilot + Add Order Controls */}
            <div className="flex items-center gap-2">
              <button
                onClick={onToggleAutoPilot}
                disabled={riders.length === 0}
                className={`flex flex-1 items-center justify-center gap-1.5 rounded-2xl border px-3 py-2 text-[11px] font-semibold transition disabled:opacity-40 ${
                  autoPilot
                    ? "border-cyan-400/40 bg-cyan-500/15 text-cyan-200 shadow-[0_0_20px_rgba(6,182,212,0.2)]"
                    : "border-white/10 bg-white/[0.04] text-white/70 hover:bg-white/[0.08]"
                }`}
              >
                <Radio
                  className={`h-3.5 w-3.5 ${autoPilot ? "animate-pulse text-cyan-300" : ""}`}
                />
                {autoPilot ? "Auto-Pilot ON" : "Auto-Pilot OFF"}
              </button>

              {canCreateOrder && (
                <button
                  onClick={onCreateExtraOrder}
                  disabled={isCreatingOrder}
                  className="flex items-center gap-1 rounded-2xl border border-white/12 bg-white/[0.06] px-3 py-2 text-[11px] font-semibold text-white transition hover:border-[#FF4B2B]/50 hover:bg-[#FF4B2B]/20 disabled:opacity-50"
                >
                  <Plus className="h-3.5 w-3.5" />
                  Order
                </button>
              )}
            </div>

            {/* Map Legend */}
            <div className="flex items-center justify-between rounded-xl border border-white/5 bg-white/[0.02] px-3 py-1.5 text-[10px] text-white/50">
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-sm bg-gradient-to-br from-violet-500 to-pink-500" />
                Kitchen
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-cyan-400" />
                Idle
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-[#FF4B2B]" />
                Delivering
              </span>
            </div>

            {/* Orders List */}
            <div className="flex items-center justify-between px-1">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-white/50">
                Live Orders
              </span>
              <span className="font-mono text-[10px] text-white/35 tabular-nums">
                {orders.length} total
              </span>
            </div>

            <div className="custom-scroll flex-1 space-y-2 overflow-y-auto pr-1">
              {orders.length === 0 ? (
                <div className="rounded-2xl border border-dashed border-white/12 bg-white/[0.02] px-4 py-8 text-center">
                  <Navigation className="mx-auto mb-2 h-6 w-6 text-white/25" />
                  <p className="text-xs font-medium text-white/60">
                    No active orders yet
                  </p>
                  <p className="mt-1 text-[11px] text-white/35">
                    Click <span className="text-white/70">Seed &amp; Launch Demo</span>{" "}
                    above to stream live riders, routes, and SSE tracking.
                  </p>
                </div>
              ) : (
                orders.map((order) => {
                  const selected = order.id === selectedOrderId;
                  return (
                    <motion.button
                      layout
                      key={order.id}
                      onClick={() => onSelectOrder(order.id)}
                      className={`w-full rounded-2xl border p-3 text-left transition-all ${
                        selected
                          ? "border-[#FF4B2B]/55 bg-[#FF4B2B]/[0.11] shadow-[0_0_24px_rgba(255,75,43,0.16)]"
                          : "border-white/8 bg-white/[0.03] hover:border-white/20 hover:bg-white/[0.06]"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-display text-xs font-semibold text-white">
                          {order.label || `Order ${order.id.slice(0, 8)}`}
                        </span>
                        <span
                          className={`rounded-full border px-2 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wide ${STATUS_STYLE[order.status]}`}
                        >
                          {order.status}
                        </span>
                      </div>

                      <div className="mt-1.5 flex items-center justify-between text-[11px] text-white/55">
                        <span className="truncate">
                          {order.restaurantName || "Eval Kitchen"}
                        </span>
                        <span className="font-mono font-medium text-white/85 tabular-nums">
                          ${order.total.toFixed(2)}
                        </span>
                      </div>

                      {order.eta_seconds !== null &&
                        order.status !== "DELIVERED" &&
                        order.status !== "CANCELLED" && (
                          <div className="mt-1.5 flex items-center gap-1.5 font-mono text-[10px] text-cyan-300 tabular-nums">
                            <span className="h-1.5 w-1.5 rounded-full bg-cyan-400 animate-pulse" />
                            ETA ~{Math.max(1, Math.round(order.eta_seconds / 60))} min
                          </div>
                        )}
                    </motion.button>
                  );
                })
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.aside>
  );
};
