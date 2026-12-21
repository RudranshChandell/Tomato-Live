import React from "react";
import { motion } from "framer-motion";
import type { SurgeResponse } from "../types";

interface SurgeGaugeProps {
  surge: SurgeResponse | null;
}

export const SurgeGauge: React.FC<SurgeGaugeProps> = ({ surge }) => {
  const multiplier = surge?.surge_multiplier ?? 1.0;
  const clamped = Math.min(3, Math.max(1, multiplier));
  const progress = (clamped - 1) / 2; // 0..1 for 1.0x..3.0x

  const radius = 16;
  const circumference = Math.PI * radius; // semicircle
  const strokeDashoffset = circumference * (1 - progress);

  const color =
    multiplier >= 2.0
      ? "#FF4B2B"
      : multiplier > 1.3
        ? "#A855F7"
        : "#06B6D4";

  return (
    <div
      className="glass-pill flex items-center gap-2.5 rounded-2xl px-3 py-1.5"
      title={
        surge
          ? `Zone ${surge.bucket} • Demand: ${surge.demand} • Supply: ${surge.supply}`
          : "Waiting for surge telemetry"
      }
    >
      <div className="relative h-7 w-11 flex-shrink-0">
        <svg viewBox="0 0 40 24" className="h-full w-full overflow-visible">
          <path
            d="M 4 20 A 16 16 0 0 1 36 20"
            fill="none"
            stroke="rgba(255,255,255,0.12)"
            strokeWidth="3.5"
            strokeLinecap="round"
          />
          <motion.path
            d="M 4 20 A 16 16 0 0 1 36 20"
            fill="none"
            stroke={color}
            strokeWidth="3.5"
            strokeLinecap="round"
            strokeDasharray={circumference}
            initial={false}
            animate={{ strokeDashoffset }}
            transition={{ type: "spring", stiffness: 120, damping: 18 }}
            style={{ filter: `drop-shadow(0 0 6px ${color})` }}
          />
        </svg>
        <span
          className="absolute inset-x-0 bottom-0 text-center font-mono text-[9px] font-semibold tabular-nums"
          style={{ color }}
        >
          {multiplier.toFixed(1)}×
        </span>
      </div>

      <div className="hidden leading-tight xl:block">
        <div className="text-[10px] font-medium uppercase tracking-wider text-white/45">
          Surge
        </div>
        <div className="font-mono text-[11px] text-white/85 tabular-nums">
          {surge ? `${surge.demand}d / ${surge.supply}s` : "-- / --"}
        </div>
      </div>
    </div>
  );
};
