import React, { useEffect, useRef } from "react";
import L from "leaflet";
import type { EvalRestaurant, EvalRider, OrderRecord } from "../types";

interface LiveCommandMapProps {
  center: { lat: number; lng: number };
  restaurants: EvalRestaurant[];
  riders: EvalRider[];
  orders: OrderRecord[];
  selectedOrderId: string | null;
  onSelectOrder: (orderId: string) => void;
}

function createRestaurantIcon(name: string): L.DivIcon {
  return L.divIcon({
    className: "tomato-restaurant-marker",
    iconSize: [30, 30],
    iconAnchor: [15, 15],
    html: `
      <div style="position:relative;width:30px;height:30px;display:flex;align-items:center;justify-content:center;" title="${name}">
        <div style="position:absolute;inset:0;border-radius:10px;background:rgba(124,58,237,0.3);filter:blur(6px);"></div>
        <div style="position:relative;width:24px;height:24px;border-radius:9px;background:linear-gradient(135deg,#7C3AED,#EC4899);border:1.5px solid rgba(255,255,255,0.6);display:flex;align-items:center;justify-content:center;box-shadow:0 4px 16px rgba(124,58,237,0.6);">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 2v7c0 1.1.9 2 2 2h4a2 2 0 0 0 2-2V2"/><path d="M7 2v20"/><path d="M21 15V2a5 5 0 0 0-5 5v6c0 1.1.9 2 2 2h3Zm0 0v7"/>
          </svg>
        </div>
      </div>
    `,
  });
}

function createDropoffIcon(isSelected: boolean): L.DivIcon {
  const ring = isSelected ? "rgba(6,182,212,0.55)" : "rgba(6,182,212,0.28)";
  return L.divIcon({
    className: "tomato-dropoff-marker",
    iconSize: [28, 28],
    iconAnchor: [14, 14],
    html: `
      <div style="position:relative;width:28px;height:28px;display:flex;align-items:center;justify-content:center;">
        <span style="position:absolute;inset:0;border-radius:9999px;background:${ring};animation:marker-pulse 2.2s ease-out infinite;"></span>
        <div style="position:relative;width:14px;height:14px;border-radius:9999px;background:#06B6D4;border:2px solid #FFFFFF;box-shadow:0 0 18px #06B6D4;"></div>
      </div>
    `,
  });
}

function createRiderIcon(rider: EvalRider): L.DivIcon {
  const busy = Boolean(rider.activeOrderId);
  const coreColor = busy ? "#FF4B2B" : "#06B6D4";
  const glowColor = busy ? "rgba(255,75,43,0.5)" : "rgba(6,182,212,0.45)";
  const heading = Number.isFinite(rider.heading) ? rider.heading : 0;

  return L.divIcon({
    className: "tomato-rider-marker",
    iconSize: [34, 34],
    iconAnchor: [17, 17],
    html: `
      <div style="position:relative;width:34px;height:34px;display:flex;align-items:center;justify-content:center;">
        <span style="position:absolute;width:22px;height:22px;border-radius:9999px;background:${glowColor};animation:marker-pulse ${busy ? "1.6s" : "2.6s"} ease-out infinite;"></span>
        <div style="position:relative;width:24px;height:24px;border-radius:9999px;background:rgba(8,10,16,0.92);border:1.8px solid ${coreColor};box-shadow:0 0 16px ${glowColor};display:flex;align-items:center;justify-content:center;transform:rotate(${heading}deg);transition:transform 0.35s ease;">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="${coreColor}" stroke="${coreColor}" stroke-width="1">
            <polygon points="12 2 19 21 12 17 5 21 12 2"/>
          </svg>
        </div>
      </div>
    `,
  });
}

export const LiveCommandMap: React.FC<LiveCommandMapProps> = ({
  center,
  restaurants,
  riders,
  orders,
  selectedOrderId,
  onSelectOrder,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerGroupRef = useRef<L.LayerGroup | null>(null);
  const lastCenterRef = useRef<string>("");

  // Initialize Leaflet map once
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;

    const map = L.map(containerRef.current, {
      center: [center.lat, center.lng],
      zoom: 14,
      zoomControl: false,
      attributionControl: true,
    });

    L.tileLayer(
      "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      {
        attribution:
          '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        maxZoom: 19,
      }
    ).addTo(map);

    L.control.zoom({ position: "bottomleft" }).addTo(map);
    const layerGroup = L.layerGroup().addTo(map);

    mapRef.current = map;
    layerGroupRef.current = layerGroup;

    return () => {
      map.remove();
      mapRef.current = null;
      layerGroupRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Fly smoothly when center shifts meaningfully
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    const key = `${center.lat.toFixed(4)}:${center.lng.toFixed(4)}`;
    if (lastCenterRef.current === key) return;
    lastCenterRef.current = key;
    map.flyTo([center.lat, center.lng], Math.max(map.getZoom(), 14), {
      duration: 1.1,
    });
  }, [center.lat, center.lng]);

  // Redraw restaurants, routes, dropoffs, and pulsing rider markers
  useEffect(() => {
    const group = layerGroupRef.current;
    if (!group) return;
    group.clearLayers();

    const riderById = new Map<string, EvalRider>();
    for (const rider of riders) {
      riderById.set(rider.id, rider);
    }

    // Active delivery routes & dropoff beacons
    for (const order of orders) {
      if (order.status === "CANCELLED" || order.status === "DELIVERED") {
        continue;
      }
      const isSelected = order.id === selectedOrderId;

      // Pickup -> Dropoff route (cyan animated flow)
      L.polyline(
        [
          [order.pickup_lat, order.pickup_lng],
          [order.dropoff_lat, order.dropoff_lng],
        ],
        {
          color: "#06B6D4",
          weight: isSelected ? 3.5 : 2,
          opacity: isSelected ? 0.92 : 0.42,
          className: "route-animated",
        }
      ).addTo(group);

      // Rider -> Pickup (or Rider -> Dropoff if PICKED_UP) leg in crimson
      if (order.assigned_rider_id) {
        const rider = riderById.get(order.assigned_rider_id);
        if (rider) {
          const target: [number, number] =
            order.status === "PICKED_UP"
              ? [order.dropoff_lat, order.dropoff_lng]
              : [order.pickup_lat, order.pickup_lng];
          L.polyline(
            [
              [rider.lat, rider.lng],
              target,
            ],
            {
              color: "#FF4B2B",
              weight: isSelected ? 3.5 : 2.2,
              opacity: isSelected ? 0.95 : 0.55,
              className: "route-animated",
            }
          ).addTo(group);
        }
      }

      const dropoffMarker = L.marker([order.dropoff_lat, order.dropoff_lng], {
        icon: createDropoffIcon(isSelected),
      });
      dropoffMarker.bindTooltip(
        `<div style="font-family:Inter,sans-serif;">
          <div style="font-weight:600;color:#67E8F9;">${order.label || `Order ${order.id.slice(0, 6)}`}</div>
          <div style="color:rgba(255,255,255,0.65);">${order.status} • $${order.total.toFixed(2)}</div>
        </div>`,
        { className: "tomato-tooltip", direction: "top", offset: [0, -10] }
      );
      dropoffMarker.on("click", () => onSelectOrder(order.id));
      dropoffMarker.addTo(group);
    }

    // Restaurant pins
    for (const rest of restaurants) {
      const marker = L.marker([rest.lat, rest.lng], {
        icon: createRestaurantIcon(rest.name),
      });
      marker.bindTooltip(
        `<div style="font-weight:600;color:#E9D5FF;">${rest.name}</div>`,
        { className: "tomato-tooltip", direction: "top", offset: [0, -12] }
      );
      marker.addTo(group);
    }

    // Moving rider markers with rotating directional heading arrow
    for (const rider of riders) {
      const marker = L.marker([rider.lat, rider.lng], {
        icon: createRiderIcon(rider),
        zIndexOffset: rider.activeOrderId ? 600 : 300,
      });
      marker.bindTooltip(
        `<div style="font-family:'JetBrains Mono',monospace;">
          <div style="font-weight:600;color:${rider.activeOrderId ? "#FF7B63" : "#67E8F9"};">
            Rider ${rider.id.slice(0, 6)} • ${rider.activeOrderId ? "ON TRIP" : "IDLE"}
          </div>
          <div style="color:rgba(255,255,255,0.65);">
            ${rider.speed_kmh.toFixed(1)} km/h • ${Math.round(rider.heading)}°
          </div>
        </div>`,
        { className: "tomato-tooltip", direction: "top", offset: [0, -14] }
      );
      marker.addTo(group);
    }
  }, [restaurants, riders, orders, selectedOrderId, onSelectOrder]);

  return (
    <div
      ref={containerRef}
      className="fixed inset-0 z-[1] h-full w-full"
      aria-label="Tomato Live interactive dark dispatch map"
    />
  );
};
