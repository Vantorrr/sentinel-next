"use client";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Copy, Key } from "lucide-react";
import { adminApi, type TenantDetail, type TelegramRole } from "@/lib/api";
export const roleLabels = { owner: "Владелец", manager: "Управляющий", admin: "Смена" };

export function usePersonalKeyGuard() {
  const [locked, setLocked] = useState(false);
  const [attempts, setAttempts] = useState(0);
  useEffect(() => {
    if (!locked) return;
    function warn(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = true;
    }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [locked]);
  function protect(value: boolean) {
    setLocked(value);
    setAttempts(0);
  }
  function requestClose(close: () => void) {
    if (locked) setAttempts((n) => n + 1);
    else close();
  }
  return { locked, attempts, protect, requestClose };
}

export function PersonalKey({
  tenant,
  finish,
  guard,
  initialOpen = false,
}: {
  tenant: Pick<TenantDetail, "id" | "name">;
  finish: () => void;
  guard: ReturnType<typeof usePersonalKeyGuard>;
  initialOpen?: boolean;
}) {
  const [copiedHelp, copyHelp] = useState(false);
  const [name, setName] = useState(""),
    [role, setRole] = useState<TelegramRole>("owner");
  const [open, setOpen] = useState(initialOpen),
    [busy, setBusy] = useState(false);
  const [key, setKey] = useState(""),
    [err, setErr] = useState(""),
    [copied, setCopied] = useState(false);
  const warning = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (guard.attempts) warning.current?.scrollIntoView({ block: "nearest" });
  }, [guard.attempts, busy]);
  async function create(e: FormEvent) {
    e.preventDefault();
    if (busy || key || !name.trim()) return;
    guard.protect(true);
    setBusy(true);
    setErr("");
    try {
      const data = await adminApi.issueKey(tenant.id, name.trim(), role);
      if (!data.access_key) throw new Error("Пустой ответ при выдаче ключа");
      setKey(data.access_key);
    } catch {
      guard.protect(false);
      setErr("Не удалось получить ключ. Проверьте список пользователей перед повторной выдачей.");
    } finally {
      setBusy(false);
    }
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(key);
      setCopied(true);
      setErr("");
    } catch {
      setErr("Выделите ключ в поле и скопируйте вручную.");
    }
  }
  if (!open)
    return (
      <button className="cta" onClick={() => setOpen(true)}>
        <Key size={16} />
        Выдать личный ключ
      </button>
    );
  return (
    <form className="form rounded-2xl bg-blue-50 p-4 text-sm" onSubmit={create}>
      <strong className="flex items-center gap-2">
        <Key size={16} />
        {key ? "Ключ готов" : "Личный доступ"} · {tenant.name}
      </strong>
      {guard.attempts > 0 && (
        <p role="alert" ref={warning} className="rounded-xl bg-amber-50 p-3 text-amber-950">
          {busy
            ? "Дождитесь выдачи ключа. Если закрыть окно сейчас, ключ можно потерять."
            : "Ключ показывается один раз. Сохраните его и нажмите «Готово», чтобы закрыть окно."}
        </p>
      )}
      {key ? (
        <>
          <p>
            {name} · {roleLabels[role]}. Ключ виден только сейчас. Передайте его лично получателю.
          </p>
          <label>
            Личный ключ
            <input readOnly className="font-mono" value={key} onFocus={(e) => e.target.select()} />
          </label>
          <p className="muted">
            Для входа откройте{" "}
            <a className="link" href="/?key" target="_blank" rel="noreferrer">
              {location.host}/?key
            </a>
            , вставьте ключ и выберите «Подключить Telegram».
          </p>
          <div className="actions">
            <button type="button" className="cta" onClick={copy}>
              <Copy size={15} />
              {copied ? "Скопировано" : "Скопировать ключ"}
            </button>
            <button
              type="button"
              className="outlineBtn"
              onClick={async () => {
                const text =
                  tenant.name +
                  " · " +
                  roleLabels[role] +
                  "\nОткройте " +
                  location.origin +
                  "/?key и вставьте личный ключ, который я передам отдельно. Нажмите «Войти», затем «Подключить Telegram» и «Запустить». В боте проверьте название салона командой /status.";
                try {
                  await navigator.clipboard.writeText(text);
                  copyHelp(true);
                } catch {
                  window.prompt("Скопируйте инструкцию", text);
                }
              }}
            >
              {copiedHelp ? "Инструкция скопирована" : "Скопировать инструкцию без ключа"}
            </button>
            <button
              type="button"
              className="outlineBtn"
              onClick={() => {
                guard.protect(false);
                finish();
              }}
            >
              Готово
            </button>
          </div>
        </>
      ) : (
        <>
          <label>
            Кому выдаёте ключ
            <input
              required
              disabled={busy}
              maxLength={128}
              placeholder="Имя получателя"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label>
            Уведомления Telegram
            <select disabled={busy} value={role} onChange={(e) => setRole(e.target.value as TelegramRole)}>
              <option value="owner">Владелец · через 15 минут и итоги дня</option>
              <option value="manager">Управляющий · через 4 минуты и итоги дня</option>
              <option value="admin">Смена · сразу</option>
            </select>
          </label>
          <p className="muted">
            Все три варианта дают права администратора только этого салона. Для подписки без входа в кабинет
            используйте приглашение в разделе «Telegram».
          </p>
          <div className="actions">
            <button type="submit" className="cta" disabled={busy || !name.trim()}>
              {busy ? "Выпуск…" : "Создать ключ"}
            </button>
            <button
              type="button"
              className="outlineBtn"
              disabled={busy}
              onClick={() => (initialOpen ? finish() : setOpen(false))}
            >
              Отмена
            </button>
          </div>
        </>
      )}
      {err && (
        <p role="alert" className="err">
          {err}
        </p>
      )}
    </form>
  );
}
