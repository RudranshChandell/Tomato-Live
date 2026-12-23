import React from "react";
import { motion } from "framer-motion";
import { Flame, Loader2, Rocket, ShieldCheck, ShieldAlert } from "lucide-react";
import type { HealthResponse, InvariantsResponse, SurgeResponse } from "../types";
import { SurgeGauge } from "./SurgeGauge";

interface TopCommandBarProps {
  health: HealthResponse | null;
  invariants: InvariantsResponse | null;
  surge: SurgeResponse | null;
  isSeeding: boolean;
  onLaunchDemo: () => void;
}

const INVARIANT_LABELS: Array<{
  key: keyof InvariantsResponse["checks"];
  shortLabel: string;
  title: string;
}> = [
  {
    key: "double_assigned_orders",
    shortLabel: "0× Double",
    title: "double_assigned_orders",
  },
  {
    key: "over_capacity_riders",
    shortLabel: "Capacity",
    title: "over_capacity_riders",
  },
  {
    key: "unpaid_accepted_orders",
    shortLabel: "Paid Gate",
    title: "unpaid_accepted_orders",
  },
  {
    key: "stuck_expired_offers",
    shortLabel: "Offers OK",
    title: "stuck_expired_offers",
  },
];

export const TopCommandBar: React.FC<TopCommandBarProps> = ({
  health,
  invariants,
  surge,
  isSeeding,
  onLaunchDemo,
}) => {
  const apiOnline = health?.status === "ok";
  const allHealthy = invariants?.healthy ?? false;

  return (
    <motion.header
      initial={{ y: -24, opacity: 0 }}
      animate={{ y: 0, opacity: 1 }}
      transition={{ type: "spring", stiffness: 220, damping: 24 }}
      className="pointer-events-auto glass-panel mx-auto flex w-full max-w-[1440px] flex-wrap items-center justify-between gap-3 rounded-3xl px-4 py-2.5 sm:px-5 lg:flex-nowrap"
    >
      {/* Brand + Backend Health */}
      <div className="flex items-center gap-3">
        <div className="relative flex h-10 w-10 items-center justify-center rounded-2xl bg-gradient-to-br from-[#FF4B2B] via-[#E11D48] to-[#7C3AED] shadow-[0_0_24px_rgba(255,75,43,0.45)]">
          <Flame className="h-5 w-5 text-white" />
        </div>
        <div>
          <div className="flex items-center gap-2">
            <h1 className="font-display text-base font-bold tracking-tight text-white sm:text-lg">
              Tomato Live
            </h1>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wide ${
                apiOnline
                  ? "bg-emerald-500/15 text-emerald-300 border border-emerald-400/25"
                  : "bg-rose-500/15 text-rose-300 border border-rose-400/25"
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  apiOnline
                    ? "bg-emerald-400 shadow-[0_0_8px_#34D399]"
                    : "bg-rose-400 animate-pulse"
                }`}
              />
              {apiOnline ? "Live" : "Offline"}
            </span>
          </div>
          <p className="hidden text-[11px] text-white/45 sm:block">
            Real-Time Dispatch Command Center
          </p>
        </div>
      </div>

      {/* Invariants Status Dock */}
      <div className="hidden shrink-0 items-center gap-2 lg:flex">
        <div className="glass-pill flex items-center gap-2 rounded-2xl px-3 py-1.5">
          {invariants ? (
            allHealthy ? (
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
            ) : (
              <ShieldAlert className="h-4 w-4 text-rose-400 animate-pulse" />
            )
          ) : (
            <ShieldCheck className="h-4 w-4 text-white/30" />
          )}

          <div className="flex items-center gap-2.5">
            {INVARIANT_LABELS.map(({ key, shortLabel, title }) => {
              const value = invariants?.checks[key];
              const ok = value === 0;
              return (
                <div
                  key={key}
                  title={`${title}: ${value ?? "loading"}`}
                  className="flex items-center gap-1.5 border-l border-white/10 pl-2.5 first:border-l-0 first:pl-0"
                >
                  <span
                    className={`h-2 w-2 rounded-full transition-all ${
                      value === undefined
                        ? "bg-white/25"
                        : ok
                          ? "bg-emerald-400 shadow-[0_0_10px_#34D399]"
                          : "bg-rose-500 shadow-[0_0_10px_#F43F5E] animate-pulse"
                    }`}
                  />
                  <span className="text-[11px] font-medium text-white/75">
                    {shortLabel}
                  </span>
                  <span
                    className={`font-mono text-[11px] font-semibold tabular-nums ${
                      value === undefined
                        ? "text-white/40"
                        : ok
                          ? "text-emerald-300"
                          : "text-rose-300"
                    }`}
                  >
                    {value ?? "-"}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* Surge Gauge + One-Click Demo CTA */}
      <div className="flex shrink-0 items-center gap-2.5">
        <SurgeGauge surge={surge} />

        <motion.button
          whileHover={{ scale: 1.03 }}
          whileTap={{ scale: 0.96 }}
          onClick={onLaunchDemo}
          disabled={isSeeding}
          className="group relative inline-flex items-center gap-2 overflow-hidden rounded-2xl bg-gradient-to-r from-[#FF4B2B] via-[#EC4899] to-[#7C3AED] px-4 py-2.5 font-display text-xs font-semibold text-white shadow-[0_0_28px_rgba(255,75,43,0.4)] transition-shadow hover:shadow-[0_0_38px_rgba(124,58,237,0.55)] disabled:cursor-not-allowed disabled:opacity-70 sm:text-sm"
        >
          <span className="absolute inset-0 bg-gradient-to-r from-white/0 via-white/20 to-white/0 opacity-0 transition-opacity duration-500 group-hover:opacity-100" />
          {isSeeding ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Rocket className="h-4 w-4" />
          )}
          <span className="relative">
            {isSeeding ? "Launching..." : "Seed & Launch Demo"}
          </span>
        </motion.button>
      </div>
    </motion.header>
  );
};
