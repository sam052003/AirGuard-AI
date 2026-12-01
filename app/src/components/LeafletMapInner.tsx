"use client";

import React, { useEffect, useRef } from "react";
import L from "leaflet";
import type { StationItem } from "@/types/api";

interface LeafletMapInnerProps {
  stations: StationItem[];
  selectedStationId: string;
  onSelectStation: (stationId: string) => void;
}

const TAICHUNG_CENTER: [number, number] = [24.165, 120.645];

export default function LeafletMapInner({
  stations,
  selectedStationId,
  onSelectStation,
}: LeafletMapInnerProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const markersLayerRef = useRef<L.LayerGroup | null>(null);

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;

    const map = L.map(containerRef.current, {
      center: TAICHUNG_CENTER,
      zoom: 11,
      scrollWheelZoom: false,
    });

    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      maxZoom: 17,
    }).addTo(map);

    markersLayerRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    return () => {
      map.remove();
      mapRef.current = null;
      markersLayerRef.current = null;
    };
  }, []);

  useEffect(() => {
    const layer = markersLayerRef.current;
    const map = mapRef.current;
    if (!layer || !map) return;

    layer.clearLayers();
    const mapped = stations.filter((s) => s.map_coordinates !== null);

    for (const st of mapped) {
      const coords = st.map_coordinates!;
      const isSelected = st.station_id === selectedStationId;

      const marker = L.circleMarker([coords.lat, coords.lng], {
        radius: isSelected ? 10 : 7,
        color: isSelected ? "#0f172a" : "#0284c7",
        weight: isSelected ? 3 : 2,
        fillColor: isSelected ? "#0ea5e9" : "#ffffff",
        fillOpacity: 0.95,
      });

      marker.bindTooltip(`${st.station_name} (${st.station_id})`, {
        direction: "top",
        offset: [0, -8],
      });

      marker.on("click", () => {
        onSelectStation(st.station_id);
      });

      marker.addTo(layer);

      if (isSelected) {
        map.panTo([coords.lat, coords.lng], { animate: true, duration: 0.35 });
      }
    }
  }, [stations, selectedStationId, onSelectStation]);

  return (
    <div
      ref={containerRef}
      aria-label="臺中市官方空品測站互動地圖"
      className="h-[300px] w-full rounded-xl border border-slate-200 bg-slate-100 sm:h-[340px]"
    />
  );
}
