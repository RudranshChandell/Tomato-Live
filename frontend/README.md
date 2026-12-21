# Tomato Live — Glassmorphic Command Center Frontend

Ultra-modern, dark-ambient, frosted-glass operations dashboard for the **Tomato Live** backend (`http://localhost:8000`).

Built with **Vite + React 18 + TypeScript + Tailwind CSS + Framer Motion + Lucide Icons + Leaflet (CartoDB Dark Matter tiles)**.

## Quick Start

Make sure the Tomato Live backend is running (`docker compose up -d` in the repo root), then:

```bash
cd frontend
cp .env.example .env
npm install && npm run dev
```

Open **`http://localhost:5173`** and click **Seed & Launch Demo**.

## Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `VITE_API_URL` | `http://localhost:8000` | Tomato Live FastAPI base URL |
| `VITE_PAYMENT_WEBHOOK_SECRET` | `whsec_aiopen_r2_test` | Used by browser Web Crypto API for One-Click Demo HMAC-SHA256 webhook signing |

## Features Included

- **Ambient Obsidian Canvas:** Drifting radial mesh orbs (tomato crimson `#FF4B2B`, electric violet `#7C3AED`, cyan `#06B6D4`) behind frosted glass panels (`backdrop-blur-2xl`).
- **Live Command Map:** Full-screen dark Leaflet map showing restaurants, pulsing riders with rotating directional heading arrows, animated delivery route polylines, and dropoff beacons.
- **System Health & Surge Dock:** Live polling of `GET /api/admin/invariants` (4 glowing green/red status dots) and `GET /api/dispatch/surge` (animated radial SVG gauge).
- **One-Click Demo Mode:** Seeds 10 riders, 3 kitchens, and 2 customers (`POST /api/eval/actors`), creates a sample order (`POST /api/orders`), signs & submits `POST /api/payments/webhook` via Web Crypto HMAC-SHA256, enables Auto-Pilot moving riders, and opens live SSE tracking immediately.
- **Real-Time Order Tracking Drawer:** Connects via `EventSource` to `GET /api/orders/{id}/track?token=<jwt>`, renders the animated pipeline (`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`), live `mm:ss` ETA countdown, assigned courier telemetry, interactive lifecycle controls, and real-time event feed.
- **AI Support Concierge:** Floating glass chat widget calling `POST /api/support/ask` with color-coded `DelayReason` badges, delayed minutes, ETA pills, and `tools_called` evidence chips.

## Build & Typecheck

```bash
npm run typecheck
npm run build
```
