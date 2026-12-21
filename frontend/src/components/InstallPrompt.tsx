"use client";

import { useEffect, useState } from "react";
import { Download, Share } from "lucide-react";

interface BeforeInstallPromptEvent extends Event {
  prompt(): Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

// Install from the menu, without a banner covering live controls.
export function InstallPrompt() {
  const [prompt, setPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  useEffect(() => {
    const offer = (event: Event) => {
      event.preventDefault();
      setPrompt(event as BeforeInstallPromptEvent);
    };
    const installed = () => setPrompt(null);
    window.addEventListener("beforeinstallprompt", offer);
    window.addEventListener("appinstalled", installed);
    return () => {
      window.removeEventListener("beforeinstallprompt", offer);
      window.removeEventListener("appinstalled", installed);
    };
  }, []);

  if (prompt) {
    return (
      <button
        className="installApp"
        onClick={async () => {
          setPrompt(null);
          await prompt.prompt().catch(() => undefined);
        }}
      >
        <Download size={18} />
        Установить Sentinel
      </button>
    );
  }
  return (
    <details className="iosInstall">
      <summary>
        <Share size={18} /> На экран «Домой»
      </summary>
      <p>
        Откройте кабинет в Safari. Нажмите «Поделиться» → «На экран Домой». Включите «Открыть как
        веб-приложение» и нажмите «Добавить».
      </p>
    </details>
  );
}
