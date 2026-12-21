"use client";
import { useState, useEffect } from "react";
import { Bell } from "lucide-react";
import { req, errorMessage } from "@/lib/api";
import toast from "react-hot-toast";

export function BrowserPush() {
  const [key, setKey] = useState(""),
    [enabled, setEnabled] = useState(false),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!("PushManager" in window) || !("serviceWorker" in navigator) || !("Notification" in window)) return;
    Promise.all([req<{ eligible: boolean; public_key: string }>("/push/key"), navigator.serviceWorker.ready])
      .then(async ([data, reg]) => {
        if (!data.eligible || !data.public_key) return;
        const sub = await reg.pushManager.getSubscription();
        setEnabled(!!sub);
        setKey(data.public_key);
      })
      .catch(() => toast.error("Не удалось проверить подписку браузера"));
  }, []);
  async function toggle() {
    setBusy(true);
    try {
      const reg = await navigator.serviceWorker.ready;
      if (enabled) {
        const sub = await reg.pushManager.getSubscription();
        if (sub) {
          await req("/push/subscriptions", {
            method: "DELETE",
            body: JSON.stringify({ endpoint: sub.endpoint }),
          });
          await sub.unsubscribe();
        }
        setEnabled(false);
      } else {
        const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
        try {
          await req("/push/subscriptions", { method: "POST", body: JSON.stringify(sub) });
          setEnabled(true);
        } catch (e) {
          await sub.unsubscribe();
          throw e;
        }
      }
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="sheet row flex-wrap">
      <div>
        <h2>Уведомления браузера</h2>
        <p className="muted">
          {key
            ? "О важных замечаниях на этом устройстве"
            : "Используйте личный ключ или почту и браузер с поддержкой уведомлений."}
        </p>
      </div>
      {key && (
        <button className="outlineBtn" disabled={busy} onClick={toggle}>
          <Bell size={16} />
          {enabled ? "Отключить" : "Включить"}
        </button>
      )}
    </section>
  );
}
