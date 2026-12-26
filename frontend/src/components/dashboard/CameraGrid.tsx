"use client";
import { useState, useEffect, useRef } from "react";
import {
  ArrowUpRight,
  CheckCircle2,
  CircleAlert,
  ChevronRight,
  Cloud,
  Loader2,
  LockKeyhole,
  MapPin,
  Maximize,
  Plus,
  RefreshCw,
  Trash2,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import {
  camerasApi,
  errorMessage,
  hikconnectApi,
  req,
  type Camera as CameraInfo,
  type HikCamera,
  type HikDevice,
} from "@/lib/api";
import { clock, deskDuration, type Salon } from "@/lib/pilot";
import toast from "react-hot-toast";
import { Modal } from "./OverviewPanel";
import { PictureFrame, usePreview } from "./Picture";
type CameraPreset = "hikvision" | "dahua" | "custom";
const PRESETS: { id: CameraPreset; label: string; desc: string }[] = [
  { id: "hikvision", label: "Hikvision", desc: "Hik-Connect / iVMS" },
  { id: "dahua", label: "Dahua", desc: "gDMSS / SmartPSS" },
  { id: "custom", label: "Другая", desc: "Ручной ввод RTSP URL" },
];
const health: Record<string, string> = {
  online: "Онлайн",
  connecting: "Подключение",
  timeout: "Ждём свежий снимок",
  encrypted: "Шифрование",
  unreachable: "Нет доступа",
  offline: "Офлайн",
  unknown: "Статус неизвестен",
};
const analysis: Record<string, string> = {
  ready: "Анализ активен",
  zones_only: "ИИ определяет людей",
  starting: "Запуск анализа",
  error: "Ошибка анализа",
  unavailable: "Анализ недоступен",
};
function status(cam: CameraInfo) {
  if (cam.stream_status === "timeout" && cam.hik_channel_online) return "В сети · нет снимка";
  return cam.stream_status === "timeout" && cam.last_error?.includes("OPEN000555")
    ? "Снимок не получен"
    : health[cam.stream_status || ""] || "Нет связи";
}
function DeskChecks({ activity }: { activity: NonNullable<CameraInfo["reception_activity"]> }) {
  const { occupied, uncertain, not_seen, pauses, window_minutes } = activity;
  const total = occupied + uncertain + not_seen;
  if (!total) return null;
  const parts = [
    { label: "Виден", count: occupied, color: "bg-emerald-500" },
    { label: "Неясно", count: uncertain, color: "bg-slate-300" },
    { label: "Не виден", count: not_seen, color: "bg-amber-500" },
  ];
  return (
    <div className="mt-1 w-full border-t border-slate-100 pt-2 tabular-nums">
      <div className="flex flex-wrap justify-between gap-x-2">
        <strong>Сотрудник в кадре · {window_minutes} мин</strong>
        <div>Кадров {total} · пауз {pauses}</div>
      </div>
      <div className="my-2 flex h-1.5 overflow-hidden rounded-full" aria-hidden="true">
        {parts.map(({ label, count, color }) => (
          <div key={label} className={color} style={{ width: (100 * count) / total + "%" }} />
        ))}
      </div>
      <div className="flex flex-wrap justify-between gap-x-2 text-xs">
        {parts.map(({ label, count, color }) => (
          <div key={label} className="flex items-center gap-1">
            <i aria-hidden="true" className={`size-2 rounded-full ${color}`} />
            {label} <b>{count}</b>
          </div>
        ))}
      </div>
    </div>
  );
}

function deskStatus(cam: CameraInfo) {
  const timer = cam.reception_timer;
  if (!timer) return null;
  if (
    timer.state === "paused" ||
    cam.stream_status !== "online" ||
    cam.analysis_active === false ||
    cam.rules_active === false
  ) {
    return { title: "Отсчёт на паузе", note: "Нет свежих проверок. Время без наблюдений не учитывается." };
  }
  if (timer.state === "occupied") {
    return { title: "Сотрудник в кадре", note: "ИИ видит сотрудника у стойки. Отсчёт отсутствия не идёт." };
  }
  if (timer.state === "uncertain") {
    return {
      title: "Стойка может быть занята",
      note: "ИИ не уверен, есть ли сотрудник у стойки. Отсчёт отсутствия не идёт.",
    };
  }
  const { observed_sec: seconds, threshold_sec: threshold, samples } = timer;
  if (![seconds, threshold, samples].every((v) => Number.isFinite(v) && v >= 0)) return null;
  const elapsed = deskDuration(Math.floor(seconds));
  const confirmed = timer.state === "confirmed";
  const reason = confirmed
    ? "ИИ не видит сотрудника за стойкой. Время без снимков не учитывается."
    : seconds < threshold
      ? "Сотрудника не видно. Для замечания нужен весь интервал без сотрудника."
      : "Для подтверждения нужны новые проверки.";
  return {
    title: confirmed ? "Порог достигнут" : "Идёт отсчёт",
    note: reason,
    progress: confirmed
      ? `${elapsed} · проверок ${samples}`
      : `${elapsed} из ${deskDuration(Math.floor(threshold))} · проверок ${samples}`,
    badge: elapsed,
  };
}

// Stream status changes on every retry. It must not move a card under a tap.
function cameraRank(c: CameraInfo) {
  if (/ресеп[шц]|рецеп[шц]|стойк|reception|resep|front[ -]?desk/i.test(c.name)) return 0;
  if (/вход|entrance|vhod/i.test(c.name)) return 1;
  if (/ожидан|waiting/i.test(c.name)) return 2;
  return 3;
}
function cameraOrder(a: CameraInfo, b: CameraInfo) {
  return (
    cameraRank(a) - cameraRank(b) ||
    Number(!!b.hik_serial) - Number(!!a.hik_serial) ||
    (a.hik_channel || 0) - (b.hik_channel || 0) ||
    a.id.localeCompare(b.id)
  );
}

function CameraTile({
  cam,
  name,
  timezone,
  opened,
  expand,
  remove,
}: {
  cam: CameraInfo;
  name: string;
  timezone: string;
  opened: boolean;
  expand: (id: string) => void;
  remove?: (cam: CameraInfo) => Promise<void>;
}) {
  const tile = useRef<HTMLButtonElement>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (!tile.current || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(([entry]) => setNear(entry.isIntersecting), {
      rootMargin: "360px 0px",
    });
    observer.observe(tile.current);
    return () => observer.disconnect();
  }, []);
  const path = cam.last_frame_at ? "/cameras/" + encodeURIComponent(cam.id) + "/snapshot" : undefined;
  const image = usePreview(path, cam.last_frame_at, !near && !opened);
  const title = cam.name || cam.id;
  const online = cam.stream_status === "online";
  const label = image.failed && online ? (image.src ? "Предыдущий кадр" : "Нет снимка") : status(cam);
  const desk = deskStatus(cam);
  const badge = !image.failed && desk?.badge;
  const problem = cam.last_error?.includes("OPEN000556")
    ? "OPEN000556 · Hik-Connect не выдал новый снимок. Просмотр видео при этом может работать."
    : cam.last_error || (image.failed && "Не удалось обновить снимок в кабинете.");
  const diagnosis = !online
    ? "Проверка приостановлена"
    : !cam.analysis_active && ["ready", "zones_only"].includes(cam.analysis_status || "")
      ? "Нет свежего результата ИИ"
      : analysis[cam.analysis_status || "starting"];
  const note = !online
    ? "Ждём свежий кадр. Баллы за сбой не снимаются."
    : cam.rules_active && cam.last_rule_check_at
      ? "Красная книга · последняя проверка " + clock(cam.last_rule_check_at, timezone, true)
      : cam.zones_configured === false
        ? "Чтобы проверять правила, разметьте зоны камеры."
        : "Сейчас нет свежих проверок Красной книги.";
  return (
    <>
      <button className="lens" ref={tile} aria-haspopup="dialog" onClick={() => expand(cam.id)}>
        <PictureFrame image={image} />
        <div className="lensInfo">
          <span className="onlineTag">
            <i className={online && !image.failed ? "ok" : "off"} />
            {badge ? (
              <span className="deskTimer" aria-label={`${label} · Стойка · ${desk?.progress}`}>
                <span>Стойка </span>
                {badge}
              </span>
            ) : (
              <span>{label}</span>
            )}
          </span>
          <time dateTime={image.stamp}>{clock(image.stamp, timezone, true)}</time>
        </div>
        <div className="caption">
          <div>
            <strong>{title}</strong>
            <span>{name}</span>
          </div>
          <Maximize size={17} />
        </div>
      </button>
      {opened && (
        <Modal wide title={title} close={() => expand("")}>
          <div className="cameraInspect">
            <div className="evidence">
              <PictureFrame image={image} />
            </div>
            <div className="row">
              <strong title={name}>{name}</strong>
              <span>{label}</span>
            </div>
            <div className="cameraDetails muted">
              <span>
                {image.stamp
                  ? "Снимок от " + new Date(image.stamp).toLocaleString("ru", { timeZone: timezone })
                  : image.loading
                    ? "Загрузка снимка…"
                    : "Нет доступного снимка"}
              </span>
              {cam.hik_channel && (
                <span>
                  Канал {cam.hik_channel}
                  {cam.poll_interval_sec && " · Интервал " + cam.poll_interval_sec + " с"}
                </span>
              )}
            </div>
            {desk && (
              <div className="deskObservation">
                <strong>Стойка · {desk.title}</strong>
                {desk.progress && <span>{desk.progress}</span>}
                <p>{desk.note}</p>
                {cam.reception_activity && <DeskChecks activity={cam.reception_activity} />}
              </div>
            )}
            <div className={"notice cameraDiagnosis" + (!online ? " err" : "")}>
              <strong>{diagnosis}</strong>
              <p>{note}</p>
              {problem && (
                <p className={online ? "snapshotWarning" : undefined}>
                  {problem.replace(/[.\s]+$/, "")}.{" "}
                  {cam.retry_in_sec ? "Повтор через " + cam.retry_in_sec + " с." : ""}
                </p>
              )}
            </div>
          </div>
          {remove && (
            <button className="outlineBtn err" onClick={() => remove(cam)}>
              <Trash2 size={16} /> Отключить камеру
            </button>
          )}
        </Modal>
      )}
    </>
  );
}

type Props = {
  cameras: CameraInfo[];
  compact: boolean;
  full: () => void;
  salons: Salon[];
  salon: string;
  reload: () => void;
  timezone: string;
  admin: boolean;
  ready: boolean;
  onZones?: (cameraId: string) => void;
};
export function CameraGrid({
  cameras,
  compact,
  full,
  salons,
  salon,
  reload,
  timezone,
  admin,
  ready,
  onZones,
}: Props) {
  const [id, expand] = useState(""),
    [adding, add] = useState(false),
    [filter, setFilter] = useState("all");
  const sorted = [...cameras].sort(cameraOrder);
  const list = compact
    ? sorted.slice(0, 3)
    : sorted.filter(
        (c) => c.id === id || filter === "all" || (filter === "online") === (c.stream_status === "online"),
      );
  const locations = new Map(salons.map((s) => [s.id, s]));
  async function remove(cam: CameraInfo) {
    if (!confirm("Отключить камеру «" + cam.name + "» и удалить её зоны из кабинета?")) return;
    try {
      await camerasApi.remove(cam.id);
      expand("");
      reload();
      toast.success("Камера отключена");
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }
  return (
    <section className={compact ? "cameraBlock cameraSummary" : "cameraBlock cameraDirectory"}>
      <div className="row sectionTitle">
        {compact ? (
          <>
            <h2>Камеры</h2>
            <button className="link" onClick={full}>
              Все камеры
              <ChevronRight size={16} />
            </button>
          </>
        ) : (
          <>
            <div className="seg">
              {[
                ["all", "Все"],
                ["online", "Онлайн"],
                ["issues", "Без снимка"],
              ].map(([key, title]) => (
                <button
                  key={key}
                  aria-pressed={filter === key}
                  className={filter === key ? "on" : ""}
                  onClick={() => setFilter(key)}
                >
                  {title}
                </button>
              ))}
            </div>
            {admin && (
              <button className="cta" onClick={() => add(true)}>
                <Plus size={17} />
                Подключить камеру
              </button>
            )}
          </>
        )}
      </div>
      <div className="cameraWall">
        {!ready &&
          !list.length &&
          [0, 1, 2].map((n) => <div key={n} className="lens skeleton" aria-hidden="true" />)}
        {list.map((cam) => {
          const site = locations.get(cam.tenant_id || "");
          return (
            <CameraTile
              key={cam.id}
              cam={cam}
              name={site?.name || cam.location_id?.split("/").pop() || ""}
              timezone={site?.timezone || timezone}
              opened={id === cam.id}
              expand={expand}
              remove={admin ? remove : undefined}
            />
          );
        })}
      </div>
      {ready && list.length === 0 && (
        <div className="sheet empty">
          Нет камер для этого фильтра.{" "}
          {admin && (
            <button className="link" onClick={() => add(true)}>
              Подключить камеру
              <ArrowUpRight size={16} />
            </button>
          )}
        </div>
      )}
      {adding && (
        <AddCameraModal
          salon={salon}
          salons={salons}
          onClose={() => add(false)}
          onAdded={reload}
          onZones={onZones}
        />
      )}
    </section>
  );
}

type Team = { id: string; requests_per_sec: number; budget: number; cameras: number };
type ImportChannel = Omit<HikCamera, "status"> & {
  status: HikCamera["status"] | "unknown";
  binding: { tenant_id: string; name: string; enabled: boolean } | null;
};
type Inventory = {
  source: "openapi" | "app";
  cameras: ImportChannel[];
};
type ImportProps = {
  target: Salon;
  salons: Salon[];
  busy: boolean;
  setBusy: (busy: boolean) => void;
  onClose: () => void;
  onImported: () => void;
  onZones?: Props["onZones"];
};
function HikConnectImport(props: ImportProps) {
  const [teams, setTeams] = useState<Team[]>([]);
  const [team, setTeam] = useState("");
  const [device, setDevice] = useState("");
  const [data, setData] = useState<(Inventory & { devices: HikDevice[] }) | null>(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [inventoryChanged, setInventoryChanged] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const opts = { signal: controller.signal };
    async function load() {
      const result = await req<{ teams: Team[] }>("/hikconnect/teams", opts);
      if (controller.signal.aborted) return;
      setTeams(result.teams);
      // The app login remains available when no OpenAPI account is configured.
      const current = team || result.teams[0]?.id || "waithaispa";
      const query = "?team=" + encodeURIComponent(current);
      const [d, c] = await Promise.all([
        req<{ devices: HikDevice[] }>("/hikconnect/devices" + query, opts),
        req<Inventory>("/hikconnect/cameras" + query + "&include_bindings=true", opts),
      ]);
      if (controller.signal.aborted) return;
      setInventoryChanged(false);
      setData({ ...c, devices: d.devices });
      setDevice((previous) =>
        d.devices.some((dev) => dev.serial === previous)
          ? previous
          : d.devices.length === 1
            ? d.devices[0].serial
            : "",
      );
    }
    load().catch((e) => {
      if (!controller.signal.aborted) setError(errorMessage(e));
    });
    return () => controller.abort();
  }, [team, reload]);

  function refresh() {
    setError("");
    setData(null);
    setReload((n) => n + 1);
  }
  const current = team || teams[0]?.id || "waithaispa";
  const account = teams.find((a) => a.id === current);
  // One recorder channel can appear under multiple Hik-Connect area IDs.
  const channels = [
    ...new Map(
      data?.cameras.filter((c) => c.device_serial === device).map((c) => [c.channel_no, c]),
    ).values(),
  ].sort((a, b) => a.channel_no - b.channel_no);
  return (
    <>
      {teams.length > 1 && (
        <label>
          Команда Hik-Connect
          <select
            value={current}
            disabled={props.busy}
            onChange={(e) => {
              setTeam(e.target.value);
              setDevice("");
              setData(null);
              setError("");
            }}
          >
            {teams.map((t) => (
              <option key={t.id} value={t.id}>
                {t.id}
              </option>
            ))}
          </select>
        </label>
      )}
      {error ? (
        <div className="notice err" role="alert">
          {error}
          <button onClick={refresh} className="mt-2">
            <RefreshCw size={14} />
            Повторить запрос
          </button>
        </div>
      ) : !data ? (
        <p className="muted flex items-center gap-2" role="status">
          <Loader2 size={16} className="animate-spin" /> Получаем список камер…
        </p>
      ) : !data.devices.length ? (
        <div className="notice">
          В этой команде нет регистраторов.<button onClick={refresh}>Обновить список</button>
        </div>
      ) : (
        <>
          <label>
            Регистратор
            <select
              value={device}
              disabled={props.busy}
              onChange={(e) => {
                setDevice(e.target.value);
                if (inventoryChanged) refresh();
              }}
            >
              <option value="">Выберите устройство</option>
              {data.devices.map((d) => (
                <option value={d.serial} key={d.serial}>
                  {d.name} · {d.serial}
                </option>
              ))}
            </select>
          </label>
          {device &&
            (channels.length ? (
              <ChannelPicker
                {...props}
                key={device}
                onImported={() => {
                  setInventoryChanged(true);
                  props.onImported();
                }}
                channels={channels}
                account={account}
                team={current}
                snapshots={data.source === "openapi"}
                refresh={refresh}
              />
            ) : (
              <div className="notice">
                У регистратора нет доступных каналов.<button onClick={refresh}>Обновить список</button>
              </div>
            ))}
        </>
      )}
    </>
  );
}

type ChannelResult = { camera: CameraInfo; error?: never } | { camera?: never; error: string };

function ChannelPicker({
  target,
  salons,
  busy,
  setBusy,
  onImported,
  onClose,
  onZones,
  team,
  channels,
  account,
  snapshots,
  refresh,
}: ImportProps & {
  channels: ImportChannel[];
  account?: Team;
  team: string;
  snapshots: boolean;
  refresh: () => void;
}) {
  const [interval, setIntervalSec] = useState("5");
  const [names, setNames] = useState<Record<number, string>>({});
  const [results, setResults] = useState<Record<number, ChannelResult> | null>(null);
  const seconds = Number(interval);
  const valid = Number.isInteger(seconds) && seconds >= 3 && seconds <= 30;
  const free = channels.filter((c) => !c.binding);
  const selected = free.filter((c) => names[c.channel_no] !== undefined);
  const all = selected.length === free.length;
  const load = account && valid ? account.requests_per_sec + selected.length / seconds : 0;
  const excess = account && load > account.budget;
  const nameOf = (c: ImportChannel) => names[c.channel_no]?.trim() || c.name.slice(0, 255);
  const successful = selected.filter((c) => results?.[c.channel_no]?.camera);
  const failed = selected.filter((c) => results?.[c.channel_no]?.error);
  const done = successful.length + failed.length;

  function choose(channels: ImportChannel[]) {
    setNames(Object.fromEntries(channels.map((c) => [c.channel_no, names[c.channel_no] ?? c.name])));
  }

  async function submit(batch: ImportChannel[]) {
    if (busy || !batch.length || !valid) return;
    setBusy(true);
    const next = { ...results };
    for (const c of batch) delete next[c.channel_no];
    setResults({ ...next });
    let changed = false;
    try {
      // Keep requests sequential. Each server-side import rechecks tenant, channel and limits.
      for (const c of batch) {
        const payload = {
          tenant_id: target.id,
          hik_team: team,
          device_serial: c.device_serial,
          channel_no: c.channel_no,
          name: nameOf(c),
          poll_interval_sec: seconds,
          create_only: true,
        };
        try {
          const camera = await hikconnectApi.importCamera(payload);
          next[c.channel_no] = { camera };
          changed = true;
        } catch (e) {
          next[c.channel_no] = { error: errorMessage(e) || "Не удалось подключить канал" };
        }
        setResults({ ...next });
      }
    } finally {
      setBusy(false);
      if (changed) onImported();
    }
  }

  if (results)
    return (
      <>
        <div className="space-y-2" role="status" aria-live="polite">
          <div className="row">
            <strong>
              {busy ? "Подключаем каналы" : failed.length ? "Проверьте результат" : "Камеры добавлены"}
            </strong>
            <span className="muted tabular-nums">
              {done} из {selected.length}
            </span>
          </div>
          <progress
            className="w-full h-2 accent-[var(--accent)]"
            value={done}
            max={selected.length}
            aria-label="Обработано каналов"
          />
          <p className="muted">
            Добавлено {successful.length} · Ошибок {failed.length}
          </p>
        </div>
        <ul className="divide-y divide-[var(--line)] max-h-[34dvh] overflow-y-auto">
          {selected.map((c) => {
            const result = results[c.channel_no];
            const id = result?.camera?.id;
            return (
              <li key={c.channel_no} className="flex items-center gap-2 py-3 flex-wrap">
                {id ? (
                  <CheckCircle2 size={18} className="good" />
                ) : result?.error ? (
                  <CircleAlert size={18} className="err" />
                ) : (
                  <Loader2 className="animate-spin muted" size={16} />
                )}
                <div className="flex-1 min-w-32 break-words">
                  <strong>
                    №{c.channel_no} · {nameOf(c)}
                  </strong>
                  {result?.error && <p className="err text-xs mt-1">{result.error}</p>}
                </div>
                {id && onZones && (
                  <button
                    className="outlineBtn"
                    disabled={busy}
                    onClick={() => {
                      onClose();
                      onZones(id);
                    }}
                  >
                    Разметить зоны
                    <ArrowUpRight size={14} />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        {!busy && successful.length > 0 && (
          <p className="muted">Разметка станет доступна после первого снимка.</p>
        )}
        <div className="row flex-wrap">
          <button className="link" disabled={busy} onClick={refresh}>
            К списку каналов
          </button>
          {!busy &&
            (failed.length ? (
              <button className="cta" onClick={() => submit(failed)}>
                <RefreshCw size={16} />
                Повторить неудачные ({failed.length})
              </button>
            ) : (
              <button className="cta" onClick={onClose}>
                Готово
              </button>
            ))}
        </div>
      </>
    );

  return (
    <>
      <div className="space-y-2">
        <div className="row flex-wrap">
          <strong>
            Каналы · выбрано {selected.length} из {free.length}
          </strong>
          {free.length > 0 && (
            <button className="link" onClick={() => choose(all ? [] : free)}>
              {all ? "Снять выбор" : "Выбрать все"}
            </button>
          )}
        </div>
        <div className="rounded-xl border border-[var(--line)] divide-y divide-[var(--line)] max-h-[30dvh] overflow-y-auto">
          {channels.map((c) => {
            const n = c.channel_no;
            const checked = names[n] !== undefined;
            const bound = c.binding;
            const ownerName =
              bound &&
              (bound.tenant_id === target.id
                ? "Этот салон"
                : salons.find((s) => s.id === bound.tenant_id)?.name || "Другой салон");
            return (
              <div
                key={n}
                className={checked ? "bg-[var(--accent-dim)]" : bound ? "bg-slate-50" : "hover:bg-slate-50"}
              >
                <label
                  className={"row p-3 " + (bound ? "cursor-not-allowed text-slate-500" : "cursor-pointer")}
                >
                  <input
                    type="checkbox"
                    className="shrink-0"
                    disabled={!!bound}
                    checked={checked}
                    onChange={() => {
                      const next = { ...names };
                      if (checked) delete next[n];
                      else next[n] = c.name;
                      setNames(next);
                    }}
                  />
                  <span className="flex-1 min-w-0 break-words">
                    <strong>
                      №{n} · {c.name}
                    </strong>
                    {bound && (
                      <span className="flex gap-1 items-start mt-1 text-xs">
                        <LockKeyhole size={13} />
                        <span>
                          Закреплено · {ownerName} · {bound.name}
                          {!bound.enabled && " · отключена"}
                        </span>
                      </span>
                    )}
                  </span>
                  <span className={"text-xs " + (c.status === "online" ? "good" : "text-slate-500")}>
                    {health[c.status]}
                  </span>
                </label>
                {checked && (
                  <div className="pl-10 pr-3 pb-3">
                    <input
                      type="text"
                      className="w-full"
                      aria-label={"Название камеры на канале " + n}
                      placeholder={c.name}
                      maxLength={255}
                      value={names[n]}
                      onChange={(e) => setNames({ ...names, [n]: e.target.value })}
                    />
                  </div>
                )}
              </div>
            );
          })}
        </div>
        {!free.length && <p className="muted">Все каналы уже закреплены за салонами.</p>}
        {selected.some((c) => c.status !== "online") && (
          <p className="muted">Для каналов без связи анализ начнётся после получения снимка.</p>
        )}
      </div>
      {snapshots && free.length > 0 && (
        <div className="space-y-2">
          <div className="row flex-wrap">
            <label className="row">
              Интервал, с
              <input
                className="w-20"
                type="number"
                step={1}
                min={3}
                max={30}
                value={interval}
                onChange={(e) => setIntervalSec(e.target.value)}
              />
            </label>
            {account && valid && (
              <div className="flex-1 min-w-40" aria-live="polite">
                <div className="row">
                  <small className="break-all">
                    {account.id} · камер {account.cameras} → {account.cameras + selected.length}
                  </small>
                  <strong className="tabular-nums text-xs whitespace-nowrap">
                    {load.toFixed(2)} / {account.budget} зап/с
                  </strong>
                </div>
                <div className="mt-2 h-1.5 rounded-full bg-slate-100 overflow-hidden">
                  <div
                    className={excess ? "h-full bg-amber-500" : "h-full bg-[var(--accent)]"}
                    style={{ width: Math.min(100, (100 * load) / account.budget) + "%" }}
                  />
                </div>
              </div>
            )}
          </div>
          {!valid && (
            <p className="err" role="alert">
              Укажите целое число от 3 до 30 секунд.
            </p>
          )}
          {excess && (
            <p className="text-sm text-amber-800" role="status">
              Нагрузка превысит лимит команды. Снимки будут приходить реже. Увеличьте интервал или выберите
              меньше каналов.
            </p>
          )}
        </div>
      )}
      <div className="row flex-wrap">
        <button className="link" onClick={refresh}>
          <RefreshCw size={15} />
          Обновить список
        </button>
        <button
          className="cta"
          disabled={!selected.length || !valid || busy}
          onClick={() => submit(selected)}
        >
          <Plus size={16} /> Подключить{selected.length > 0 ? " (" + selected.length + ")" : ""}
        </button>
      </div>
    </>
  );
}
function buildRtspUrl(
  preset: CameraPreset,
  ip: string,
  port: string,
  user: string,
  pass: string,
  channel: number,
  stream: "main" | "sub",
): string {
  const auth = user && pass ? `${user}:${pass}@` : "";
  const p = port || "554";

  if (preset === "hikvision") {
    const ch = stream === "main" ? `${channel}01` : `${channel}02`;
    return `rtsp://${auth}${ip}:${p}/Streaming/Channels/${ch}`;
  }
  if (preset === "dahua") {
    const s = stream === "main" ? "0" : "1";
    return `rtsp://${auth}${ip}:${p}/cam/realmonitor?channel=${channel}&subtype=${s}`;
  }
  return "";
}

function AddCameraModal({
  salons,
  salon,
  onClose,
  onAdded,
  onZones,
}: {
  salons: Salon[];
  salon: string;
  onClose: () => void;
  onAdded: () => void;
  onZones?: Props["onZones"];
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  const [owner, setOwner] = useState(salon);
  const target = salons.find((s) => s.id === owner);
  const [mode, setMode] = useState<"rtsp" | "cloud">("cloud");
  const [preset, setPreset] = useState<CameraPreset>("hikvision");
  const [ip, setIp] = useState("");
  const [port, setPort] = useState("554");
  const [user, setUser] = useState("admin");
  const [pass, setPass] = useState("");
  const [channel, setChannel] = useState(1);
  const [stream, setStream] = useState<"main" | "sub">("sub");
  const [customUrl, setCustomUrl] = useState("");
  const [camName, setCamName] = useState("");

  const [locationId, setLocationId] = useState("default");

  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{
    ok: boolean;
    width?: number;
    height?: number;
    fps?: number;
    error?: string;
  } | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const rtspUrl =
    preset === "custom" ? customUrl : buildRtspUrl(preset, ip, port, user, pass, channel, stream);

  const canTest = preset === "custom" ? !!customUrl : !!ip;

  async function handleTest() {
    if (!rtspUrl) return;
    setTesting(true);
    setTestResult(null);
    try {
      const result = await camerasApi.testConnection(rtspUrl);
      setTestResult(result);
      if (result.ok) toast.success(`Подключение OK — ${result.width}x${result.height}`);
      else toast.error(result.error || "Ошибка подключения");
    } catch {
      setTestResult({ ok: false, error: "Ошибка сети" });
    } finally {
      setTesting(false);
    }
  }

  async function handleAdd() {
    const id = "cam-" + crypto.randomUUID();
    const name = camName || `${PRESETS.find((p) => p.id === preset)?.label || ""} CH${channel}`;
    setSubmitting(true);
    try {
      const cam = await camerasApi.add({
        id,
        tenant_id: owner,
        url: rtspUrl,
        name,
        location_id: locationId,
        fps_inference: stream === "sub" ? 10 : 5,
      });
      if (cam.stream_status === "online") {
        toast.success(`Камера «${cam.name}»: кадр получен`);
      } else {
        toast(`Камера «${cam.name}» сохранена. Онлайн только после первого кадра.`);
      }
      onAdded();
      onClose();
    } catch (err: unknown) {
      toast.error(errorMessage(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-label="Подключить камеры"
      style={{ width: mode === "cloud" ? 610 : 545 }}
      onCancel={(event) => {
        event.preventDefault();
        if (!submitting) onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && !submitting) onClose();
      }}
    >
      <div className="form">
        <div className="row">
          <h2>Подключить камеры</h2>
          <button onClick={onClose} disabled={submitting} className="square" aria-label="Закрыть">
            <X size={20} />
          </button>
        </div>
        {salon ? (
          <div className="flex items-center gap-2 min-w-0">
            <MapPin className="text-[var(--accent)]" size={17} />
            <span className="muted">Салон</span>
            <strong className="break-words min-w-0">{target?.name || "Загружаем салон…"}</strong>
          </div>
        ) : (
          <label>
            Салон
            <select value={owner} onChange={(e) => setOwner(e.target.value)} disabled={submitting}>
              <option value="">Выберите салон</option>
              {salons.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="seg">
          <button
            disabled={submitting}
            onClick={() => setMode("cloud")}
            className={mode === "cloud" ? "on" : ""}
            aria-pressed={mode === "cloud"}
          >
            <Cloud size={16} /> Hik-Connect
          </button>
          <button
            disabled={submitting}
            onClick={() => setMode("rtsp")}
            className={mode === "rtsp" ? "on" : ""}
            aria-pressed={mode === "rtsp"}
          >
            <Wifi size={16} /> RTSP
          </button>
        </div>
        {mode === "cloud" &&
          (target ? (
            <HikConnectImport
              key={target.id}
              target={target}
              salons={salons}
              onImported={onAdded}
              onClose={onClose}
              onZones={onZones}
              busy={submitting}
              setBusy={setSubmitting}
            />
          ) : (
            <p className="muted">Выберите салон, чтобы посмотреть доступные каналы.</p>
          ))}
        {mode === "rtsp" && (
          <>
            {/* Preset selector */}
            <div>
              <label className="text-xs font-medium block mb-2" style={{ color: "var(--text-dim)" }}>
                Производитель
              </label>
              <div className="grid grid-cols-3 gap-2">
                {PRESETS.map((p) => (
                  <button
                    key={p.id}
                    onClick={() => {
                      setPreset(p.id);
                      setTestResult(null);
                    }}
                    className="rounded-xl px-3 py-2.5 text-left transition-all"
                    style={{
                      background: preset === p.id ? "var(--accent-dim)" : "var(--surface-2)",
                      color: preset === p.id ? "var(--accent)" : "var(--text-dim)",
                      border: preset === p.id ? "1px solid rgba(0,229,255,0.25)" : "1px solid transparent",
                    }}
                  >
                    <div className="text-sm font-medium">{p.label}</div>
                    <div className="text-[10px] mt-0.5 opacity-60">{p.desc}</div>
                  </button>
                ))}
              </div>
            </div>

            {/* Hikvision / Dahua form */}
            {preset !== "custom" && (
              <div className="space-y-3">
                <div className="grid grid-cols-3 gap-2">
                  <div className="col-span-2">
                    <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                      IP / DDNS адрес камеры
                    </label>
                    <input
                      value={ip}
                      onChange={(e) => {
                        setIp(e.target.value);
                        setTestResult(null);
                      }}
                      placeholder="192.168.1.64 или mysalon.ddns.net"
                      className="w-full glass-input px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                      Порт
                    </label>
                    <input
                      value={port}
                      onChange={(e) => setPort(e.target.value)}
                      placeholder="554"
                      className="w-full glass-input px-3 py-2 text-sm"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                      Логин
                    </label>
                    <input
                      value={user}
                      onChange={(e) => {
                        setUser(e.target.value);
                        setTestResult(null);
                      }}
                      placeholder="admin"
                      className="w-full glass-input px-3 py-2 text-sm"
                    />
                  </div>
                  <div>
                    <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                      Пароль
                    </label>
                    <input
                      type="password"
                      value={pass}
                      onChange={(e) => {
                        setPass(e.target.value);
                        setTestResult(null);
                      }}
                      placeholder="••••••••"
                      className="w-full glass-input px-3 py-2 text-sm"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                      Канал
                    </label>
                    <select
                      value={channel}
                      onChange={(e) => setChannel(parseInt(e.target.value))}
                      className="w-full glass-input px-3 py-2 text-sm"
                      style={{ color: "var(--text)", background: "var(--surface-2)" }}
                    >
                      {[1, 2, 3, 4, 5, 6, 7, 8].map((ch) => (
                        <option key={ch} value={ch}>
                          Канал {ch}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                      Поток
                    </label>
                    <select
                      value={stream}
                      onChange={(e) => setStream(e.target.value as "main" | "sub")}
                      className="w-full glass-input px-3 py-2 text-sm"
                      style={{ color: "var(--text)", background: "var(--surface-2)" }}
                    >
                      <option value="sub">Доп. поток (рек.)</option>
                      <option value="main">Основной поток</option>
                    </select>
                  </div>
                </div>

                {/* Generated URL preview */}
                {ip && (
                  <div className="glass-card-sm p-2.5 rounded-xl">
                    <div
                      className="text-[10px] font-mono break-all"
                      style={{ color: "var(--accent)", opacity: 0.7 }}
                    >
                      {rtspUrl.replace(/:([^@]+)@/, ":****@")}
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* Custom URL input */}
            {preset === "custom" && (
              <div>
                <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                  RTSP URL
                </label>
                <input
                  value={customUrl}
                  onChange={(e) => {
                    setCustomUrl(e.target.value);
                    setTestResult(null);
                  }}
                  placeholder="rtsp://admin:password@192.168.1.64:554/live"
                  className="w-full glass-input px-3 py-2 text-sm font-mono"
                />
              </div>
            )}

            {/* Camera name & ID */}
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                  Название
                </label>
                <input
                  value={camName}
                  onChange={(e) => setCamName(e.target.value)}
                  placeholder="Холл / Вход / Ресепшн"
                  className="w-full glass-input px-3 py-2 text-sm"
                />
              </div>
              <div>
                <label className="text-xs block mb-1" style={{ color: "var(--text-dim)" }}>
                  Локация
                </label>
                <input
                  value={locationId}
                  onChange={(e) => setLocationId(e.target.value)}
                  placeholder="salon-1"
                  className="w-full glass-input px-3 py-2 text-sm"
                />
              </div>
            </div>

            {/* Test button */}
            <button
              onClick={handleTest}
              disabled={!canTest || testing}
              className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl text-sm font-medium transition-all disabled:opacity-40"
              style={{
                background: testResult?.ok ? "rgba(74,222,128,0.12)" : "var(--surface-2)",
                color: testResult?.ok ? "var(--green)" : "var(--text)",
                border: testResult?.ok
                  ? "1px solid rgba(74,222,128,0.3)"
                  : testResult && !testResult.ok
                    ? "1px solid rgba(255,59,92,0.3)"
                    : "1px solid transparent",
              }}
            >
              {testing ? (
                <>
                  <Loader2 size={16} className="animate-spin" />
                  Проверка подключения...
                </>
              ) : testResult?.ok ? (
                <>
                  <CheckCircle2 size={16} />
                  Подключение OK — {testResult.width}x{testResult.height} @ {testResult.fps} fps
                </>
              ) : testResult && !testResult.ok ? (
                <>
                  <WifiOff size={16} style={{ color: "var(--red)" }} />
                  <span style={{ color: "var(--red)" }}>{testResult.error}</span>
                </>
              ) : (
                <>
                  <Wifi size={16} />
                  Проверить подключение
                </>
              )}
            </button>

            {/* Hikvision instructions */}
            {preset === "hikvision" && !testResult?.ok && (
              <div className="glass-card-sm p-3 space-y-3 rounded-xl">
                <p className="text-[11px] font-medium" style={{ color: "var(--text)" }}>
                  Подключение Hikvision / Hik-Connect
                </p>

                <div className="space-y-2">
                  <p className="text-[10px] font-medium" style={{ color: "var(--accent)" }}>
                    Вариант 1: Sentinel в одной сети с камерой (рекомендуется)
                  </p>
                  <ol
                    className="text-[10px] space-y-1 list-decimal list-inside"
                    style={{ color: "var(--text-dim)" }}
                  >
                    <li>
                      Откройте <b>Hik-Connect</b> → камера → ⚙ Настройки → Информация
                    </li>
                    <li>
                      Или скачайте <b>SADP Tool</b> — найдёт все камеры в сети
                    </li>
                    <li>
                      Введите IP (обычно{" "}
                      <code className="px-1 py-px rounded" style={{ background: "var(--surface-2)" }}>
                        192.168.x.x
                      </code>
                      )
                    </li>
                    <li>
                      Логин:{" "}
                      <code className="px-1 py-px rounded" style={{ background: "var(--surface-2)" }}>
                        admin
                      </code>
                      , пароль — ваш
                    </li>
                  </ol>
                </div>

                <div className="space-y-2">
                  <p className="text-[10px] font-medium" style={{ color: "var(--accent)" }}>
                    Вариант 2: Удалённый доступ (через интернет)
                  </p>
                  <ol
                    className="text-[10px] space-y-1 list-decimal list-inside"
                    style={{ color: "var(--text-dim)" }}
                  >
                    <li>
                      На роутере салона настройте <b>проброс порта 554</b> (TCP) на IP камеры
                    </li>
                    <li>
                      Используйте внешний IP роутера или <b>DDNS</b> (Hik-Connect → Настройки сети → DDNS)
                    </li>
                    <li>В поле IP введите ваш DDNS адрес или внешний IP</li>
                    <li>
                      Пример:{" "}
                      <code className="px-1 py-px rounded" style={{ background: "var(--surface-2)" }}>
                        mysalon.hik-online.com
                      </code>{" "}
                      или{" "}
                      <code className="px-1 py-px rounded" style={{ background: "var(--surface-2)" }}>
                        85.192.x.x
                      </code>
                    </li>
                  </ol>
                </div>

                <div className="space-y-1 pt-1" style={{ borderTop: "1px solid var(--glass-border)" }}>
                  <p className="text-[10px]" style={{ color: "var(--text-dim)" }}>
                    Рекомендуем <b>доп. поток (sub)</b> — меньше трафика, для ИИ-анализа достаточно.
                  </p>
                  <p className="text-[10px]" style={{ color: "var(--text-dim)" }}>
                    Для 120+ салонов рекомендуем установить <b>Edge Agent</b> в каждом салоне — он
                    обрабатывает видео локально и отправляет только события на сервер.
                  </p>
                </div>
              </div>
            )}

            {/* Actions */}
            <div className="flex gap-3 pt-1">
              <button
                onClick={onClose}
                className="flex-1 py-2.5 rounded-xl text-sm glass-card-sm transition-colors hover:border-[var(--text-dim)]"
                style={{ color: "var(--text-dim)" }}
              >
                Отмена
              </button>
              <button
                onClick={handleAdd}
                disabled={!owner || !canTest || submitting}
                className="flex-1 py-2.5 rounded-xl text-sm font-medium transition-all disabled:opacity-40"
                style={{ background: "var(--accent)", color: "white" }}
              >
                {submitting ? "Подключение..." : "Подключить камеру"}
              </button>
            </div>
          </>
        )}
      </div>
    </dialog>
  );
}
