"use client";

import React, { useEffect, useRef, useState } from "react";
import { BarChart3, Map, Sparkles } from "lucide-react";

export type WorkspaceTab = "agent" | "map" | "evidence";

export interface WorkspaceTabDefinition {
  id: WorkspaceTab;
  label: string;
  shortLabel: string;
  description: string;
  icon: React.ComponentType<{ className?: string; "aria-hidden"?: boolean }>;
}

export const WORKSPACE_TABS: readonly WorkspaceTabDefinition[] = [
  {
    id: "agent",
    label: "AI 決策",
    shortLabel: "AI 決策",
    description: "任務入口與受控建議",
    icon: Sparkles,
  },
  {
    id: "map",
    label: "空品地圖",
    shortLabel: "空品地圖",
    description: "臺中六站互動地圖",
    icon: Map,
  },
  {
    id: "evidence",
    label: "分析依據",
    shortLabel: "分析依據",
    description: "AQI、趨勢、預測與暴露",
    icon: BarChart3,
  },
] as const;

export function getTabButtonId(tab: WorkspaceTab, variant: "desktop" | "mobile"): string {
  return `${variant}-tab-${tab}`;
}

export function parseTabFromHash(hash: string): WorkspaceTab | null {
  const normalized = hash.replace(/^#/, "").trim().toLowerCase();
  if (normalized === "agent" || normalized === "map" || normalized === "evidence") {
    return normalized;
  }
  return null;
}

/**
 * SSR-safe 媒體查詢 Hook：區分桌機（>= 768px，對應 Tailwind `md:`）與行動版，
 * 讓 `tabpanel` 的 `aria-labelledby` 精確指向當前可見的分頁按鈕 ID。
 */
export function useIsDesktopViewport(): boolean {
  const [isDesktop, setIsDesktop] = useState<boolean>(true);

  useEffect(() => {
    if (typeof window === "undefined") return;
    if (typeof window.matchMedia === "function") {
      const mql = window.matchMedia("(min-width: 768px)");
      setIsDesktop(mql.matches);
      const onChange = (event: MediaQueryListEvent) => {
        setIsDesktop(event.matches);
      };
      if (typeof mql.addEventListener === "function") {
        mql.addEventListener("change", onChange);
        return () => mql.removeEventListener("change", onChange);
      }
      if (typeof mql.addListener === "function") {
        mql.addListener(onChange);
        return () => mql.removeListener(onChange);
      }
      return;
    }
    setIsDesktop(window.innerWidth >= 768);
  }, []);

  return isDesktop;
}

interface TabListProps {
  activeTab: WorkspaceTab;
  onTabChange: (tab: WorkspaceTab) => void;
  isDesktop?: boolean;
}

function handleTabKeyDown(
  e: React.KeyboardEvent<HTMLButtonElement>,
  currentIndex: number,
  onTabChange: (tab: WorkspaceTab) => void,
  buttonRefs: React.MutableRefObject<Array<HTMLButtonElement | null>>,
) {
  let nextIndex: number | null = null;
  if (e.key === "ArrowRight") {
    nextIndex = (currentIndex + 1) % WORKSPACE_TABS.length;
  } else if (e.key === "ArrowLeft") {
    nextIndex = (currentIndex - 1 + WORKSPACE_TABS.length) % WORKSPACE_TABS.length;
  } else if (e.key === "Home") {
    nextIndex = 0;
  } else if (e.key === "End") {
    nextIndex = WORKSPACE_TABS.length - 1;
  }
  if (nextIndex !== null) {
    e.preventDefault();
    const nextTab = WORKSPACE_TABS[nextIndex];
    onTabChange(nextTab.id);
    buttonRefs.current[nextIndex]?.focus();
  }
}

export function DesktopTabList({ activeTab, onTabChange, isDesktop = true }: TabListProps) {
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const isHidden = !isDesktop;

  return (
    <div
      role="tablist"
      aria-label="主要功能分頁"
      aria-hidden={isHidden || undefined}
      hidden={isHidden}
      data-testid="desktop-tablist"
      className={
        isHidden
          ? "hidden"
          : "hidden items-center gap-1 rounded-xl border border-slate-200 bg-slate-100/90 p-1 md:inline-flex"
      }
    >
      {WORKSPACE_TABS.map((tab, idx) => {
        const Icon = tab.icon;
        const selected = tab.id === activeTab;
        return (
          <button
            key={tab.id}
            ref={(el) => {
              buttonRefs.current[idx] = el;
            }}
            id={getTabButtonId(tab.id, "desktop")}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={`tabpanel-${tab.id}`}
            tabIndex={isHidden ? -1 : selected ? 0 : -1}
            data-testid={`nav-tab-${tab.id}`}
            onClick={() => onTabChange(tab.id)}
            onKeyDown={(e) => handleTabKeyDown(e, idx, onTabChange, buttonRefs)}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:ring-offset-1 ${
              selected
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:bg-white/60 hover:text-slate-900"
            }`}
          >
            <Icon
              className={`h-3.5 w-3.5 ${selected ? "text-indigo-600" : "text-slate-500"}`}
              aria-hidden={true}
            />
            <span>{tab.label}</span>
          </button>
        );
      })}
    </div>
  );
}

export function MobileBottomNav({ activeTab, onTabChange, isDesktop = false }: TabListProps) {
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const isHidden = isDesktop;

  return (
    <nav
      aria-label="行動版主要功能分頁"
      aria-hidden={isHidden || undefined}
      hidden={isHidden}
      data-testid="mobile-bottom-nav"
      className={
        isHidden
          ? "hidden"
          : "fixed inset-x-0 bottom-0 z-30 border-t border-slate-200 bg-white/95 pb-[env(safe-area-inset-bottom)] backdrop-blur md:hidden"
      }
    >
      <div role="tablist" aria-label="行動版功能分頁" className="mx-auto grid max-w-md grid-cols-3">
        {WORKSPACE_TABS.map((tab, idx) => {
          const Icon = tab.icon;
          const selected = tab.id === activeTab;
          return (
            <button
              key={tab.id}
              ref={(el) => {
                buttonRefs.current[idx] = el;
              }}
              id={getTabButtonId(tab.id, "mobile")}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={`tabpanel-${tab.id}`}
              tabIndex={isHidden ? -1 : selected ? 0 : -1}
              data-testid={`mobile-nav-tab-${tab.id}`}
              onClick={() => onTabChange(tab.id)}
              onKeyDown={(e) => handleTabKeyDown(e, idx, onTabChange, buttonRefs)}
              className={`flex min-h-[58px] flex-col items-center justify-center gap-1 px-2 py-2 text-[11px] font-semibold transition focus:outline-none focus:ring-2 focus:ring-inset focus:ring-indigo-500 ${
                selected ? "text-indigo-700" : "text-slate-500 hover:text-slate-900"
              }`}
            >
              <span
                className={`flex h-7 w-11 items-center justify-center rounded-full transition ${
                  selected ? "bg-indigo-50 text-indigo-700" : "text-slate-500"
                }`}
              >
                <Icon className="h-4 w-4" aria-hidden={true} />
              </span>
              <span>{tab.shortLabel}</span>
            </button>
          );
        })}
      </div>
    </nav>
  );
}
