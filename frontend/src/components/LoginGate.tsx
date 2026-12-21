"use client";

import { useEffect, useState, type ReactNode, type FormEvent } from "react";
import { authApi, req, type UserInfo } from "@/lib/api";
import { ArrowRight, KeyRound, Mail, Send, CheckCircle2 } from "lucide-react";

export function Brand() {
  return (
    <div className="brand">
      <svg viewBox="0 0 42 42" width="38" height="38" aria-hidden="true">
        <g fill="#365fee">
          {Array.from({ length: 6 }, (_, i) => (
            <path d="M19 2Q21 1 23 2L36 9.5 31.7 17 10.1 17Z" transform={`rotate(${i * 60} 21 21)`} key={i} />
          ))}
        </g>
        <circle cx="21" cy="21" r="8" fill="#fff" />
        <circle cx="21" cy="21" r="5.1" fill="#365fee" />
      </svg>
      Sentinel
    </div>
  );
}

export default function LoginGate({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState<"user" | "login" | null>(null);
  const [key, setKey] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [welcome, showWelcome] = useState<UserInfo>();
  useEffect(() => {
    const login = () => {
      authApi.logout();
      location.reload();
    };
    const init = () => {
      const explicitKey = new URLSearchParams(location.search).has("key");
      setMode(!explicitKey && authApi.isAuthenticated() ? "user" : "login");
    };
    queueMicrotask(init);
    window.addEventListener("sentinel:auth-required", login);
    const swapped = (event: StorageEvent) => {
      if (event.key === "sentinel_token" && event.oldValue !== event.newValue) location.reload();
    };
    window.addEventListener("storage", swapped);
    return () => {
      window.removeEventListener("sentinel:auth-required", login);
      window.removeEventListener("storage", swapped);
    };
  }, []);
  if (!mode)
    return (
      <div className="opening">
        <Brand />
      </div>
    );
  if (welcome) return <ConnectTelegram user={welcome} done={() => showWelcome(undefined)} />;
  if (mode === "user") return children;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    setBusy(true);
    setError("");
    try {
      const user = key
        ? await authApi.loginWithApiKey(String(fd.get("key")).trim())
        : await authApi.loginWithEmail(String(fd.get("email")).trim(), String(fd.get("password")));
      const params = new URLSearchParams(location.search);
      if (params.has("key"))
        history.replaceState(null, "", user.role === "superadmin" && params.has("admin") ? "/?admin" : "/");
      if (user.telegram_role && !new URLSearchParams(location.search).has("incident")) {
        const connection = await req<{ targets: { tenant_id: string; role: string }[] }>(
          "/notifications/targets",
        ).catch(() => undefined);
        const connected = connection?.targets.some(
          (t) => t.tenant_id === user.tenant_id && t.role === user.telegram_role,
        );
        if (!connected) showWelcome(user);
      }
      setMode("user");
    } catch (e) {
      setError(
        e instanceof TypeError ? "Сервер недоступен. Проверьте подключение." : "Проверьте данные для входа.",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="signin">
      <section>
        <Brand />
        <form className="form" onSubmit={submit}>
          <h1>Вход в кабинет</h1>
          <p>Видеонаблюдение и контроль сервиса</p>
          <div className="seg">
            {[true, false].map((k) => (
              <button
                type="button"
                className={k === key ? "on" : ""}
                key={+k}
                onClick={() => {
                  setKey(k);
                  setError("");
                }}
              >
                {k ? <KeyRound size={16} /> : <Mail size={16} />}
                {k ? "Ключ доступа" : "Почта"}
              </button>
            ))}
          </div>
          {key ? (
            <label>
              Ключ доступа
              <input
                type="password"
                name="key"
                autoComplete="off"
                placeholder="Вставьте ключ доступа"
                required
              />
            </label>
          ) : (
            <>
              <label>
                Электронная почта
                <input type="email" autoComplete="email" name="email" required />
              </label>
              <label>
                Пароль
                <input type="password" name="password" autoComplete="current-password" required />
              </label>
            </>
          )}
          {error && (
            <span role="alert" className="err">
              {error}
            </span>
          )}
          <button className="cta" disabled={busy}>
            {busy ? "Проверяем…" : "Войти"}
            <ArrowRight size={17} />
          </button>
        </form>
      </section>
      <SalonMark />
    </main>
  );
}

function ConnectTelegram({ user, done }: { user: UserInfo; done: () => void }) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(false);
  const info = {
    owner: "Владелец · Итоги дня и замечания, оставшиеся без ответа 15 минут.",
    manager: "Управляющий · Готовность камер, итоги дня и замечания без ответа через 4 минуты.",
    admin: "Смена · Критичные и важные замечания сразу после подтверждения камерой.",
  };
  async function connect() {
    setBusy(true);
    setError(false);
    try {
      const data = await req<{ url: string }>("/notifications/invites", {
        method: "POST",
        body: JSON.stringify({ role: user.telegram_role }),
      });
      const link = new URL(data.url);
      if (link.origin !== "https://t.me" || !link.searchParams.has("start")) throw Error();
      // Only a short-lived single-use grant leaves the console.
      done();
      location.assign(link.href);
    } catch {
      setError(true);
      setBusy(false);
    }
  }
  return (
    <main className="signin">
      <section>
        <Brand />
        <div className="form" style={{ width: "min(370px,100%)" }}>
          <CheckCircle2 size={32} color="#16a37f" />
          <h1>{user.tenant_name}</h1>
          <p>{user.telegram_role && info[user.telegram_role]}</p>
          <div className="notice">
            Нажмите «Запустить» в Telegram. Салон и роль уже выбраны. Повторно вводить ключ не нужно.
          </div>
          {error && (
            <span role="alert" className="err">
              Не удалось открыть Telegram. Повторите или подключитесь позже в разделе «Уведомления».
            </span>
          )}
          <button className="cta" onClick={connect} disabled={busy}>
            <Send size={17} />
            {busy ? "Подключаем…" : "Подключить Telegram"}
          </button>
          <button className="link" disabled={busy} onClick={done}>
            Перейти в кабинет <ArrowRight size={16} />
          </button>
        </div>
      </section>
      <SalonMark />
    </main>
  );
}

function SalonMark() {
  return (
    <div className="salonMark" aria-hidden="true">
      <svg viewBox="-320 -320 640 640" fill="none" stroke="white" strokeWidth="1.15">
        {Array.from({ length: 8 }, (_, i) => (
          <g key={i} transform={`rotate(${i * 45})`}>
            {Array.from({ length: 19 }, (_, j) => (
              <path
                key={j}
                strokeOpacity={0.28 + j * 0.022}
                transform={`rotate(${j * 0.68}) scale(${1 - j * 0.028})`}
                d="M0 0 C-30 -54 -120 -126 0 -276 C120 -126 30 -54 0 0Z"
              />
            ))}
          </g>
        ))}
      </svg>
      <strong>Вай Тай</strong>
    </div>
  );
}
