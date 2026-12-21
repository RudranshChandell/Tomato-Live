/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        obsidian: "#06070A",
        tomato: "#FF4B2B",
        violet: "#7C3AED",
        cyan: "#06B6D4",
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "sans-serif"],
        display: ["Space Grotesk", "Inter", "system-ui", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "monospace"],
      },
      keyframes: {
        "orb-drift-a": {
          "0%, 100%": { transform: "translate(0px, 0px) scale(1)" },
          "33%": { transform: "translate(70px, -45px) scale(1.08)" },
          "66%": { transform: "translate(-40px, 50px) scale(0.95)" },
        },
        "orb-drift-b": {
          "0%, 100%": { transform: "translate(0px, 0px) scale(1)" },
          "40%": { transform: "translate(-80px, -50px) scale(1.12)" },
          "75%": { transform: "translate(50px, 35px) scale(0.92)" },
        },
        "orb-drift-c": {
          "0%, 100%": { transform: "translate(0px, 0px) scale(1)" },
          "50%": { transform: "translate(-60px, 60px) scale(1.06)" },
        },
        "marker-pulse": {
          "0%": { transform: "scale(0.8)", opacity: "0.75" },
          "100%": { transform: "scale(2.5)", opacity: "0" },
        },
        "dash-flow": {
          "0%": { strokeDashoffset: "24" },
          "100%": { strokeDashoffset: "0" },
        },
      },
      animation: {
        "orb-drift-a": "orb-drift-a 18s ease-in-out infinite",
        "orb-drift-b": "orb-drift-b 22s ease-in-out infinite",
        "orb-drift-c": "orb-drift-c 16s ease-in-out infinite",
        "marker-pulse": "marker-pulse 2s cubic-bezier(0, 0, 0.2, 1) infinite",
        "dash-flow": "dash-flow 1.2s linear infinite",
      },
    },
  },
  plugins: [],
};
