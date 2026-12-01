export function formatTaipeiDateTime(iso: string | null | undefined): string {
  if (!iso) return "未知（null）";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "格式無效";
  try {
    const parts = new Intl.DateTimeFormat("zh-TW", {
      timeZone: "Asia/Taipei",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(d);
    const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
    return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")} TST`;
  } catch {
    return iso;
  }
}

export function formatTaipeiHour(iso: string | null | undefined): string {
  if (!iso) return "--:--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--:--";
  try {
    const parts = new Intl.DateTimeFormat("zh-TW", {
      timeZone: "Asia/Taipei",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(d);
    const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
    return `${get("hour")}:${get("minute")}`;
  } catch {
    return iso.slice(11, 16);
  }
}

export interface AqiVisualStyle {
  label: string;
  badgeClass: string;
  ringClass: string;
}

export function getAqiVisualStyle(level: string | null | undefined): AqiVisualStyle {
  switch (level) {
    case "good":
      return {
        label: "良好（0–50）",
        badgeClass: "bg-emerald-50 text-emerald-800 border-emerald-300",
        ringClass: "border-emerald-500",
      };
    case "moderate":
      return {
        label: "普通（51–100）",
        badgeClass: "bg-amber-50 text-amber-900 border-amber-300",
        ringClass: "border-amber-500",
      };
    case "unhealthy_for_sensitive":
      return {
        label: "對敏感族群不健康（101–150）",
        badgeClass: "bg-orange-50 text-orange-900 border-orange-300",
        ringClass: "border-orange-500",
      };
    case "unhealthy":
      return {
        label: "對所有族群不健康（151–200）",
        badgeClass: "bg-rose-50 text-rose-900 border-rose-300",
        ringClass: "border-rose-500",
      };
    case "very_unhealthy":
      return {
        label: "非常不健康（201–300）",
        badgeClass: "bg-purple-50 text-purple-900 border-purple-300",
        ringClass: "border-purple-600",
      };
    case "hazardous":
      return {
        label: "危害（301–500）",
        badgeClass: "bg-red-100 text-red-950 border-red-400",
        ringClass: "border-red-800",
      };
    default:
      return {
        label: "未知等級",
        badgeClass: "bg-slate-100 text-slate-700 border-slate-300",
        ringClass: "border-slate-400",
      };
  }
}

export function getFreshnessBadge(freshness: string | null | undefined, isCached?: boolean): {
  label: string;
  className: string;
} {
  if (isCached || freshness === "cached_historical") {
    return {
      label: "歷史快取（非即時）",
      className: "bg-rose-50 text-rose-800 border-rose-300",
    };
  }
  if (freshness === "stale") {
    return {
      label: "資料過期（>3h，不可作即時指引）",
      className: "bg-rose-50 text-rose-800 border-rose-300",
    };
  }
  if (freshness === "unknown_publication_time") {
    return {
      label: "發布時間未知（部分可用）",
      className: "bg-amber-50 text-amber-900 border-amber-300",
    };
  }
  if (freshness === "current") {
    return {
      label: "時效有效（≤3h）",
      className: "bg-teal-50 text-teal-800 border-teal-300",
    };
  }
  return {
    label: "時效未知",
    className: "bg-slate-100 text-slate-700 border-slate-300",
  };
}
