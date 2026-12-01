import type { Metadata } from "next";
import "leaflet/dist/leaflet.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "AirGuard AI｜臺中空氣品質預測與戶外活動決策儀表板",
  description:
    "整合環境部官方 AQI、逐時 PM2.5 歷史、W3 1/3/6h 短期預測、官方活動指引與測站尺度濃度×時長估算。",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-Hant-TW">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
