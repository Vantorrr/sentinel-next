"use client";

import { createContext, useEffect, useState, type ReactNode, type FormEvent } from "react";
import { authApi } from "@/lib/api";
import { ArrowRight, KeyRound, Mail } from "lucide-react";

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
    const init = () =>
      setMode(authApi.isAuthenticated() ? "user" : preview || (local && !location.search) ? "demo" : "login");
    queueMicrotask(init);
    window.addEventListener("sentinel:auth-required", login);
    return () => window.removeEventListener("sentinel:auth-required", login);
  }, []);
  if (!mode)
    return (
      <div className="opening">
        <Brand />
      </div>
    );
  if (mode !== "login") return <Preview.Provider value={mode === "demo"}>{children}</Preview.Provider>;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    setBusy(true);
    setError("");
    try {
      if (key) await authApi.loginWithApiKey(String(fd.get("key")).trim());
      else await authApi.loginWithEmail(String(fd.get("email")).trim(), String(fd.get("password")));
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
              Ключ салона
              <input type="password" name="key" required />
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
          <button type="button" className="link" onClick={() => setMode("demo")}>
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
