"use client";

import { useEffect, useState } from "react";
import {
  ArrowUpRight,
  BellRing,
  Check,
  CircleCheck,
  CircleX,
  Copy,
  ExternalLink,
  Radio,
  RefreshCw,
  Send,
  ShieldCheck,
  Trash2,
  UserRound,
  UsersRound,
} from "lucide-react";
import toast from "react-hot-toast";
import { authApi, errorMessage, req } from "@/lib/api";
import type { Salon } from "@/lib/pilot";

type Props = {
  scope: string;
  demo: boolean;
  superuser: boolean;
  salons: Salon[];
  choose: (id: string) => void;
};
const roles = {
  admin: ["Смена", "Сразу", "Важные и критичные замечания, утренняя проверка камер."],
  manager: ["Управляющий", "Через 4 мин", "Повторная проверка, утренний отчёт о камерах и итоги дня."],
  owner: ["Владелец", "Через 15 мин", "Необработанные замечания и итоги дня только по этому салону."],
  support: ["Техподдержка", "Круглосуточно", "Сбои камер, таймауты и ошибки доступа к Hik-Connect."],
} as const;
type Role = keyof typeof roles;
type Target = { id: number; tenant_id: string | null; role: Role; label: string; chat_id: string };
type Connection = {
  enabled: boolean;
  bot_username: string | null;
  mode: "polling" | "webhook" | "disabled";
  targets: Target[];
};
type Invite = { url: string; group_url: string; expires_at: string };
type Delivery = {
  id: number;
  target_id: number | null;
  kind: string;
  status: string;
  attempts: number;
  last_error: string | null;
  created_at: string;
  alert_id: number | null;
};
const kinds: Record<string, string> = {
  incident: "Замечание",
  manager: "Управляющему",
  owner: "Владельцу",
  support: "Связь с камерой",
  morning: "Готовность камер",
  evening: "Итоги дня",
  ranking: "Рейтинг сети",
};
const states: Record<string, string> = {
  sent: "Отправлено",
  pending: "В очереди",
  cancelled: "Отменено",
  failed: "Ошибка",
};

function Sample({ name, role }: { name: string; role: Role }) {
  const [status, setStatus] = useState("");
  return (
    <aside className="min-w-0 rounded-2xl bg-[#e6eef8] p-4 sm:p-5">
      <div className="mb-4 flex items-center justify-between gap-2 text-sm text-slate-600">
        <span className="flex items-center gap-2 font-semibold">
          <BellRing size={16} />
          Пример в Telegram
        </span>
        {status && (
          <button className="link" onClick={() => setStatus("")}>
            Сбросить
          </button>
        )}
      </div>
      <div className="mx-auto max-w-[360px] text-sm">
        <p className="mb-2 text-center text-xs text-slate-600">
          {roles[role][0]} · {roles[role][1].toLowerCase()}
        </p>
        {role === "support" ? (
          <div className="space-y-2 rounded-2xl rounded-bl-sm bg-white p-4 shadow-sm">
            <strong className="flex items-center gap-2">
              <Radio size={16} />
              Нет ответа от регистратора
            </strong>
            <p>{name} · Ресепшен</p>
            <p className="text-xs text-slate-600">OPEN000555</p>
          </div>
        ) : (
          <>
            <div className="overflow-hidden rounded-2xl rounded-bl-sm bg-white shadow-sm">
              <div
                role="img"
                aria-label="Пример кадра со входа в салон"
                className="aspect-video"
                style={{ background: "url(/pilot.jpg) right top / 200% 200% no-repeat" }}
              />
              <div className="space-y-2 p-4">
                <div className="flex items-center justify-between gap-2">
                  <strong className="flex items-center gap-2 text-rose-700">
                    <span className="size-2 rounded-full bg-rose-500" />
                    Критично · №120
                  </strong>
                  <span className="text-xs text-slate-500">14:28</span>
                </div>
                <div className="text-slate-600">{name} · Вход</div>
                <div className="text-xs text-slate-500">
                  Глава 3 · RB-CH3-UNATTENDED
                  <br />§ 3.1, пп. 2, 3 и 6, с. 11
                </div>
                <p>
                  <strong>Гость без внимания</strong>
                  <br />У входа гость ждёт встречи больше 45 секунд.
                </p>
                <p>
                  <strong>Что сделать</strong>
                  <br />
                  Подойдите к гостю, поприветствуйте и предложите помощь.
                </p>
                {role !== "admin" && !status && (
                  <p>Нарушение продолжается {role === "manager" ? "4" : "15"} мин</p>
                )}
                {status && (
                  <p className="font-semibold text-blue-700" role="status">
                    {status}
                  </p>
                )}
              </div>
            </div>
            {(!status || status === "В работе") && (
              <div className="mt-1 grid grid-cols-2 gap-1 text-[13px] font-medium">
                {!status && (
                  <button
                    className="flex items-center justify-center gap-1 rounded-lg bg-white/80 p-2 hover:bg-white"
                    onClick={() => setStatus("В работе")}
                  >
                    <Check size={16} className="text-blue-600" />В работе
                  </button>
                )}
                <button
                  className={
                    "flex items-center justify-center gap-1 rounded-lg bg-white/80 p-2 hover:bg-white " +
                    (status ? "col-span-2" : "")
                  }
                  onClick={() => setStatus("Устранено")}
                >
                  <CircleCheck size={15} className="text-emerald-600" />
                  Устранено
                </button>
                <button
                  className="col-span-2 flex items-center justify-center gap-1 rounded-lg bg-white/80 p-2 hover:bg-white"
                  onClick={() => setStatus("Ложное срабатывание")}
                >
                  <CircleX size={15} className="text-rose-600" />
                  Ложное срабатывание
                </button>
              </div>
            )}
            <p className="mt-3 text-center text-xs text-slate-600">Кнопки меняют только пример.</p>
          </>
        )}
      </div>
    </aside>
  );
}

function InviteLinks({ invite, close }: { invite: Invite; close: () => void }) {
  const [group, setGroup] = useState(false);
  const [expired, setExpired] = useState(false);
  const url = group ? invite.group_url : invite.url;
  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), Math.max(0, Date.parse(invite.expires_at) - Date.now()));
    return () => clearTimeout(timer);
  }, [invite]);
  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      toast.success("Ссылка скопирована");
    } catch {
      window.prompt("Скопируйте одноразовую ссылку", url);
    }
  }
  return (
    <div className="space-y-3 rounded-xl border border-blue-200 bg-blue-50/60 p-4 text-sm">
      <div className="row flex-wrap">
        <strong>{expired ? "Срок действия истёк" : "Одноразовое приглашение"}</strong>
        <button className="link" onClick={close}>
          Закрыть
        </button>
      </div>
      {!expired && (
        <>
          <div className="flex flex-wrap gap-2">
            {([false, true] as const).map((g) => (
              <button
                key={String(g)}
                aria-pressed={group === g}
                className={group === g ? "cta" : "outlineBtn"}
                onClick={() => setGroup(g)}
              >
                {g ? <UsersRound size={16} /> : <UserRound size={16} />}
                {g ? "Группа" : "Личный чат"}
              </button>
            ))}
          </div>
          <p>
            {group
              ? "Добавлять бота и нажимать кнопки могут администраторы группы. Дайте боту права администратора для проверки ролей. Все участники увидят снимки."
              : "Откройте ссылку и нажмите «Запустить» или передайте её получателю."}
          </p>
          <p className="muted">
            Первое подключение использует приглашение. Действует до{" "}
            {new Date(invite.expires_at).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" })} по
            вашему времени.
          </p>
          <div className="flex flex-wrap gap-2">
            <a className="cta" href={url} target="_blank" rel="noopener noreferrer">
              Открыть Telegram <ExternalLink size={16} />
            </a>
            <button className="outlineBtn" onClick={copy}>
              <Copy size={16} />
              Копировать ссылку
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function Journal({ logs, targets }: { logs: Delivery[]; targets: Target[] }) {
  const [limit, setLimit] = useState(8);
  const labels = new Map(targets.map((t) => [t.id, t.label]));
  return (
    <section className="sheet">
      <div className="row mb-3 flex-wrap">
        <h2>Журнал доставки</h2>
        <span className="muted text-xs">Время вашего устройства</span>
      </div>
      {!logs.length && (
        <p className="muted text-sm">
          Здесь появятся результаты отправки замечаний, сводок и технических сообщений.
        </p>
      )}
      <ul className="divide-y divide-slate-100 text-sm">
        {logs.slice(0, limit).map((log) => (
          <li key={log.id} className="flex flex-wrap items-center gap-2 py-3 sm:gap-4">
            <time className="text-xs tabular-nums text-slate-500">
              {new Date(log.created_at).toLocaleString("ru", {
                month: "short",
                day: "numeric",
                hour: "2-digit",
                minute: "2-digit",
              })}
            </time>
            <div className="min-w-0 flex-1">
              <div className="font-medium">
                {kinds[log.kind] || log.kind}
                {log.alert_id ? " №" + log.alert_id : ""}
              </div>
              <div className="muted break-words text-xs">
                {log.target_id ? labels.get(log.target_id) || "Сетевой чат" : "Получатель отключён"}
              </div>
            </div>
            <div className="text-right">
              <div
                className={
                  log.status === "failed"
                    ? "text-rose-700"
                    : log.status === "sent"
                      ? "text-emerald-700"
                      : "text-slate-600"
                }
              >
                {states[log.status] || log.status}
              </div>
              <div className="muted text-xs">
                {log.last_error && log.last_error + " · "}Попыток {log.attempts}
              </div>
            </div>
          </li>
        ))}
      </ul>
      {logs.length > limit && (
        <button className="link" onClick={() => setLimit(limit + 10)}>
          Показать ещё
        </button>
      )}
    </section>
  );
}

export function Notifications(props: Props) {
  // A grant belongs to exactly one scope, including while a request is in flight.
  return <TelegramSettings key={props.scope + String(props.demo)} {...props} />;
}

function TelegramSettings({ scope, demo, superuser, salons, choose }: Props) {
  const [connection, setConnection] = useState<Connection>();
  const [logs, setLogs] = useState<Delivery[]>([]);
  const [error, setError] = useState("");
  const [rev, refresh] = useState(0);
  const [network, setNetwork] = useState(false);
  const assigned = demo ? undefined : authApi.getUser()?.telegram_role;
  const [role, setRole] = useState<Role>(assigned || "admin");
  const [invite, setInvite] = useState<Invite>();
  const [busy, setBusy] = useState(false);
  const salonId = new URLSearchParams(scope).get("tenant_id");
  const salon = salons.find((x) => x.id === salonId);
  const suffix = scope ? "?" + scope : "";
  const showPicker = superuser;
  const canInvite = Boolean((scope && salon) || network);
  const roleKeys = (Object.keys(roles) as Role[]).filter((key) =>
    assigned ? key === assigned : !network || key === "owner" || key === "support",
  );

  useEffect(() => {
    if (demo) return;
    let mounted = true,
      loading = false;
    async function load() {
      if (loading || document.hidden) return;
      loading = true;
      try {
        const [next, result] = await Promise.all([
          req<Connection>("/notifications/targets" + suffix),
          req<{ logs: Delivery[] }>("/notifications/logs" + suffix),
        ]);
        if (mounted) {
          setConnection(next);
          setLogs(result.logs);
          setError("");
        }
      } catch (e) {
        if (mounted) setError(errorMessage(e));
      } finally {
        loading = false;
      }
    }
    void load();
    const timer = setInterval(load, invite ? 5000 : 30000);
    document.addEventListener("visibilitychange", load);
    return () => {
      mounted = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", load);
    };
  }, [demo, suffix, rev, invite]);

  async function create() {
    if (demo || !canInvite || busy) return;
    if (network && !window.confirm("Получатель увидит уведомления всех салонов сети. Создать приглашение?"))
      return;
    setBusy(true);
    try {
      const data = await req<Invite>("/notifications/invites" + suffix, {
        method: "POST",
        body: JSON.stringify({ network, role }),
      });
      setInvite(data);
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  async function disconnect(target: Target) {
    if (
      demo ||
      busy ||
      !window.confirm("Отключить «" + target.label + "» от рассылки «" + roles[target.role][0] + "»?")
    )
      return;
    setBusy(true);
    try {
      await req("/notifications/targets/" + target.id + suffix, { method: "DELETE" });
      refresh((x) => x + 1);
      toast.success("Получатель отключён");
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <section className="sheet">
        <div className="row mb-5 flex-wrap">
          <div className="flex items-center gap-3">
            <span className="grid size-10 shrink-0 place-items-center rounded-full bg-sky-500 text-white">
              <Send size={20} />
            </span>
            <div>
              <h2>Telegram</h2>
              <div className="muted text-sm">
                {demo
                  ? "Демонстрация без отправки"
                  : connection?.bot_username
                    ? "@" + connection.bot_username
                    : connection?.enabled
                      ? "Бот недоступен"
                      : connection
                        ? "Бот отключён"
                        : error
                          ? "Нет связи"
                          : "Проверка подключения…"}
              </div>
            </div>
          </div>
          {!demo && (
            <button className="outlineBtn" onClick={() => refresh((x) => x + 1)}>
              <RefreshCw size={15} />
              Обновить
            </button>
          )}
        </div>
        {error && (
          <p role="alert" className="err mb-4">
            {error}
          </p>
        )}
        <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1.3fr)_minmax(320px,1fr)]">
          <div className="min-w-0 space-y-4 text-sm">
            {showPicker && (
              <div className="form">
                <label>
                  Салон
                  <select
                    aria-label="Салон для уведомлений"
                    value={salonId || ""}
                    disabled={busy}
                    onChange={(event) => choose(event.target.value)}
                  >
                    <option value="">Выберите салон</option>
                    {salons.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name}
                      </option>
                    ))}
                  </select>
                </label>
                {!scope && (
                  <button
                    disabled={busy}
                    className="link flex items-center gap-1.5 self-start"
                    onClick={() => {
                      setNetwork(!network);
                      setInvite(undefined);
                      setRole(network ? "admin" : "owner");
                    }}
                  >
                    <ShieldCheck size={16} />
                    {network ? "Отменить сетевой доступ" : "Настроить доступ ко всей сети"}
                  </button>
                )}
              </div>
            )}
            {network && (
              <p className="rounded-lg bg-amber-50 p-3 text-amber-900">
                Сетевой доступ охватывает все салоны. Для владельца одного салона выберите его в списке.
              </p>
            )}
            <div>
              <h3 className="mb-2 text-base font-semibold">
                {canInvite ? "Роль получателя" : "Кто получит уведомления"}
              </h3>
              <p className="muted">
                Управляющий и владелец получат замечание, если смена его не приняла и камера всё ещё фиксирует
                нарушение.
              </p>
            </div>
            <div className="grid gap-2" role="group" aria-label="Роль получателя">
              {roleKeys.map((key) => {
                const [title, when, about] = roles[key];
                const selected = role === key;
                return (
                  <button
                    key={key}
                    aria-pressed={selected}
                    disabled={busy || !!invite}
                    onClick={() => setRole(key)}
                    className={
                      "w-full rounded-xl border p-3 text-left transition-colors " +
                      (selected ? "border-blue-400 bg-blue-50/70" : "border-slate-200 hover:bg-slate-50")
                    }
                  >
                    <span className="row">
                      <strong className="flex items-center gap-2">
                        {selected ? (
                          <CircleCheck size={16} className="text-blue-600" />
                        ) : (
                          <Radio size={16} className="text-slate-400" />
                        )}
                        {title}
                      </strong>
                      <span className="shrink-0 text-xs text-slate-500">{when}</span>
                    </span>
                    <span className="muted mt-1 block pl-6 text-[13px]">
                      {network && key === "owner"
                        ? "Необработанные замечания всех салонов и ежедневный рейтинг сети."
                        : about}
                    </span>
                  </button>
                );
              })}
            </div>
            {!demo && !canInvite && <p className="muted">Выберите салон выше, чтобы создать приглашение.</p>}
            {demo ? (
              <p className="muted">Войдите в кабинет, чтобы пригласить получателя.</p>
            ) : invite ? (
              <InviteLinks invite={invite} close={() => setInvite(undefined)} />
            ) : (
              canInvite && (
                <button
                  className="cta"
                  onClick={create}
                  disabled={!connection?.bot_username || busy || !!error}
                >
                  Создать приглашение <ArrowUpRight size={16} />
                </button>
              )
            )}
          </div>
          <Sample key={role} role={role} name={salon?.name || (demo ? "Вай Тай Мытищи" : "Ваш салон")} />
        </div>
      </section>
      {!demo && connection && (
        <>
          <section className="sheet">
            <h2 className="mb-3">Получатели · {connection.targets.length}</h2>
            {!connection.targets.length && (
              <p className="muted text-sm">
                После запуска бота по приглашению здесь появится подключённый чат.
              </p>
            )}
            <ul className="divide-y divide-slate-100">
              {connection.targets.map((target) => (
                <li key={target.id} className="row py-3 text-sm">
                  <div className="min-w-0 break-words">
                    <strong>{target.label}</strong> · {roles[target.role][0]}
                    <div className="muted text-xs">
                      {target.tenant_id
                        ? salons.find((s) => s.id === target.tenant_id)?.name || "Ваш салон"
                        : "Вся сеть"}{" "}
                      · {target.chat_id}
                    </div>
                  </div>
                  <button
                    className="outlineBtn shrink-0"
                    disabled={busy}
                    aria-label={"Отключить " + target.label}
                    onClick={() => disconnect(target)}
                  >
                    <Trash2 size={16} />
                    <span className="hidden sm:inline">Отключить</span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
          <Journal logs={logs} targets={connection.targets} />
        </>
      )}
    </>
  );
}
