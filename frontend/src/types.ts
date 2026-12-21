export type OrderStatus =
  | "PLACED"
  | "ACCEPTED"
  | "READY"
  | "PICKED_UP"
  | "DELIVERED"
  | "CANCELLED";

export type PaymentStatus = "PENDING" | "SUCCEEDED" | "FAILED";

export type DelayReason =
  | "ON_TRACK"
  | "PAYMENT_PENDING"
  | "RESTAURANT_SLOW"
  | "NO_RIDER_AVAILABLE"
  | "OFFER_TIMEOUTS"
  | "RIDER_FAR"
  | "DELIVERED"
  | "CANCELLED";

export interface GeoPoint {
  lat: number;
  lng: number;
}

export interface EvalRider {
  id: string;
  token: string;
  capacity: number;
  lat: number;
  lng: number;
  speed_kmh: number;
  heading: number;
  activeOrderId: string | null;
}

export interface EvalRestaurant {
  id: string;
  token: string;
  name: string;
  lat: number;
  lng: number;
}

export interface EvalCustomer {
  id: string;
  token: string;
}

export interface OrderRecord {
  id: string;
  customer_id: string;
  restaurant_id: string;
  assigned_rider_id: string | null;
  status: OrderStatus;
  total: number;
  items: Array<{ name?: string; price?: number; quantity?: number }>;
  pickup_lat: number;
  pickup_lng: number;
  dropoff_lat: number;
  dropoff_lng: number;
  payment_status: PaymentStatus;
  eta_seconds: number | null;
  is_batched: boolean;
  ready_at: string | null;
  picked_up_at: string | null;
  delivered_at: string | null;
  created_at: string;
  updated_at: string;
  // Client-side metadata so demo controls can sign transitions seamlessly
  customerToken?: string;
  restaurantToken?: string;
  restaurantName?: string;
  label?: string;
}

export interface TrackingEvent {
  id: string;
  event: string;
  timestamp: string;
  summary: string;
  payload: Record<string, unknown>;
}

export interface InvariantsResponse {
  healthy: boolean;
  checks: {
    double_assigned_orders: number;
    over_capacity_riders: number;
    unpaid_accepted_orders: number;
    stuck_expired_offers: number;
  };
  checked_at: string;
}

export interface SurgeResponse {
  bucket: string;
  demand: number;
  supply: number;
  surge_multiplier: number;
}

export interface HealthResponse {
  status: string;
  checks: Record<string, string>;
  checked_at: string;
}

export interface SupportAskResponse {
  answer: string;
  order_status: string;
  delay_reason: DelayReason;
  delay_minutes: number;
  eta_seconds: number | null;
  tools_called: string[];
  grounded: boolean;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  timestamp: string;
  meta?: SupportAskResponse;
  isError?: boolean;
}

export interface RiderOfferItem {
  offer_id: string;
  order_id: string;
}
