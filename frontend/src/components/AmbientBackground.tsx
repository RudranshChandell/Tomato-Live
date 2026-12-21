import React from "react";

/**
 * Deep obsidian ambient canvas with drifting radial gradient mesh orbs so
 * frosted glass panels refract subtle crimson, violet, and cyan hues.
 */
export const AmbientBackground: React.FC = () => {
  return (
    <div
      className="pointer-events-none fixed inset-0 z-0 overflow-hidden bg-[#06070A]"
      aria-hidden="true"
    >
      {/* Tomato Crimson orb */}
      <div
        className="absolute -left-40 -top-40 h-[560px] w-[560px] rounded-full opacity-[0.22] blur-[120px] animate-orb-drift-a"
        style={{
          background:
            "radial-gradient(circle at center, #FF4B2B 0%, rgba(255,75,43,0.18) 50%, transparent 72%)",
        }}
      />

      {/* Electric Violet orb */}
      <div
        className="absolute -bottom-48 -right-32 h-[620px] w-[620px] rounded-full opacity-[0.24] blur-[130px] animate-orb-drift-b"
        style={{
          background:
            "radial-gradient(circle at center, #7C3AED 0%, rgba(124,58,237,0.2) 48%, transparent 72%)",
        }}
      />

      {/* Cyan accent orb */}
      <div
        className="absolute left-[42%] top-[12%] h-[440px] w-[440px] rounded-full opacity-[0.16] blur-[120px] animate-orb-drift-c"
        style={{
          background:
            "radial-gradient(circle at center, #06B6D4 0%, rgba(6,182,212,0.12) 52%, transparent 72%)",
        }}
      />

      {/* Subtle architectural dot matrix */}
      <div
        className="absolute inset-0 opacity-[0.06]"
        style={{
          backgroundImage:
            "radial-gradient(rgba(255,255,255,0.65) 1px, transparent 1px)",
          backgroundSize: "28px 28px",
        }}
      />

      {/* Edge vignette for depth */}
      <div
        className="absolute inset-0"
        style={{
          background:
            "radial-gradient(circle at 50% 50%, transparent 45%, rgba(6,7,10,0.72) 100%)",
        }}
      />
    </div>
  );
};
