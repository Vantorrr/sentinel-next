import type { Metadata, Viewport } from "next";
import "@fontsource-variable/inter";
import "@fontsource-variable/manrope";
import "./globals.css";
import "./console.css";
import "./onboarding.css";

import { WsProvider } from "@/components/providers/WsProvider";
import { ToastProvider } from "@/components/providers/ToastProvider";
import LoginGate from "@/components/LoginGate";
import { PwaRegistration } from "@/components/PwaRegistration";
import { InstallPrompt } from "@/components/InstallPrompt";

export const metadata: Metadata = {
  title: "Sentinel · Контроль сервиса",
  description: "Видеонаблюдение и контроль стандартов сети салонов",
  manifest: "/manifest.json",
  appleWebApp: {
    capable: true,
    statusBarStyle: "black-translucent",
    title: "Sentinel",
  },
};

export const viewport: Viewport = {
  themeColor: "#f6f7fb",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ru">
      <head>
        <link rel="apple-touch-icon" href="/icon-192.png" />
      </head>
      <body>
        <PwaRegistration />
        <LoginGate>
          <WsProvider>
            <ToastProvider />
            {children}
            <InstallPrompt />
          </WsProvider>
        </LoginGate>
      </body>
    </html>
  );
}
