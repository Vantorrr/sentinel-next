"use client";

import { useRef, useState, type FormEvent } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  Cloud,
  Copy,
  Key,
  PlayCircle,
  Plus,
  Search,
  Send,
  Settings2,
  Trash2,
  X,
} from "lucide-react";
import {
  adminApi,
  hikconnectApi,
  type Camera,
  type GlobalStats,
  type TenantDetail,
  type TenantSummary,
} from "@/lib/api";
import { PersonalKey, roleLabels, usePersonalKeyGuard } from "./PersonalKey";
import { readiness } from "./SalonSetup";

type OpenSalon = (id: string, tab: "cameras" | "notifications" | "schedule" | "zones" | "overview") => void;

type DirectoryProps = {
  openSalon: OpenSalon;
  start: (id: string) => void;
  cameras: Camera[];
  tenants: TenantSummary[];
  refresh: () => void;
  ready: boolean;
};
export function AdminPanel({ openSalon, start, cameras, tenants, refresh, ready }: DirectoryProps) {
  const [query, search] = useState("");
  const [selected, setSelected] = useState<TenantDetail | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [error, setError] = useState("");
  const [filter, selectFilter] = useState("all");
  const request = useRef(0);
  async function detail(id: string) {
    const current = ++request.current;
    setError("");
    try {
      const item = await adminApi.getTenant(id);
      if (current === request.current) setSelected(item);
    } catch {
      if (current === request.current) setError("Не удалось открыть карточку. Повторите попытку.");
    }
  }
  const rows = tenants.map((t) => ({ t, info: readiness(t, cameras) }));
  const filters = [
    { id: "all", label: "Все", test: () => true },
    {
      id: "setup",
      label: "В настройке",
      test: ({ t, info }: (typeof rows)[number]) =>
        t.is_active && t.slug !== "legacy" && (!info.count || info.steps.slice(1, 5).some((s) => !s.done)),
    },
    { id: "fault", label: "Без связи", test: ({ info }: (typeof rows)[number]) => info.noSignal },
    {
      id: "notifications",
      label: "Доставка не проверена",
      test: ({ t, info }: (typeof rows)[number]) =>
        t.is_active && t.slug !== "legacy" && (!info.shift || info.verified < info.shift),
    },
    { id: "ready", label: "В работе", test: ({ info }: (typeof rows)[number]) => info.ready },
  ];
  const searchText = query.trim().toLowerCase();
  const visible = rows
    .filter(filters.find((x) => x.id === filter)!.test)
    .filter(({ t }) => (t.name + " " + t.slug).toLowerCase().includes(searchText));
  return (
    <div className="space-y-4">
      <div className="row flex-wrap gap-3">
        <h2 className="text-xl font-bold">Подключение салонов</h2>
        <button className="cta" onClick={() => setShowCreate(true)}>
          <Plus size={17} />
          Новый салон
        </button>
      </div>
      {error && (
        <div role="alert" className="notice err">
          {error}
        </div>
      )}
      <section className="directory">
        <div className="p-4 space-y-3">
          <label className="directorySearch">
            <Search size={18} />
            <input
              aria-label="Поиск салона"
              placeholder="Найти салон по названию или коду"
              value={query}
              onChange={(e) => search(e.target.value)}
            />
          </label>
          <div className="directoryFilters">
            {filters.map((f) => (
              <button key={f.id} aria-pressed={filter === f.id} onClick={() => selectFilter(f.id)}>
                {f.label} <b>{ready ? rows.filter(f.test).length : "—"}</b>
              </button>
            ))}
          </div>
        </div>
        <div className="branchRow branchLegend">
          <span>Салон</span>
          <span>Камеры в сети</span>
          <span>Проверки</span>
          <span>Чаты смены</span>
          <span>Доступы</span>
        </div>
        {!ready ? (
          <p className="p-6 muted">Загружаем состояние салонов…</p>
        ) : visible.length === 0 ? (
          <p className="p-6 muted">Нет подходящих салонов.</p>
        ) : (
          visible.map(({ t, info }) => (
            <div className="branchRow" key={t.id}>
              <button onClick={() => detail(t.id)} className="branchName">
                <strong>{t.name}</strong>
                <small>
                  {t.slug} · {t.timezone}
                </small>
              </button>
              <div>
                <b className={info.noSignal ? "err" : ""}>
                  {info.online} из {info.count}
                </b>
                <small>{info.noSignal ? "Есть сбой" : "Камеры"}</small>
              </div>
              <div>
                <b className={info.ready ? "good" : ""}>{info.status}</b>
                <small>{info.steps.filter((x) => x.done).length} из 6 шагов</small>
              </div>
              <div>
                <b>{info.shift ? info.verified + " из " + info.shift : "Нет чата"}</b>
                <small>{info.shift ? "Доставка" : "Смена"}</small>
              </div>
              <div>
                <b>{t.owner_keys ? "Ключ выдан" : "Нет ключа"}</b>
                <small>Владелец</small>
              </div>
              <div className="branchLinks">
                <button
                  className="square"
                  title="Открыть доступы"
                  aria-label={"Доступы · " + t.name}
                  onClick={() => detail(t.id)}
                >
                  <Settings2 size={16} />
                </button>
                {t.slug !== "legacy" && t.is_active && (
                  <button className="outlineBtn" onClick={() => start(t.id)}>
                    {info.ready ? <CheckCircle2 size={15} /> : <PlayCircle size={15} />}Настроить
                  </button>
                )}
              </div>
            </div>
          ))
        )}
      </section>
      <NetworkStats />
      <SetupGuide />
      {selected && (
        <TenantDetailDialog
          tenant={selected}
          onClose={() => setSelected(null)}
          openSalon={openSalon}
          onRefresh={() => {
            refresh();
            setSelected(null);
          }}
        />
      )}
      {showCreate && (
        <CreateTenantDialog
          onClose={() => setShowCreate(false)}
          onCreated={(id) => {
            setShowCreate(false);
            start(id);
          }}
        />
      )}
    </div>
  );
}

function NetworkStats() {
  const [stats, setStats] = useState<GlobalStats | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  async function load() {
    if (loading) return;
    setLoading(true);
    setFailed(false);
    try {
      setStats(await adminApi.stats());
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }
  return (
    <details
      className="glass-card p-4"
      onToggle={(event) => {
        if (event.currentTarget.open) void load();
      }}
    >
      <summary className="text-sm font-medium">Статистика сети</summary>
      <div className="mt-3">
        {failed ? (
          <div className="row text-sm err" role="alert">
            Не удалось загрузить статистику.
            <button type="button" className="link" onClick={load}>
              Повторить
            </button>
          </div>
        ) : loading || !stats ? (
          <p role="status" className="text-sm muted">
            Загружаем статистику…
          </p>
        ) : (
          <StatsCards stats={stats} />
        )}
      </div>
    </details>
  );
}

function StatsCards({ stats }: { stats: GlobalStats }) {
  const cards = [
    { label: "Салоны", value: `${stats.active_tenants}/${stats.total_tenants}`, sub: "активных" },
    { label: "Пользователи", value: stats.total_users, sub: "" },
    { label: "Агенты", value: `${stats.agents_online}/${stats.total_agents}`, sub: "онлайн" },
    { label: "Визиты", value: stats.total_visits_today, sub: "сегодня" },
    { label: "Алерты", value: stats.total_alerts_today, sub: "сегодня" },
  ];

  return (
    <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 lg:gap-3">
      {cards.map((c) => (
        <div key={c.label} className="glass-card p-4">
          <div className="text-xs" style={{ color: "var(--text-muted)" }}>
            {c.label}
          </div>
          <div className="text-2xl font-bold mt-1" style={{ color: "var(--text)" }}>
            {c.value}
          </div>
          {c.sub && (
            <div className="text-[11px]" style={{ color: "var(--text-muted)" }}>
              {c.sub}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

function CreateTenantDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (id: string) => void;
}) {
  const [name, setName] = useState(""),
    [slug, setSlug] = useState<string>(),
    [tz, setTz] = useState("Europe/Moscow");
  const [opening, openAt] = useState("10:00"),
    [closing, closeAt] = useState("22:00");
  const [closed, pause] = useState(true),
    [loading, setLoading] = useState(false),
    [error, setError] = useState("");
  const code =
    slug ??
    name
      .toLowerCase()
      .trim()
      .replace(/[^a-zа-яё0-9]+/gi, "-")
      .slice(0, 64)
      .replace(/-+$/, "");
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    if (loading) return;
    const end = closing === "00:00" ? "24:00" : closing;
    if (!code.trim()) return setError("Укажите код салона в дополнительных настройках.");
    if (!opening || !closing || end <= opening)
      return setError("Проверьте начало и конец смены. Ночную смену можно разделить по дням в расписании.");
    try {
      new Intl.DateTimeFormat("ru", { timeZone: tz });
    } catch {
      return setError("Укажите часовой пояс из списка.");
    }
    setLoading(true);
    setError("");
    try {
      const hours = {
        timezone: tz,
        closed,
        schedule: Object.fromEntries(Array.from({ length: 7 }, (_, i) => [String(i), [[opening, end]]])),
      };
      const created = await adminApi.createTenant({
        name: name.trim(),
        slug: code,
        plan: String(fd.get("plan")),
        max_cameras: Number(fd.get("max")),
        contact_email: String(fd.get("email") || "") || undefined,
        hours,
      });
      onCreated(created.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось создать салон");
      setLoading(false);
    }
  }
  return (
    <Dialog.Root
      open
      onOpenChange={(v) => {
        if (!v && !loading) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 modal-backdrop" />
        <Dialog.Content className="fixed z-50 top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[95vw] max-w-lg max-h-[92dvh] overflow-y-auto glass-card p-5 shadow-2xl">
          <form onSubmit={save} className="form">
            <Dialog.Title className="font-bold text-xl">Новый салон</Dialog.Title>
            <Dialog.Description className="muted text-sm">
              У каждого салона свои камеры, правила и получатели уведомлений.
            </Dialog.Description>
            <label>
              Название салона
              <input
                autoFocus
                required
                maxLength={255}
                placeholder="Например, Вай Тай Тверская"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
            <label>
              Часовой пояс
              <input required list="new-point-tz" value={tz} onChange={(e) => setTz(e.target.value)} />
            </label>
            <datalist id="new-point-tz">
              {[
                "Europe/Kaliningrad",
                "Europe/Moscow",
                "Europe/Samara",
                "Asia/Yekaterinburg",
                "Asia/Omsk",
                "Asia/Novosibirsk",
                "Asia/Krasnoyarsk",
                "Asia/Irkutsk",
                "Asia/Yakutsk",
                "Asia/Vladivostok",
                "Asia/Magadan",
                "Asia/Kamchatka",
              ].map((x) => (
                <option key={x} value={x} />
              ))}
            </datalist>
            <div className="grid grid-cols-2 gap-3">
              <label>
                Открытие
                <input required type="time" value={opening} onChange={(e) => openAt(e.target.value)} />
              </label>
              <label>
                Закрытие
                <input required type="time" value={closing} onChange={(e) => closeAt(e.target.value)} />
              </label>
            </div>
            <small className="muted">
              Ежедневно по местному времени. Выходные и перерывы можно добавить в расписании.
            </small>
            <label className="setupPause">
              <input type="checkbox" checked={closed} onChange={(e) => pause(e.target.checked)} />
              <span>
                Приостановить проверки до запуска
                <small>Снимки будут поступать. Включите проверки в расписании после разметки.</small>
              </span>
            </label>
            <details>
              <summary>Дополнительные настройки</summary>
              <div className="form mt-3">
                <label>
                  Код салона
                  <input value={code} maxLength={64} onChange={(e) => setSlug(e.target.value)} />
                </label>
                <label>
                  Контактный email
                  <input name="email" type="email" maxLength={255} />
                </label>
                <label>
                  Тариф
                  <select name="plan" defaultValue="pro">
                    <option value="free">Free</option>
                    <option value="pro">Pro</option>
                    <option value="enterprise">Enterprise</option>
                  </select>
                </label>
                <label>
                  Лимит камер
                  <input type="number" name="max" min="1" defaultValue={8} required />
                </label>
              </div>
            </details>
            {error && (
              <div role="alert" className="err">
                {error}
              </div>
            )}
            <div className="actions">
              <button type="submit" className="cta" disabled={loading || !name.trim()}>
                {loading ? "Создаём…" : "Создать и настроить"}
                <ArrowRight size={16} />
              </button>
              <Dialog.Close asChild>
                <button type="button" className="outlineBtn" disabled={loading}>
                  Отмена
                </button>
              </Dialog.Close>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function TenantDetailDialog({
  tenant,
  onClose,
  onRefresh,
  openSalon,
}: {
  openSalon: OpenSalon;
  tenant: TenantDetail;
  onClose: () => void;
  onRefresh: () => void;
}) {
  const guard = usePersonalKeyGuard();
  const [visible, reveal] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showAddUser, setShowAddUser] = useState(false);
  const [confirmRegen, setConfirmRegen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const copyKey = async () => {
    try {
      await navigator.clipboard.writeText(tenant.api_key);
    } catch {
      window.prompt("Скопируйте технический ключ", tenant.api_key);
      return;
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleRegenerate = async () => {
    await adminApi.regenerateKey(tenant.id);
    setConfirmRegen(false);
    reveal(false);
    onRefresh();
  };

  const handleDeleteTenant = async () => {
    await adminApi.deleteTenant(tenant.id);
    onClose();
    onRefresh();
  };

  const handleDeleteUser = async (userId: string) => {
    const user = tenant.users.find((x) => x.id === userId);
    if (
      !confirm(
        user?.telegram_role
          ? `Отозвать доступ «${user.name}» к салону «${tenant.name}» и отключить чаты, привязанные через этот ключ?`
          : "Удалить доступ пользователя к этому салону?",
      )
    )
      return;
    await adminApi.deleteUser(tenant.id, userId);
    onRefresh();
  };

  return (
    <Dialog.Root
      open
      onOpenChange={(open) => {
        if (!open) guard.requestClose(onClose);
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 modal-backdrop" />
        <Dialog.Content className="fixed z-50 top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[95vw] max-w-2xl max-h-[85vh] overflow-y-auto glass-card p-6 shadow-2xl space-y-4">
          <div className="flex items-center justify-between">
            <Dialog.Title className="text-lg font-bold">{tenant.name}</Dialog.Title>
            <Dialog.Description className="sr-only">Доступы и настройки салона</Dialog.Description>
            <Dialog.Close asChild>
              <button
                className="p-1.5 rounded-lg hover:bg-[var(--surface-2)] transition-colors"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={18} />
              </button>
            </Dialog.Close>
          </div>

          {tenant.slug !== "legacy" && tenant.is_active && (
            <PersonalKey tenant={tenant} guard={guard} finish={onRefresh} />
          )}
          <div className="space-y-4" inert={guard.locked}>
            <details className="glass-card-sm p-3">
              <summary className="cursor-pointer text-xs text-slate-500">
                Технический ключ салона для интеграций
              </summary>
              <div className="flex items-center gap-2 flex-wrap">
                <code className="flex-1 font-mono text-sm break-all min-w-0" style={{ color: "var(--accent)" }}>
                  {visible ? tenant.api_key : "••••••••••••••••"}
                </code>
                <button className="link" onClick={() => reveal(!visible)}>
                  {visible ? "Скрыть" : "Показать"}
                </button>
                <button
                  onClick={copyKey}
                  className="flex items-center gap-1 text-xs shrink-0 p-1.5 rounded-lg hover:bg-[var(--surface-2)] transition-colors"
                  style={{ color: "var(--text-muted)" }}
                >
                  <Copy size={12} />
                  {copied ? "Скопировано" : "Копировать"}
                </button>
                <button
                  onClick={() => setConfirmRegen(true)}
                  className="flex items-center gap-1 text-xs shrink-0 p-1.5 rounded-lg hover:bg-[rgba(255,59,92,0.1)] transition-colors"
                  style={{ color: "var(--red)" }}
                >
                  <Key size={12} />
                  Заменить
                </button>
              </div>
            </details>

            {/* Telegram Setup */}
            <div className="actions">
              <button className="cta" onClick={() => openSalon(tenant.id, "notifications")}>
                <Send size={16} />
                Telegram
              </button>
              <button className="outlineBtn" onClick={() => openSalon(tenant.id, "cameras")}>
                Камеры
              </button>
              <button className="outlineBtn" onClick={() => openSalon(tenant.id, "zones")}>
                Зоны
              </button>
              <button className="outlineBtn" onClick={() => openSalon(tenant.id, "schedule")}>
                Расписание
              </button>
            </div>

            {/* Confirm regeneration */}
            {confirmRegen && (
              <div
                className="glass-card-sm p-3 flex items-center gap-3"
                style={{ borderColor: "rgba(255,59,92,0.3)" }}
              >
                <AlertTriangle size={16} style={{ color: "var(--red)" }} className="shrink-0" />
                <p className="text-xs flex-1" style={{ color: "var(--text)" }}>
                  Перегенерировать ключ? Все агенты потеряют доступ!
                </p>
                <button
                  onClick={handleRegenerate}
                  className="text-xs px-3 py-1 rounded-lg font-medium"
                  style={{ background: "rgba(255,59,92,0.15)", color: "var(--red)" }}
                >
                  Да
                </button>
                <button
                  onClick={() => setConfirmRegen(false)}
                  className="text-xs px-3 py-1 rounded-lg"
                  style={{ color: "var(--text-muted)" }}
                >
                  Нет
                </button>
              </div>
            )}

            {/* Delete tenant */}
            {!confirmDelete ? (
              <button
                onClick={() => setConfirmDelete(true)}
                className="flex items-center gap-1.5 text-xs transition-colors p-1.5 rounded-lg hover:bg-[rgba(255,59,92,0.1)]"
                style={{ color: "var(--red)" }}
              >
                <Trash2 size={12} />
                Удалить салон
              </button>
            ) : (
              <div
                className="glass-card-sm p-3 flex items-center gap-3"
                style={{ borderColor: "rgba(255,59,92,0.3)" }}
              >
                <AlertTriangle size={16} style={{ color: "var(--red)" }} className="shrink-0" />
                <p className="text-xs flex-1" style={{ color: "var(--text)" }}>
                  Удалить {tenant.name}? Все данные (камеры, визиты, зоны) будут удалены!
                </p>
                <button
                  onClick={handleDeleteTenant}
                  className="text-xs px-3 py-1 rounded-lg font-medium"
                  style={{ background: "rgba(255,59,92,0.15)", color: "var(--red)" }}
                >
                  Да
                </button>
                <button
                  onClick={() => setConfirmDelete(false)}
                  className="text-xs px-3 py-1 rounded-lg"
                  style={{ color: "var(--text-muted)" }}
                >
                  Нет
                </button>
              </div>
            )}

            {/* Agents */}
            <div>
              <h4 className="text-sm font-medium mb-2">Агенты ({tenant.agents.length})</h4>
              {tenant.agents.length === 0 ? (
                <p className="text-xs" style={{ color: "var(--text-muted)" }}>
                  Нет подключенных агентов
                </p>
              ) : (
                <div className="space-y-1">
                  {tenant.agents.map((a) => (
                    <div key={a.id} className="flex items-center gap-3 glass-card-sm p-2.5 text-xs">
                      <div
                        className="w-2 h-2 rounded-full shrink-0"
                        style={{ background: a.status === "online" ? "var(--green)" : "var(--red)" }}
                      />
                      <span className="truncate">{a.agent_name || a.id}</span>
                      <span className="hidden sm:inline truncate" style={{ color: "var(--text-muted)" }}>
                        {a.hostname}
                      </span>
                      <span className="ml-auto shrink-0 font-mono" style={{ color: "var(--text-muted)" }}>
                        {a.cameras_count} cam
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Users */}
            <div>
              <div className="flex items-center justify-between mb-2">
                <h4 className="text-sm font-medium">Пользователи ({tenant.users.length})</h4>
                <button
                  onClick={() => setShowAddUser(true)}
                  className="text-xs flex items-center gap-1 transition-colors"
                  style={{ color: "var(--accent)" }}
                >
                  <Plus size={12} />
                  Добавить
                </button>
              </div>
              <div className="space-y-1">
                {tenant.users.map((u) => (
                  <div
                    key={u.id}
                    className="flex items-center gap-3 glass-card-sm p-2.5 text-xs flex-wrap sm:flex-nowrap"
                  >
                    <span className="truncate">{u.telegram_role ? u.name : u.email}</span>
                    <span className="hidden sm:inline" style={{ color: "var(--text-muted)" }}>
                      {u.telegram_role ? "Личный ключ" : u.name}
                    </span>
                    <span className="rounded-lg px-2 py-0.5 text-[10px] uppercase font-mono glass-card-sm">
                      {u.telegram_role ? roleLabels[u.telegram_role] : u.role}
                    </span>
                    <button
                      onClick={() => handleDeleteUser(u.id)}
                      className="ml-auto p-1 rounded-lg hover:bg-[rgba(255,59,92,0.1)] transition-colors shrink-0"
                      style={{ color: "var(--text-muted)" }}
                      title={u.telegram_role ? "Отозвать ключ" : "Удалить пользователя"}
                    >
                      {u.telegram_role ? "Отозвать ключ" : <Trash2 size={12} />}
                    </button>
                  </div>
                ))}
              </div>
            </div>

            {showAddUser && (
              <AddUserForm
                tenantId={tenant.id}
                onClose={() => setShowAddUser(false)}
                onCreated={() => {
                  setShowAddUser(false);
                  onRefresh();
                }}
              />
            )}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function AddUserForm({
  tenantId,
  onClose,
  onCreated,
}: {
  tenantId: string;
  onClose: () => void;
  onCreated: () => void;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState("admin");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const handle = async (e: FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError("");
    try {
      await adminApi.createUser(tenantId, { email, password, name, role });
      onCreated();
    } catch {
      setError("Ошибка создания пользователя");
    } finally {
      setLoading(false);
    }
  };

  return (
    <form onSubmit={handle} className="space-y-2 glass-card-sm p-3 mt-2">
      <div className="text-xs font-medium">Новый пользователь</div>
      <input
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        placeholder="Email"
        type="email"
        className="w-full glass-input px-3 py-2 text-sm"
      />
      <input
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder="Имя"
        className="w-full glass-input px-3 py-2 text-sm"
      />
      <input
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        placeholder="Пароль"
        type="password"
        className="w-full glass-input px-3 py-2 text-sm"
      />
      <select
        value={role}
        onChange={(e) => setRole(e.target.value)}
        className="w-full glass-input px-3 py-2 text-sm"
      >
        <option value="admin">Администратор салона</option>
        <option value="viewer">Только просмотр</option>
      </select>
      {error && (
        <div className="flex items-center gap-1 text-[11px]" style={{ color: "var(--red)" }}>
          <AlertTriangle size={10} />
          {error}
        </div>
      )}
      <div className="flex gap-2">
        <button
          type="button"
          onClick={onClose}
          className="flex-1 rounded-xl py-1.5 text-xs glass-card-sm"
          style={{ color: "var(--text-muted)" }}
        >
          Отмена
        </button>
        <button
          type="submit"
          disabled={loading || !email || !password}
          className="flex-1 rounded-xl py-1.5 text-xs font-medium disabled:opacity-50"
          style={{ background: "var(--accent)", color: "#ffffff" }}
        >
          Создать
        </button>
      </div>
    </form>
  );
}

function SetupGuide() {
  const [open, setOpen] = useState(false);

  return (
    <div className="glass-card p-4 space-y-2">
      <button onClick={() => setOpen(!open)} className="flex items-center justify-between w-full text-left">
        <span className="text-sm font-medium">Настройка платформы</span>
        <ChevronDown
          size={16}
          style={{
            color: "var(--text-muted)",
            transform: open ? "rotate(180deg)" : "none",
            transition: "transform 0.2s",
          }}
        />
      </button>

      {open && (
        <div className="text-[11px] leading-relaxed space-y-4 pt-2" style={{ color: "var(--text-dim)" }}>
          <ol className="list-decimal ml-4 space-y-2 text-sm">
            <li>
              Создайте салон или откройте его карточку. Нажмите «Выдать личный ключ», введите имя и выберите
              роль для уведомлений. Передайте ключ владельцу лично.
            </li>
            <li>
              Выберите камеры, регистратор и каналы. После первого снимка отметьте зоны входа, ресепшена и
              места за стойкой.
            </li>
            <li>Укажите местное время смены и перерывы. Проверьте пороги в «Красной книге».</li>
            <li>
              Владелец входит по своему ключу и нажимает «Подключить Telegram». Для группы смены создайте
              отдельное приглашение в «Уведомлениях».
            </li>
          </ol>
          <details>
            <summary className="cursor-pointer">Подключение через старый клиент Hik-Connect</summary>
            <HikConnectSetup />
          </details>
        </div>
      )}
    </div>
  );
}

function HikConnectSetup() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [region, setRegion] = useState("ru");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<{ connected: boolean; cameras_found: number } | null>(null);
  const [error, setError] = useState("");

  const handleConnect = async () => {
    if (!email || !password) return;
    setLoading(true);
    setError("");
    setResult(null);
    try {
      const data = await hikconnectApi.connect(email, password, region);
      setResult({ connected: data.connected, cameras_found: data.cameras_found });
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Ошибка подключения");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="glass-card-sm p-2.5 space-y-2">
      <div className="grid grid-cols-2 gap-2">
        <input
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="Email / телефон"
          className="glass-input px-2 py-1.5 text-[11px]"
        />
        <input
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Пароль"
          type="password"
          className="glass-input px-2 py-1.5 text-[11px]"
        />
      </div>
      <div className="flex gap-2">
        <select
          value={region}
          onChange={(e) => setRegion(e.target.value)}
          className="glass-input px-2 py-1.5 text-[11px] flex-1"
          style={{ color: "var(--text)", background: "var(--surface-2)" }}
        >
          <option value="eu">Европа (EU)</option>
          <option value="ru">Россия (RU)</option>
          <option value="us">США (US)</option>
          <option value="cn">Китай (CN)</option>
          <option value="sg">Сингапур (SG)</option>
        </select>
        <button
          onClick={handleConnect}
          disabled={loading || !email || !password}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[11px] font-medium disabled:opacity-40"
          style={{ background: "var(--accent)", color: "#ffffff" }}
        >
          {loading ? (
            "..."
          ) : (
            <>
              <Cloud size={12} /> Войти
            </>
          )}
        </button>
      </div>
      {result && (
        <div className="text-[11px] flex items-center gap-1.5" style={{ color: "var(--green)" }}>
          <span className="w-2 h-2 rounded-full" style={{ background: "var(--green)" }} />
          Подключено! Найдено камер: {result.cameras_found}
        </div>
      )}
      {error && (
        <div className="text-[11px]" style={{ color: "var(--red)" }}>
          {error}
        </div>
      )}
    </div>
  );
}
