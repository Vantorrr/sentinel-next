"use client";

import { useEffect, useState } from "react";
import {
  ArrowUpRight,
  CircleCheck,
  Clock3,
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
  connected_target_id: number | null;
};
type Invite = { invite_id: string; url: string; group_url: string; expires_at: string };
type Delivery = {
  id: number;
  target_id: number | null;
  kind: string;
  status: string;
  attempts: number;
  last_error: string | null;
  created_at: string;
  first_sent_at?: string | null;
  sent_at?: string | null;
  has_photo?: boolean;
  alert_id: number | null;
};
const kinds: Record<string, string> = {
  check: "Проверка связи",
  test: "Проверка доставки",
  incident: "Замечание",
  manager: "Управляющему",
  owner: "Владельцу",
  support: "Связь с камерой",
  morning: "Готовность камер",
  evening: "Итоги дня",
  ranking: "Рейтинг сети",
};
const states: Record<string, string> = {
  sent: "Принято Telegram",
  pending: "В очереди",
  cancelled: "Отменено",
  failed: "Ошибка",
};

function useSecondsLeft(deadline: number) {
  const [now, setNow] = useState(() => Date.now());
  const remaining = Math.max(0, Math.ceil((deadline - now) / 1000));
  const running = remaining > 0;
  useEffect(() => {
    if (!running) return;
    const update = () => setNow(Date.now());
    const timer = setInterval(update, 1000);
    document.addEventListener("visibilitychange", update);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [running, deadline]);
  return remaining;
}

function deliveryLabel(row: Delivery) {
  if (row.alert_id && (row.first_sent_at || row.sent_at)) {
    if (row.status === "failed") {
      return row.last_error === "Telegram 403"
        ? "Ошибка обновления · проверьте доступ бота к чату"
        : "Ошибка обновления карточки";
    }
    if (row.status === "pending") {
      return row.attempts ? "Обновление в очереди · повторная попытка" : "Обновление в очереди";
    }
    if (row.status === "cancelled") return "Обновление отменено";
  }
  if (row.status === "failed" && row.last_error === "Telegram 403") {
    return "Ошибка · проверьте доступ бота к чату";
  }
  if (row.status === "pending" && row.attempts) {
    return "В очереди · повторная попытка";
  }
  return states[row.status] || row.status;
}

function Recipient({
  target,
  salon,
  lastCheck,
  disabled,
  busy,
  connected,
  check,
  remove,
}: {
  target: Target;
  salon: string;
  lastCheck?: Delivery;
  disabled: boolean;
  busy: boolean;
  connected: boolean;
  check: () => void;
  remove: () => void;
}) {
  const waiting = lastCheck?.status === "pending";
  const remaining = useSecondsLeft(
    lastCheck ? Date.parse(lastCheck.created_at) + (waiting ? 300000 : 60000) : 0,
  );
  return (
    <li className="flex flex-col gap-3 py-4 text-sm lg:flex-row lg:items-center lg:justify-between">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <strong className="min-w-0">{target.label}</strong> · {roles[target.role][0]}
          {connected && (
            <span className="inline-flex items-center gap-1 text-xs font-medium text-emerald-700">
              <CircleCheck size={14} />
              Подключено
            </span>
          )}
        </div>
        <div className="muted text-xs">
          {salon} · {target.chat_id}
        </div>
        {lastCheck && (
          <p
            role="status"
            className={
              "mt-1 text-xs " +
              (lastCheck.status === "failed"
                ? "text-rose-700"
                : lastCheck.status === "sent"
                  ? "text-emerald-700"
                  : "text-blue-700")
            }
          >
            Проверка · {deliveryLabel(lastCheck)} ·{" "}
            {new Date(lastCheck.created_at).toLocaleString("ru", {
              day: "numeric",
              month: "short",
              hour: "2-digit",
              minute: "2-digit",
            })}
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <button
          className="outlineBtn grow sm:grow-0"
          disabled={busy || disabled || remaining > 0}
          onClick={check}
          aria-label={"Проверить доставку в чат " + target.label}
        >
          <Send size={15} />
          {remaining > 0
            ? waiting
              ? "В очереди"
              : "Повтор через " + remaining + " с"
            : "Проверить доставку"}
        </button>
        <button
          className="outlineBtn shrink-0"
          disabled={busy}
          aria-label={"Отключить " + target.label}
          onClick={remove}
        >
          <Trash2 size={16} />
          <span className="hidden sm:inline">Отключить</span>
        </button>
      </div>
    </li>
  );
}

function InviteLinks({ invite, personal, close }: { invite: Invite; personal: boolean; close: () => void }) {
  const [group, setGroup] = useState(false);
  const remaining = useSecondsLeft(Date.parse(invite.expires_at));
  const expired = remaining === 0;
  const url = group ? invite.group_url : invite.url;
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
        <strong>{expired ? "Срок ссылки истёк" : "Ждём подключения"}</strong>
        <button className="link" onClick={close}>
          {expired ? "Вернуться к настройке" : "Скрыть"}
        </button>
      </div>
      {!expired && (
        <>
          {!personal && (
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
          )}
          <p>
            {personal
              ? "Нажмите «Запустить» в личном чате с ботом. Повторно вводить ключ не нужно."
              : group
                ? "Добавлять бота и нажимать кнопки могут администраторы группы. Дайте боту права администратора для проверки ролей. Все участники увидят снимки."
                : "Откройте ссылку и нажмите «Запустить» или передайте её получателю."}
          </p>
          <div className="flex items-center gap-2 text-sm text-blue-800">
            <Clock3 size={16} className="shrink-0" />
            <span>
              Одно подключение · осталось{" "}
              <strong className="tabular-nums">
                {Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, "0")}
              </strong>
            </span>
          </div>
          <p className="muted">
            Когда бот подтвердит подключение, список получателей обновится автоматически.
          </p>
          <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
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

function DeliveryTime({ label, stamp }: { label: string; stamp: string }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-3">
      <span className="muted">{label}</span>
      <time dateTime={stamp} className="whitespace-nowrap tabular-nums">
        {new Date(stamp).toLocaleString("ru", {
          month: "short",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        })}
      </time>
    </div>
  );
}

function Journal({ logs, targets }: { logs: Delivery[]; targets: Target[] }) {
  const [limit, setLimit] = useState(8);
  const labels = new Map(targets.map((t) => [t.id, t.label]));
  const chats = new Map<string, Set<Role>>();
  for (const { role, tenant_id, chat_id } of targets) {
    if (!tenant_id || role === "support") continue;
    const key = tenant_id + ":" + chat_id;
    const assigned = chats.get(key) ?? new Set<Role>();
    assigned.add(role);
    chats.set(key, assigned);
  }
  const sharedChat = [...chats.values()].some((assigned) => assigned.size > 1);
  return (
    <section className="sheet telegramSheet">
      <div className="row mb-3 flex-wrap">
        <h2>Журнал доставки</h2>
        <span className="muted text-xs">Время вашего устройства</span>
      </div>
      {!!logs.length && (
        <p className="muted mb-2">
          Статус «Принято Telegram» подтверждает отправку. Прочтение сообщения не отслеживается.
        </p>
      )}
      {sharedChat && (
        <p className="mb-2 rounded-xl bg-blue-50 px-3 py-2 text-sm text-blue-900">
          В одном чате подключено несколько ролей салона. При эскалации бот обновляет ту же
          карточку без повторного уведомления.
        </p>
      )}
      {!logs.length && (
        <p className="muted text-sm">
          Здесь появятся результаты отправки замечаний, сводок и технических сообщений.
        </p>
      )}
      <ul className="divide-y divide-slate-100 text-sm">
        {logs.slice(0, limit).map((log) => (
          <li key={log.id} className="grid items-center gap-2 py-3 md:grid-cols-[1fr_1.4fr_1fr] md:gap-4">
            <div className="min-w-0">
              <div className="font-medium">
                {log.alert_id ? (
                  <a
                    className="link inline-flex items-center gap-1"
                    href={`/?incident=${log.alert_id}`}
                  >
                    {kinds[log.kind] || log.kind} №{log.alert_id}
                    <ArrowUpRight size={15} aria-hidden />
                  </a>
                ) : (
                  kinds[log.kind] || log.kind
                )}
              </div>
              <div className="muted text-xs">
                {log.target_id ? labels.get(log.target_id) || "Сетевой чат" : "Получатель отключён"}
                {log.has_photo && " · С фото"}
              </div>
            </div>
            <div className="space-y-1 text-xs">
              {log.first_sent_at ? (
                <>
                  <DeliveryTime label="Отправлено" stamp={log.first_sent_at} />
                  {log.sent_at && Date.parse(log.sent_at) > Date.parse(log.first_sent_at) && (
                    <DeliveryTime label="Обновлено" stamp={log.sent_at} />
                  )}
                </>
              ) : log.sent_at ? (
                <DeliveryTime label="Последняя успешная операция" stamp={log.sent_at} />
              ) : (
                <DeliveryTime label="Создано" stamp={log.created_at} />
              )}
            </div>
            <div className="text-left md:text-right">
              <div
                className={
                  log.status === "failed"
                    ? "text-rose-700"
                    : log.status === "sent"
                      ? "text-emerald-700"
                      : "text-slate-600"
                }
              >
                {deliveryLabel(log)}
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
  return <TelegramSettings key={props.scope} {...props} />;
}

function TelegramSettings({ scope, superuser, salons, choose }: Props) {
  const [connection, setConnection] = useState<Connection>();
  const [logs, setLogs] = useState<Delivery[]>([]);
  const [error, setError] = useState("");
  const [rev, refresh] = useState(0);
  const [network, setNetwork] = useState(false);
  const user = authApi.getUser();
  const assigned = user?.telegram_role;
  const [role, setRole] = useState<Role>(assigned || "admin");
  const [invite, setInvite] = useState<Invite>();
  const [busy, setBusy] = useState(false);
  const [linked, setLinked] = useState<number>();
  const checking = logs.some((log) => log.kind === "test" && log.status === "pending");
  const salonId = new URLSearchParams(scope).get("tenant_id");
  const salon = salons.find((x) => x.id === salonId);
  const suffix = scope ? "?" + scope : "";
  const showPicker = superuser && !assigned;
  const canInvite = !superuser || Boolean((scope && salon) || network);
  const roleKeys = (Object.keys(roles) as Role[]).filter((key) =>
    assigned ? key === assigned : !network || key === "owner" || key === "support",
  );

  useEffect(() => {
    let mounted = true,
      loading = false;
    async function load() {
      if (loading || document.hidden) return;
      loading = true;
      try {
        const targetQuery = new URLSearchParams(scope);
        if (invite?.invite_id) targetQuery.set("invite_id", invite.invite_id);
        const [next, result] = await Promise.all([
          req<Connection>("/notifications/targets?" + targetQuery.toString()),
          req<{ logs: Delivery[] }>("/notifications/logs" + suffix),
        ]);
        if (mounted) {
          setConnection(next);
          setLogs(result.logs);
          setError("");
          if (invite && next.connected_target_id) {
            setLinked(next.connected_target_id);
            setInvite(undefined);
            toast.success("Чат подключён. Можно проверить доставку.");
          }
        }
      } catch (e) {
        if (mounted) setError(errorMessage(e));
      } finally {
        loading = false;
      }
    }
    void load();
    const timer = setInterval(load, checking || invite ? 3000 : 30000);
    const expiry =
      invite &&
      setTimeout(
        () => {
          setInvite(undefined);
          toast("Срок приглашения истёк. Создайте новое, если чат ещё не подключён.");
        },
        Math.max(0, Date.parse(invite.expires_at) - Date.now()) + 3000,
      );
    document.addEventListener("visibilitychange", load);
    window.addEventListener("focus", load);
    return () => {
      mounted = false;
      clearInterval(timer);
      clearTimeout(expiry);
      document.removeEventListener("visibilitychange", load);
      window.removeEventListener("focus", load);
    };
  }, [scope, suffix, rev, invite, checking]);

  async function create() {
    if (!canInvite || busy) return;
    if (network && !window.confirm("Получатель увидит уведомления всех салонов сети. Создать приглашение?"))
      return;
    setBusy(true);
    try {
      const data = await req<Invite>("/notifications/invites" + suffix, {
        method: "POST",
        body: JSON.stringify({ network, role }),
      });
      const url = new URL(data.url);
      const group = new URL(data.group_url);
      if (
        url.origin !== "https://t.me" ||
        !url.searchParams.has("start") ||
        group.origin !== "https://t.me" ||
        !group.searchParams.has("startgroup")
      ) {
        throw new Error("Ссылка Telegram недоступна");
      }
      setLinked(undefined);
      setInvite(data);
      if (assigned) location.assign(url.href);
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  async function checkDelivery(target: Target) {
    if (busy) return;
    setBusy(true);
    try {
      const job = await req<Delivery>("/notifications/targets/" + target.id + "/test" + suffix, {
        method: "POST",
      });
      setLogs((current) => [job, ...current.filter((row) => row.id !== job.id)].slice(0, 100));
      toast("Проверка в очереди · " + target.label);
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      refresh((x) => x + 1);
      setBusy(false);
    }
  }

  async function disconnect(target: Target) {
    if (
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
      <section className="sheet telegramSheet">
        <div className="row mb-5 flex-wrap">
          <div className="flex min-w-0 items-center gap-3">
            <span className="grid size-10 shrink-0 place-items-center rounded-full bg-sky-500 text-white">
              <Send size={20} />
            </span>
            <div className="min-w-0">
              <h2>Telegram</h2>
              <div className="muted text-sm">
                {error ? (
                  "Нет связи"
                ) : connection?.bot_username ? (
                  <span className="flex items-center gap-1">
                    <CircleCheck size={14} className="text-emerald-600" />@{connection.bot_username} · Бот
                    подключён
                  </span>
                ) : connection?.enabled ? (
                  "Бот недоступен"
                ) : connection ? (
                  "Бот отключён"
                ) : (
                  "Проверка подключения…"
                )}
              </div>
            </div>
          </div>
          <button className="outlineBtn" onClick={() => refresh((x) => x + 1)}>
            <RefreshCw size={15} />
            Обновить
          </button>
        </div>
        {error && (
          <p role="alert" className="err mb-4">
            {error}
          </p>
        )}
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
          {assigned ? (
            <div className="space-y-1 rounded-xl bg-slate-50 p-4">
              <strong>
                {salon?.name || user?.tenant_name} · {roles[assigned][0]}
              </strong>
              <p className="muted">{roles[assigned][2]}</p>
              {assigned !== "admin" && (
                <p className="muted">
                  {roles[assigned][1]} после замечания бот проверит, продолжается ли нарушение и взял ли его
                  кто-то в работу.
                </p>
              )}
            </div>
          ) : (
            <>
              <div>
                <h3 className="mb-2 text-base font-semibold">Роль получателя</h3>
                <p className="muted">
                  Управляющий и владелец получат замечание, если смена его не приняла и камера всё ещё
                  фиксирует нарушение.
                </p>
              </div>
              <div className="grid gap-3 md:grid-cols-2" role="group" aria-label="Роль получателя">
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
                      <span className="row telegramRole">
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
            </>
          )}
          {!canInvite && <p className="muted">Выберите салон выше, чтобы создать приглашение.</p>}
          {invite ? (
            <InviteLinks invite={invite} personal={!!assigned} close={() => setInvite(undefined)} />
          ) : (
            canInvite && (
              <button
                className="cta"
                onClick={create}
                disabled={!connection?.bot_username || busy || !!error}
              >
                {busy ? "Подождите…" : assigned ? "Подключить Telegram" : "Создать приглашение"}
                <ArrowUpRight size={16} />
              </button>
            )
          )}
        </div>
      </section>
      {connection && (
        <>
          <section className="sheet telegramSheet">
            <h2 className="mb-3">
              {assigned ? "Мои подключения" : "Получатели"} · {connection.targets.length}
            </h2>
            {!connection.targets.length && (
              <p className="muted text-sm">
                После запуска бота по приглашению здесь появится подключённый чат.
              </p>
            )}
            {!!connection.targets.length && (
              <p className="muted">
                «Проверить доставку» отправит одно текстовое сообщение в выбранный чат. Фото и данные гостей
                не передаются.
              </p>
            )}
            <ul className="divide-y divide-slate-100">
              {connection.targets.map((target) => (
                <Recipient
                  key={target.id}
                  target={target}
                  salon={
                    target.tenant_id
                      ? salons.find((s) => s.id === target.tenant_id)?.name || "Ваш салон"
                      : "Вся сеть"
                  }
                  lastCheck={logs.find((row) => row.kind === "test" && row.target_id === target.id)}
                  connected={linked === target.id}
                  busy={busy}
                  disabled={!connection.bot_username || !!error}
                  check={() => checkDelivery(target)}
                  remove={() => disconnect(target)}
                />
              ))}
            </ul>
          </section>
          <Journal logs={logs} targets={connection.targets} />
        </>
      )}
    </>
  );
}
