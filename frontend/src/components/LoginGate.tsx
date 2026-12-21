"use client";

import { createContext, useEffect, useState, type ReactNode, type FormEvent } from "react";
import { authApi, req, type UserInfo } from "@/lib/api";
import { ArrowRight, KeyRound, Mail, Send, CheckCircle2 } from "lucide-react";

export const Preview = createContext(false);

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
  const [mode, setMode] = useState<"demo" | "user" | "login" | null>(null);
  const [key, setKey] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [welcome, showWelcome] = useState<UserInfo>();
  useEffect(() => {
    const local =
      process.env.NODE_ENV === "development" &&
      !process.env.NEXT_PUBLIC_API_URL &&
      ["localhost", "127.0.0.1"].includes(location.hostname);
    const preview = new URLSearchParams(location.search).has("demo");
    const login = () => {
      authApi.logout();
      location.reload();
    };
    const init = () => {
      if (new URLSearchParams(location.search).has("key")) {
        setKey(true);
        setMode("login");
      } else {
        setMode(
          authApi.isAuthenticated() ? "user" : preview || (local && !location.search) ? "demo" : "login",
        );
      }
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
  if (mode !== "login") return <Preview.Provider value={mode === "demo"}>{children}</Preview.Provider>;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    setBusy(true);
    setError("");
    try {
      const user = key
        ? await authApi.loginWithApiKey(String(fd.get("key")).trim())
        : await authApi.loginWithEmail(String(fd.get("email")).trim(), String(fd.get("password")));
      if (new URLSearchParams(location.search).has("key")) history.replaceState(null, "", "/");
      if (user.telegram_role && !new URLSearchParams(location.search).has("incident")) showWelcome(user);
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
            {[false, true].map((k) => (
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
              Личный ключ или ключ салона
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
          <button
            type="button"
            className="link"
            onClick={() => {
              authApi.logout();
              setMode("demo");
            }}
          >
            Открыть демоверсию
          </button>
        </form>
      </section>
      <div className="loginPhoto">
        <div className="sample sample0" />
      </div>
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
      <div className="loginPhoto">
        <div className="sample sample0" />
      </div>
    </main>
  );
}
