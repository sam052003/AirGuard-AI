"use client";

import React, { useMemo, useState } from "react";
import dynamic from "next/dynamic";
import { MapPin, Search, AlertCircle } from "lucide-react";
import type { StationItem } from "@/types/api";

const LeafletMapInner = dynamic(() => import("./LeafletMapInner"), {
  ssr: false,
  loading: () => (
    <div className="flex h-[300px] w-full items-center justify-center rounded-xl border border-slate-200 bg-slate-100 text-xs text-slate-500 sm:h-[340px]">
      載入臺中官方測站地圖中…
    </div>
  ),
});

interface TaichungStationMapProps {
  stations: StationItem[];
  selectedStationId: string;
  loading: boolean;
  error: string | null;
  onSelectStation: (stationId: string) => void;
}

export function TaichungStationMap({
  stations,
  selectedStationId,
  loading,
  error,
  onSelectStation,
}: TaichungStationMapProps) {
  const [search, setSearch] = useState("");

  const filteredStations = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return stations;
    return stations.filter(
      (s) =>
        s.station_name.toLowerCase().includes(q) ||
        s.station_id.toLowerCase().includes(q) ||
        (s.township || "").toLowerCase().includes(q),
    );
  }, [stations, search]);

  const missingCoordCount = stations.filter((s) => s.map_coordinates === null).length;

  return (
    <section
      aria-labelledby="station-map-heading"
      className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h2 id="station-map-heading" className="text-base font-semibold text-slate-900">
            臺中市官方監測站（AQX_P_07）
          </h2>
          <p className="mt-0.5 text-xs text-slate-500">
            圖釘僅標示環境部測站位置（TWD97 地理座標），不代表道路級污染熱點或低污染導航路線。
          </p>
        </div>
        <span className="text-xs font-medium text-slate-500">
          共 {stations.length} 站（已定位 {stations.length - missingCoordCount} 站）
        </span>
      </div>

      {error && (
        <div
          role="alert"
          className="mt-4 flex items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-800"
        >
          <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      <div className="mt-4 grid grid-cols-1 gap-5 lg:grid-cols-12">
        <div className="lg:col-span-7">
          {loading ? (
            <div className="h-[300px] animate-pulse rounded-xl bg-slate-100 sm:h-[340px]" />
          ) : (
            <LeafletMapInner
              stations={stations}
              selectedStationId={selectedStationId}
              onSelectStation={onSelectStation}
            />
          )}
          <p className="mt-2 text-[11px] text-slate-500">
            底圖授權：&copy; OpenStreetMap contributors · 座標系：TWD97（GRS80，與 WGS84 水平差異 &lt;1m）。
            {missingCoordCount > 0 && " 部分測站缺少座標，不於地圖捏造圖釘，請由右側列表選取。"}
          </p>
        </div>

        <div className="flex flex-col lg:col-span-5">
          <div className="relative">
            <Search
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
              aria-hidden="true"
            />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜尋站名、行政區或代碼（如：西屯、32）"
              aria-label="搜尋官方測站"
              className="w-full rounded-xl border border-slate-200 bg-slate-50 py-2 pl-9 pr-3 text-sm text-slate-800 placeholder:text-slate-400 focus:border-sky-500 focus:bg-white focus:outline-none focus:ring-2 focus:ring-sky-100"
            />
          </div>

          <ul
            aria-label="官方測站列表"
            className="mt-3 grid max-h-[285px] grid-cols-1 gap-2 overflow-y-auto pr-1 sm:grid-cols-2 lg:grid-cols-1"
          >
            {filteredStations.length === 0 && !loading && (
              <li className="rounded-xl border border-dashed border-slate-200 p-4 text-center text-xs text-slate-500">
                找不到符合「{search}」的官方測站。
              </li>
            )}
            {filteredStations.map((st) => {
              const selected = st.station_id === selectedStationId;
              const hasCoords = st.map_coordinates !== null;
              return (
                <li key={st.station_id}>
                  <button
                    type="button"
                    data-testid={`station-btn-${st.station_id}`}
                    aria-pressed={selected}
                    onClick={() => onSelectStation(st.station_id)}
                    className={`flex w-full items-center justify-between rounded-xl border px-3.5 py-2.5 text-left transition ${
                      selected
                        ? "border-sky-500 bg-sky-50/70 ring-1 ring-sky-200"
                        : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50"
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold text-slate-900">{st.station_name}</span>
                        <span className="tabular-nums rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium text-slate-600">
                          ID {st.station_id}
                        </span>
                        {st.site_type && (
                          <span className="text-[11px] text-slate-500">{st.site_type}</span>
                        )}
                      </div>
                      <p className="mt-0.5 truncate text-xs text-slate-500">
                        {st.county}
                        {st.township ? ` · ${st.township}` : ""}
                        {hasCoords
                          ? ` · ${st.map_coordinates!.lat.toFixed(4)}, ${st.map_coordinates!.lng.toFixed(4)}`
                          : " · 座標缺失（僅列表選取）"}
                      </p>
                    </div>
                    <MapPin
                      className={`h-4 w-4 shrink-0 ${
                        selected
                          ? "text-sky-600"
                          : hasCoords
                            ? "text-slate-400"
                            : "text-amber-500"
                      }`}
                      aria-hidden="true"
                    />
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      </div>
    </section>
  );
}
