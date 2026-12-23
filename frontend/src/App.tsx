import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { AmbientBackground } from "./components/AmbientBackground";
import { LiveCommandMap } from "./components/LiveCommandMap";
import { OrdersSidebar } from "./components/OrdersSidebar";
import { OrderTrackingDrawer } from "./components/OrderTrackingDrawer";
import { SupportConcierge } from "./components/SupportConcierge";
import { TopCommandBar } from "./components/TopCommandBar";
import {
  acceptRiderOffer,
  API_BASE_URL,
  buildOrderTrackUrl,
  createOrder,
  fetchHealth,
  fetchInvariants,
  fetchRiderOffers,
  fetchSurge,
  pingRiderLocation,
  seedEvalActors,
  sendSignedPaymentWebhook,
  updateOrderStatus,
} from "./lib/api";
import type {
  EvalCustomer,
  EvalRestaurant,
  EvalRider,
  HealthResponse,
  InvariantsResponse,
  OrderRecord,
  OrderStatus,
  SurgeResponse,
  TrackingEvent,
} from "./types";

const DEFAULT_CENTER = { lat: 12.9716, lng: 77.5946 };

const KITCHEN_NAMES = [
  "Crimson Oven",
  "Obsidian Ramen",
  "Neon Biryani",
  "Velvet Tacos",
  "Cyan Sushi Lab",
  "Midnight Pizza",
];

const MENU_ITEMS = [
  { name: "Truffle Burrata Pizza", price: 18.5, quantity: 1 },
  { name: "Spicy Dan Dan Noodles", price: 14.0, quantity: 2 },
  { name: "Charcoal Paneer Bowl", price: 16.0, quantity: 1 },
  { name: "Yuzu Crispy Wings", price: 12.5, quantity: 1 },
  { name: "Smoked Garlic Naan Set", price: 11.0, quantity: 2 },
];

const SSE_EVENT_NAMES = [
  "initial_snapshot",
  "status_update",
  "offer_created",
  "offer_expired",
  "offer_rejected",
  "rider_assigned",
  "location_update",
];

function computeHeading(
  fromLat: number,
  fromLng: number,
  toLat: number,
  toLng: number
): number {
  const y = Math.sin(((toLng - fromLng) * Math.PI) / 180) *
    Math.cos((toLat * Math.PI) / 180);
  const x =
    Math.cos((fromLat * Math.PI) / 180) * Math.sin((toLat * Math.PI) / 180) -
    Math.sin((fromLat * Math.PI) / 180) *
      Math.cos((toLat * Math.PI) / 180) *
      Math.cos(((toLng - fromLng) * Math.PI) / 180);
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
}

function stepCoord(
  lat: number,
  lng: number,
  targetLat: number,
  targetLng: number,
  stepDeg: number
): { lat: number; lng: number; heading: number } {
  const dLat = targetLat - lat;
  const dLng = targetLng - lng;
  const dist = Math.hypot(dLat, dLng);
  const heading = computeHeading(lat, lng, targetLat, targetLng);
  if (dist <= stepDeg || dist < 1e-6) {
    return { lat: targetLat, lng: targetLng, heading };
  }
  const ratio = stepDeg / dist;
  return { lat: lat + dLat * ratio, lng: lng + dLng * ratio, heading };
}

function summarizeEvent(eventName: string, data: Record<string, unknown>): string {
  switch (eventName) {
    case "initial_snapshot":
      return `Snapshot synced • status=${String(data.status ?? "")}${
        typeof data.eta_seconds === "number"
          ? ` • ETA ~${Math.max(1, Math.round(data.eta_seconds / 60))}m`
          : ""
      }`;
    case "status_update":
      return `${String(data.from_status ?? "")} → ${String(
        data.to_status ?? data.status ?? ""
      )}`;
    case "offer_created":
      return `Offer dispatched to Rider ${String(data.rider_id ?? "").slice(0, 6)}${
        data.is_batched ? " (batched)" : ""
      }`;
    case "offer_expired":
      return `Offer expired • re-enqueueing order`;
    case "offer_rejected":
      return `Rider ${String(data.rider_id ?? "").slice(0, 6)} rejected offer`;
    case "rider_assigned":
      return `Rider ${String(data.rider_id ?? "").slice(0, 6)} accepted • ETA ${
        typeof data.eta_seconds === "number"
          ? `${Math.max(1, Math.round(data.eta_seconds / 60))}m`
          : "--"
      }`;
    case "location_update":
      return `Ping (${Number(data.lat ?? 0).toFixed(4)}, ${Number(
        data.lng ?? 0
      ).toFixed(4)}) • ETA ${
        typeof data.eta_seconds === "number"
          ? `${Math.max(1, Math.round(data.eta_seconds / 60))}m`
          : "--"
      }`;
    default:
      return JSON.stringify(data).slice(0, 80);
  }
}

interface ToastState {
  id: number;
  kind: "success" | "error";
  message: string;
}

export default function App() {
  const [mapCenter, setMapCenter] = useState(DEFAULT_CENTER);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [invariants, setInvariants] = useState<InvariantsResponse | null>(null);
  const [surge, setSurge] = useState<SurgeResponse | null>(null);

  const [riders, setRiders] = useState<EvalRider[]>([]);
  const [restaurants, setRestaurants] = useState<EvalRestaurant[]>([]);
  const [customers, setCustomers] = useState<EvalCustomer[]>([]);
  const [orders, setOrders] = useState<OrderRecord[]>([]);
  const [selectedOrderId, setSelectedOrderId] = useState<string | null>(null);
  const [trackingEvents, setTrackingEvents] = useState<TrackingEvent[]>([]);
  const [sseStatus, setSseStatus] = useState<"connecting" | "live" | "closed">("closed");

  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [autoPilot, setAutoPilot] = useState(false);
  const [isSeeding, setIsSeeding] = useState(false);
  const [isCreatingOrder, setIsCreatingOrder] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [toast, setToast] = useState<ToastState | null>(null);

  const ridersRef = useRef<EvalRider[]>([]);
  const ordersRef = useRef<OrderRecord[]>([]);
  ridersRef.current = riders;
  ordersRef.current = orders;

  const showToast = useCallback((kind: "success" | "error", message: string) => {
    const id = Date.now();
    setToast({ id, kind, message });
    window.setTimeout(() => {
      setToast((prev) => (prev?.id === id ? null : prev));
    }, 4500);
  }, []);

  // Poll /health, /api/admin/invariants, and /api/dispatch/surge every 5s
  useEffect(() => {
    let active = true;
    const poll = async () => {
      const [h, inv, srg] = await Promise.allSettled([
        fetchHealth(),
        fetchInvariants(),
        fetchSurge(mapCenter.lat, mapCenter.lng),
      ]);
      if (!active) return;
      if (h.status === "fulfilled") setHealth(h.value);
      else setHealth(null);
      if (inv.status === "fulfilled") setInvariants(inv.value);
      if (srg.status === "fulfilled") setSurge(srg.value);
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [mapCenter.lat, mapCenter.lng]);

  const selectedOrder = useMemo(
    () => orders.find((o) => o.id === selectedOrderId) ?? null,
    [orders, selectedOrderId]
  );

  const assignedRider = useMemo(() => {
    if (!selectedOrder?.assigned_rider_id) return null;
    return riders.find((r) => r.id === selectedOrder.assigned_rider_id) ?? null;
  }, [riders, selectedOrder?.assigned_rider_id]);

  // Live SSE Subscription for the selected order
  useEffect(() => {
    if (!selectedOrder?.id || !selectedOrder?.customerToken) {
      setSseStatus("closed");
      return;
    }

    setTrackingEvents([]);
    setSseStatus("connecting");
    const url = buildOrderTrackUrl(selectedOrder.id, selectedOrder.customerToken);
    const source = new EventSource(url);

    source.onopen = () => setSseStatus("live");
    source.onerror = () => setSseStatus("connecting");

    const handleFrame = (eventName: string, raw: string) => {
      let data: Record<string, unknown>;
      try {
        data = JSON.parse(raw) as Record<string, unknown>;
      } catch {
        return;
      }

      setSseStatus("live");
      setTrackingEvents((prev) => [
        {
          id: `${eventName}_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
          event: eventName,
          timestamp:
            typeof data.timestamp === "string"
              ? data.timestamp
              : new Date().toISOString(),
          summary: summarizeEvent(eventName, data),
          payload: data,
        },
        ...prev,
      ].slice(0, 60));

      setOrders((prev) =>
        prev.map((ord) => {
          if (ord.id !== selectedOrder.id) return ord;
          const next = { ...ord };
          if (typeof data.status === "string") {
            next.status = data.status as OrderStatus;
          } else if (typeof data.to_status === "string") {
            next.status = data.to_status as OrderStatus;
          }
          if (typeof data.eta_seconds === "number") {
            next.eta_seconds = data.eta_seconds;
          }
          if (typeof data.assigned_rider_id === "string") {
            next.assigned_rider_id = data.assigned_rider_id;
          } else if (
            eventName === "rider_assigned" &&
            typeof data.rider_id === "string"
          ) {
            next.assigned_rider_id = data.rider_id;
          }
          if (typeof data.is_batched === "boolean") {
            next.is_batched = data.is_batched;
          }
          return next;
        })
      );

      // Update live rider marker position/heading on initial_snapshot & location_update
      const locObj =
        eventName === "initial_snapshot" && data.rider_location
          ? (data.rider_location as Record<string, unknown>)
          : eventName === "location_update"
            ? data
            : null;
      if (
        locObj &&
        typeof locObj.rider_id === "string" &&
        typeof locObj.lat === "number" &&
        typeof locObj.lng === "number"
      ) {
        setRiders((prev) =>
          prev.map((r) =>
            r.id === locObj.rider_id
              ? {
                  ...r,
                  lat: Number(locObj.lat),
                  lng: Number(locObj.lng),
                  speed_kmh: Number(locObj.speed_kmh ?? r.speed_kmh),
                  heading: Number(locObj.heading ?? r.heading),
                }
              : r
          )
        );
      }
    };

    const listeners: Array<{ name: string; fn: (e: MessageEvent) => void }> = [];
    for (const name of SSE_EVENT_NAMES) {
      const fn = (e: MessageEvent) => handleFrame(name, String(e.data));
      source.addEventListener(name, fn);
      listeners.push({ name, fn });
    }

    return () => {
      for (const { name, fn } of listeners) {
        source.removeEventListener(name, fn);
      }
      source.close();
      setSseStatus("closed");
    };
  }, [selectedOrder?.id, selectedOrder?.customerToken]);

  // Auto-Pilot moving riders loop calling real POST /api/riders/{id}/location
  useEffect(() => {
    if (!autoPilot || riders.length === 0) return;

    const timer = window.setInterval(() => {
      const currentOrders = ordersRef.current;
      const currentRiders = ridersRef.current;

      const updated: EvalRider[] = currentRiders.map((rider) => {
        const assignedOrder = currentOrders.find(
          (o) =>
            o.assigned_rider_id === rider.id &&
            o.status !== "DELIVERED" &&
            o.status !== "CANCELLED"
        );
        if (assignedOrder) {
          const targetLat =
            assignedOrder.status === "PICKED_UP"
              ? assignedOrder.dropoff_lat
              : assignedOrder.pickup_lat;
          const targetLng =
            assignedOrder.status === "PICKED_UP"
              ? assignedOrder.dropoff_lng
              : assignedOrder.pickup_lng;
          const next = stepCoord(rider.lat, rider.lng, targetLat, targetLng, 0.0009);
          return {
            ...rider,
            lat: next.lat,
            lng: next.lng,
            heading: next.heading,
            speed_kmh: 26 + Math.random() * 8,
            activeOrderId: assignedOrder.id,
          };
        }

        // Gentle city patrol drift for idle riders
        const driftAngle = ((rider.heading + (Math.random() - 0.5) * 45) + 360) % 360;
        const rad = (driftAngle * Math.PI) / 180;
        const step = 0.00045;
        return {
          ...rider,
          lat: rider.lat + Math.cos(rad) * step,
          lng: rider.lng + Math.sin(rad) * step,
          heading: driftAngle,
          speed_kmh: 18 + Math.random() * 10,
          activeOrderId: null,
        };
      });

      setRiders(updated);

      // Push real telemetry pings for active riders (and a rotating sample of idle riders)
      const busy = updated.filter((r) => Boolean(r.activeOrderId));
      const idleSample = updated.filter((r) => !r.activeOrderId).slice(0, 4);
      for (const r of [...busy, ...idleSample]) {
        void pingRiderLocation({
          riderId: r.id,
          token: r.token,
          lat: r.lat,
          lng: r.lng,
          speedKmh: Number(r.speed_kmh.toFixed(1)),
          heading: Number(r.heading.toFixed(1)),
        }).catch(() => undefined);
      }
    }, 1800);

    return () => window.clearInterval(timer);
  }, [autoPilot, riders.length]);

  const placeDemoOrder = useCallback(
    async (
      cust: EvalCustomer,
      rest: EvalRestaurant,
      orderIndex: number
    ): Promise<OrderRecord> => {
      const item = MENU_ITEMS[orderIndex % MENU_ITEMS.length];
      const dropoffLat = rest.lat + (Math.random() > 0.5 ? 1 : -1) * (0.008 + Math.random() * 0.009);
      const dropoffLng = rest.lng + (Math.random() > 0.5 ? 1 : -1) * (0.008 + Math.random() * 0.009);

      const created = await createOrder({
        customerToken: cust.token,
        restaurantId: rest.id,
        items: [item],
        dropoffLat,
        dropoffLng,
      });

      // Align kitchen pin on the map with the exact authoritative DB pickup coordinates
      setRestaurants((prev) =>
        prev.map((r) =>
          r.id === rest.id
            ? { ...r, lat: created.pickup_lat, lng: created.pickup_lng }
            : r
        )
      );

      // Trigger real HMAC-signed payment webhook (PLACED -> ACCEPTED)
      await sendSignedPaymentWebhook(created.id);

      const accepted: OrderRecord = {
        ...created,
        status: "ACCEPTED",
        payment_status: "SUCCEEDED",
        customerToken: cust.token,
        restaurantToken: rest.token,
        restaurantName: rest.name,
        label: item.name,
      };
      return accepted;
    },
    []
  );

  // One-Click Demo Mode
  const handleLaunchDemo = async () => {
    setIsSeeding(true);
    try {
      const anchor = {
        lat: DEFAULT_CENTER.lat + (Math.random() - 0.5) * 0.004,
        lng: DEFAULT_CENTER.lng + (Math.random() - 0.5) * 0.004,
      };
      const seeded = await seedEvalActors({
        riders: 10,
        restaurants: 3,
        customers: 2,
        near: anchor,
        rider_capacity: 2,
      });

      const mappedRestaurants: EvalRestaurant[] = seeded.restaurants.map((r, i) => ({
        id: r.id,
        token: r.token,
        name: KITCHEN_NAMES[i % KITCHEN_NAMES.length],
        lat: anchor.lat + (Math.random() - 0.5) * 0.009,
        lng: anchor.lng + (Math.random() - 0.5) * 0.009,
      }));

      const mappedRiders: EvalRider[] = seeded.riders.map((r) => ({
        id: r.id,
        token: r.token,
        capacity: r.capacity,
        lat: anchor.lat + (Math.random() - 0.5) * 0.011,
        lng: anchor.lng + (Math.random() - 0.5) * 0.011,
        speed_kmh: 22 + Math.random() * 8,
        heading: Math.random() * 360,
        activeOrderId: null,
      }));

      // Push initial rider positions into Redis so map & GEO match exactly
      await Promise.allSettled(
        mappedRiders.map((r) =>
          pingRiderLocation({
            riderId: r.id,
            token: r.token,
            lat: r.lat,
            lng: r.lng,
            speedKmh: Number(r.speed_kmh.toFixed(1)),
            heading: Number(r.heading.toFixed(1)),
          })
        )
      );

      setMapCenter(anchor);
      setRestaurants(mappedRestaurants);
      setRiders(mappedRiders);
      setCustomers(seeded.customers);
      setAutoPilot(true);

      const demoOrder = await placeDemoOrder(
        seeded.customers[0],
        mappedRestaurants[0],
        orders.length
      );
      setOrders((prev) => [demoOrder, ...prev]);
      setSelectedOrderId(demoOrder.id);

      showToast(
        "success",
        `Demo live! Seeded 10 riders, 3 kitchens & opened SSE stream.`
      );
    } catch (err) {
      showToast(
        "error",
        err instanceof Error
          ? `${err.message} (is Tomato Live running at ${API_BASE_URL}?)`
          : "Failed to launch demo."
      );
    } finally {
      setIsSeeding(false);
    }
  };

  const handleCreateExtraOrder = async () => {
    if (customers.length === 0 || restaurants.length === 0) return;
    setIsCreatingOrder(true);
    try {
      const cust = customers[orders.length % customers.length];
      const rest = restaurants[orders.length % restaurants.length];
      const nextOrder = await placeDemoOrder(cust, rest, orders.length);
      setOrders((prev) => [nextOrder, ...prev]);
      setSelectedOrderId(nextOrder.id);
      showToast("success", `Placed & paid "${nextOrder.label}".`);
    } catch (err) {
      showToast(
        "error",
        err instanceof Error ? err.message : "Order creation failed."
      );
    } finally {
      setIsCreatingOrder(false);
    }
  };

  const applyOrderUpdate = (updated: OrderRecord) => {
    setOrders((prev) =>
      prev.map((o) =>
        o.id === updated.id ? { ...o, ...updated } : o
      )
    );
  };

  const handleMarkReady = async (order: OrderRecord) => {
    if (!order.restaurantToken) return;
    setActionBusy(true);
    try {
      const updated = await updateOrderStatus({
        orderId: order.id,
        token: order.restaurantToken,
        status: "READY",
      });
      applyOrderUpdate(updated);
      showToast("success", "Order marked READY and queued for dispatch!");
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Failed to mark READY.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleAutoAcceptOffer = async (order: OrderRecord) => {
    setActionBusy(true);
    try {
      // Poll our seeded riders for the pending offer created by dispatch_worker
      let matchedRider: EvalRider | null = null;
      let matchedOfferId: string | null = null;

      for (let attempt = 0; attempt < 12; attempt++) {
        const checks = await Promise.allSettled(
          riders.map(async (r) => ({
            rider: r,
            res: await fetchRiderOffers(r.id, r.token),
          }))
        );
        for (const chk of checks) {
          if (chk.status === "fulfilled") {
            const found = chk.value.res.offers.find(
              (off) => off.order_id === order.id
            );
            if (found) {
              matchedRider = chk.value.rider;
              matchedOfferId = found.offer_id;
              break;
            }
          }
        }
        if (matchedRider && matchedOfferId) break;
        await new Promise((res) => window.setTimeout(res, 250));
      }

      if (!matchedRider || !matchedOfferId) {
        showToast(
          "error",
          "No pending offer held by demo riders yet (a stale rider in Redis may have received it — try launching a fresh demo)."
        );
        return;
      }

      const accepted = await acceptRiderOffer({
        riderId: matchedRider.id,
        offerId: matchedOfferId,
        token: matchedRider.token,
      });

      setOrders((prev) =>
        prev.map((o) =>
          o.id === order.id
            ? {
                ...o,
                assigned_rider_id: accepted.rider_id,
                eta_seconds: accepted.eta_seconds,
                is_batched: accepted.is_batched,
              }
            : o
        )
      );
      setRiders((prev) =>
        prev.map((r) =>
          r.id === accepted.rider_id ? { ...r, activeOrderId: order.id } : r
        )
      );
      showToast(
        "success",
        `Rider ${accepted.rider_id.slice(0, 6)} accepted offer!`
      );
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Accept offer failed.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleMarkPickedUp = async (order: OrderRecord) => {
    const rider = riders.find((r) => r.id === order.assigned_rider_id);
    if (!rider) {
      showToast("error", "Assigned rider credentials not found in session.");
      return;
    }
    setActionBusy(true);
    try {
      const updated = await updateOrderStatus({
        orderId: order.id,
        token: rider.token,
        status: "PICKED_UP",
      });
      applyOrderUpdate(updated);
      showToast("success", "Order picked up — rider heading to dropoff!");
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Failed to mark PICKED_UP.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleMarkDelivered = async (order: OrderRecord) => {
    const rider = riders.find((r) => r.id === order.assigned_rider_id);
    if (!rider) {
      showToast("error", "Assigned rider credentials not found in session.");
      return;
    }
    setActionBusy(true);
    try {
      const updated = await updateOrderStatus({
        orderId: order.id,
        token: rider.token,
        status: "DELIVERED",
      });
      applyOrderUpdate(updated);
      setRiders((prev) =>
        prev.map((r) => (r.id === rider.id ? { ...r, activeOrderId: null } : r))
      );
      showToast("success", "Order DELIVERED & rider capacity released!");
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Failed to mark DELIVERED.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleCancelOrder = async (order: OrderRecord) => {
    const token = order.customerToken || order.restaurantToken;
    if (!token) return;
    setActionBusy(true);
    try {
      const updated = await updateOrderStatus({
        orderId: order.id,
        token,
        status: "CANCELLED",
        reason: "Cancelled from Live Command Center",
      });
      applyOrderUpdate(updated);
      if (order.assigned_rider_id) {
        setRiders((prev) =>
          prev.map((r) =>
            r.id === order.assigned_rider_id ? { ...r, activeOrderId: null } : r
          )
        );
      }
      showToast("success", "Order cancelled.");
    } catch (err) {
      showToast("error", err instanceof Error ? err.message : "Cancel failed.");
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <div className="relative h-screen w-screen overflow-hidden bg-[#06070A]">
      {/* Layer 0: Drifting radial mesh ambient background */}
      <AmbientBackground />

      {/* Layer 1: Full-screen interactive dark Leaflet command map */}
      <LiveCommandMap
        center={mapCenter}
        restaurants={restaurants}
        riders={riders}
        orders={orders}
        selectedOrderId={selectedOrderId}
        onSelectOrder={setSelectedOrderId}
      />

      {/* Layer 2: Floating frosted glass HUD overlays */}
      <div className="pointer-events-none relative z-20 flex h-full w-full flex-col justify-between p-3 sm:p-4">
        <TopCommandBar
          health={health}
          invariants={invariants}
          surge={surge}
          isSeeding={isSeeding}
          onLaunchDemo={() => void handleLaunchDemo()}
        />

        <div className="flex flex-1 items-start justify-between gap-4 pt-3.5 overflow-hidden">
          <OrdersSidebar
            orders={orders}
            riders={riders}
            selectedOrderId={selectedOrderId}
            autoPilot={autoPilot}
            canCreateOrder={customers.length > 0 && restaurants.length > 0}
            isCreatingOrder={isCreatingOrder}
            collapsed={sidebarCollapsed}
            onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
            onToggleAutoPilot={() => setAutoPilot((p) => !p)}
            onSelectOrder={setSelectedOrderId}
            onCreateExtraOrder={() => void handleCreateExtraOrder()}
          />

          <OrderTrackingDrawer
            order={selectedOrder}
            rider={assignedRider}
            sseStatus={sseStatus}
            events={trackingEvents}
            actionBusy={actionBusy}
            onClose={() => setSelectedOrderId(null)}
            onMarkReady={(o) => void handleMarkReady(o)}
            onAutoAcceptOffer={(o) => void handleAutoAcceptOffer(o)}
            onMarkPickedUp={(o) => void handleMarkPickedUp(o)}
            onMarkDelivered={(o) => void handleMarkDelivered(o)}
            onCancelOrder={(o) => void handleCancelOrder(o)}
          />
        </div>
      </div>

      {/* Layer 3: Floating AI Support Concierge */}
      <SupportConcierge activeOrder={selectedOrder} />

      {/* Layer 4: Toast notification */}
      <AnimatePresence>
        {toast && (
          <motion.div
            key={toast.id}
            initial={{ opacity: 0, y: 24, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 18, scale: 0.96 }}
            className={`glass-panel pointer-events-auto fixed top-[84px] left-1/2 z-50 flex max-w-[calc(100vw-32px)] -translate-x-1/2 items-center gap-2.5 rounded-2xl px-4 py-2 text-xs font-medium shadow-2xl sm:max-w-[560px] ${
              toast.kind === "success"
                ? "border-emerald-400/35 text-emerald-100"
                : "border-rose-400/40 text-rose-100"
            }`}
          >
            {toast.kind === "success" ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            ) : (
              <AlertTriangle className="h-4 w-4 text-rose-400" />
            )}
            <span>{toast.message}</span>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
