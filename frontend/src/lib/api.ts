import type {
  HealthResponse,
  InvariantsResponse,
  OrderRecord,
  OrderStatus,
  RiderOfferItem,
  SupportAskResponse,
  SurgeResponse,
} from "../types";
import { randomId, signWebhookPayload } from "./crypto";

export const API_BASE_URL = (
  import.meta.env.VITE_API_URL || "http://localhost:8000"
).replace(/\/$/, "");

export const WEBHOOK_SECRET =
  import.meta.env.VITE_PAYMENT_WEBHOOK_SECRET || "whsec_aiopen_r2_test";

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, options);
  const text = await response.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }

  if (!response.ok) {
    const errBody = parsed as { error?: { code?: string; message?: string } } | null;
    throw new ApiError(
      response.status,
      errBody?.error?.code || "REQUEST_FAILED",
      errBody?.error?.message || `HTTP ${response.status} on ${path}`
    );
  }

  return parsed as T;
}

export async function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/health");
}

export async function fetchInvariants(): Promise<InvariantsResponse> {
  return requestJson<InvariantsResponse>("/api/admin/invariants");
}

export async function fetchSurge(lat: number, lng: number): Promise<SurgeResponse> {
  return requestJson<SurgeResponse>(
    `/api/dispatch/surge?lat=${encodeURIComponent(lat)}&lng=${encodeURIComponent(lng)}`
  );
}

export interface EvalActorsResponse {
  riders: Array<{ id: string; token: string; capacity: number }>;
  restaurants: Array<{ id: string; token: string }>;
  customers: Array<{ id: string; token: string }>;
}

export async function seedEvalActors(params: {
  riders: number;
  restaurants: number;
  customers: number;
  near: { lat: number; lng: number };
  rider_capacity: number;
}): Promise<EvalActorsResponse> {
  return requestJson<EvalActorsResponse>("/api/eval/actors", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
}

export async function createOrder(params: {
  customerToken: string;
  restaurantId: string;
  items: Array<{ name: string; price: number; quantity: number }>;
  dropoffLat: number;
  dropoffLng: number;
  idempotencyKey?: string;
}): Promise<OrderRecord> {
  return requestJson<OrderRecord>("/api/orders", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${params.customerToken}`,
      "Idempotency-Key": params.idempotencyKey || randomId("demo_idem"),
    },
    body: JSON.stringify({
      restaurant_id: params.restaurantId,
      items: params.items,
      dropoff_lat: params.dropoffLat,
      dropoff_lng: params.dropoffLng,
    }),
  });
}

export async function sendSignedPaymentWebhook(
  orderId: string
): Promise<{ status: string; order_status?: string }> {
  const rawBody = JSON.stringify({
    id: randomId("demo_evt"),
    type: "payment.succeeded",
    data: { object: { order_id: orderId } },
  });
  const signature = await signWebhookPayload(rawBody, WEBHOOK_SECRET);
  return requestJson<{ status: string; order_status?: string }>(
    "/api/payments/webhook",
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Signature": signature,
      },
      body: rawBody,
    }
  );
}

export async function updateOrderStatus(params: {
  orderId: string;
  token: string;
  status: OrderStatus;
  reason?: string;
}): Promise<OrderRecord> {
  return requestJson<OrderRecord>(`/api/orders/${params.orderId}/status`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${params.token}`,
    },
    body: JSON.stringify({
      status: params.status,
      ...(params.reason ? { reason: params.reason } : {}),
    }),
  });
}

export async function pingRiderLocation(params: {
  riderId: string;
  token: string;
  lat: number;
  lng: number;
  speedKmh: number;
  heading: number;
}): Promise<{ active_orders_notified: number }> {
  return requestJson<{ active_orders_notified: number }>(
    `/api/riders/${params.riderId}/location`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${params.token}`,
      },
      body: JSON.stringify({
        lat: params.lat,
        lng: params.lng,
        speed_kmh: params.speedKmh,
        heading: params.heading,
      }),
    }
  );
}

export async function fetchRiderOffers(
  riderId: string,
  token: string
): Promise<{ offers: RiderOfferItem[] }> {
  return requestJson<{ offers: RiderOfferItem[] }>(
    `/api/riders/${riderId}/offers`,
    {
      headers: { Authorization: `Bearer ${token}` },
    }
  );
}

export async function acceptRiderOffer(params: {
  riderId: string;
  offerId: string;
  token: string;
}): Promise<{
  status: string;
  order_id: string;
  rider_id: string;
  eta_seconds: number | null;
  is_batched: boolean;
}> {
  return requestJson(
    `/api/riders/${params.riderId}/offers/${params.offerId}/accept`,
    {
      method: "POST",
      headers: { Authorization: `Bearer ${params.token}` },
    }
  );
}

export async function askSupportConcierge(params: {
  orderId: string;
  question: string;
  token: string;
}): Promise<SupportAskResponse> {
  return requestJson<SupportAskResponse>("/api/support/ask", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${params.token}`,
    },
    body: JSON.stringify({
      order_id: params.orderId,
      question: params.question,
    }),
  });
}

export function buildOrderTrackUrl(orderId: string, token: string): string {
  return `${API_BASE_URL}/api/orders/${encodeURIComponent(orderId)}/track?token=${encodeURIComponent(token)}`;
}
