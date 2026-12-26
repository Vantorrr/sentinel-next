"use client";

import { useEffect } from "react";
import { connectEventStream, disconnectEventStream } from "@/lib/ws";

export function WsProvider({ children }: { children: React.ReactNode }) {
  useEffect(() => {
    if (!localStorage.getItem("sentinel_token")) return;
    connectEventStream();
    return () => disconnectEventStream();
  }, []);

  return <>{children}</>;
}
