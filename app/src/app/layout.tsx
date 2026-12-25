import type { Metadata } from "next";
import "leaflet/dist/leaflet.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "AirGuard AI｜臺中空氣品質 AI 決策助手",
  description:
    "以任務為中心的受控 Domain Agent：整合環境部官方 AQI、逐時 PM2.5 歷史、W3 1/3/6h 短期預測與官方活動指引。",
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
