"use client";
import { useState, useEffect } from "react";
import {
  ArrowUpRight,
  CheckCircle2,
  ChevronRight,
  Cloud,
  Loader2,
  Maximize,
  Plus,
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
import { clock, type Salon } from "@/lib/pilot";
import toast from "react-hot-toast";
import { Modal } from "./OverviewPanel";
import { Picture } from "./Picture";
type CameraPreset = "hikvision" | "dahua" | "custom";
const PRESETS: { id: CameraPreset; label: string; desc: string }[] = [
  { id: "hikvision", label: "Hikvision", desc: "Hik-Connect / iVMS" },
  { id: "dahua", label: "Dahua", desc: "gDMSS / SmartPSS" },
  { id: "custom", label: "Другая", desc: "Ручной ввод RTSP URL" },
];
const health: Record<string, string> = {
  online: "Онлайн",
  connecting: "Подключение",
  timeout: "Таймаут",
  encrypted: "Шифрование",
  unreachable: "Нет доступа",
  offline: "Офлайн",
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
};
export function CameraGrid({ cameras, compact, full, salons, salon, reload, timezone, admin, ready }: Props) {
  const [id, expand] = useState(""),
    [adding, add] = useState(false),
    [filter, setFilter] = useState("all");
  const selected = cameras.find((c) => c.id === id);
  const priority = (c: CameraInfo) => (/ресепш|рецепц/i.test(c.name) ? 2 : /ожидан/i.test(c.name) ? 1 : 0);
  const sorted = [...cameras].sort(
    (a, b) =>
      Number(b.stream_status === "online") - Number(a.stream_status === "online") ||
      Number(!!b.hik_serial) - Number(!!a.hik_serial) ||
      priority(b) - priority(a) ||
      (a.hik_channel || 0) - (b.hik_channel || 0),
  );
  const list = compact
    ? sorted.slice(0, 3)
    : sorted.filter((c) => filter === "all" || (filter === "online") === (c.stream_status === "online"));
  const name = (c: CameraInfo) =>
    salons.find((x) => x.id === c.tenant_id)?.name || c.location_id.split("/").pop();
  const src = (c: CameraInfo) =>
    c.last_frame_at ? "/cameras/" + encodeURIComponent(c.id) + "/snapshot" : undefined;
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
    <section className="cameraBlock">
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
                <button key={key} className={filter === key ? "on" : ""} onClick={() => setFilter(key)}>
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
        {!ready && [0, 1, 2].map((n) => <div key={n} className="lens skeleton" />)}
        {list.map((c) => (
          <button className="lens" key={c.id} onClick={() => expand(c.id)}>
            <Picture path={src(c)} stamp={c.last_frame_at} />
            <div className="lensInfo">
              <span className="onlineTag">
                <i className={c.stream_status === "online" ? "ok" : "off"} />
                {status(c)}
              </span>
              <time>{clock(c.last_frame_at, timezone, true)}</time>
            </div>
            <div className="caption">
              <div>
                <strong>{c.name || c.id}</strong>
                <span>{name(c)}</span>
              </div>
              <Maximize size={17} />
            </div>
          </button>
        ))}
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
      {selected && (
        <Modal wide title={selected.name} close={() => expand("")}>
          <div className="evidence">
            <Picture path={src(selected)} stamp={selected.last_frame_at} />
          </div>
          <div className="row">
            <strong>{name(selected)}</strong>
            <span>{status(selected)}</span>
          </div>
          <p className="muted">
            {selected.last_frame_at
              ? "Снимок от " + new Date(selected.last_frame_at).toLocaleString("ru", { timeZone: timezone })
              : "Нет доступного снимка"}{" "}
            {selected.hik_channel && ` · Канал ${selected.hik_channel}`}
            {selected.hik_channel && selected.stream_status === "online" &&
              ` · Опрос раз в ${selected.poll_interval_sec} с`}
          </p>
          {selected.stream_status === "online" && (
            <div className="notice">
              <strong>
                {!selected.analysis_active && ["ready", "zones_only"].includes(selected.analysis_status || "")
                  ? "Нет свежего результата ИИ"
                  : analysis[selected.analysis_status || "starting"]}
              </strong>
              <p>
                {selected.rules_active && selected.last_rule_check_at
                  ? "Красная книга · последняя проверка " + clock(selected.last_rule_check_at, timezone, true)
                  : selected.zones_configured === false
                    ? "Чтобы проверять правила, разметьте зоны камеры."
                    : "Сейчас нет свежих проверок Красной книги."}
              </p>
            </div>
          )}
          {selected.last_error && (
            <p className="notice err">
              {selected.last_error.replace(/[.\s]+$/, "")}.{" "}
              {selected.retry_in_sec
                ? `Повтор через ${selected.retry_in_sec} с. `
                : ""}
              {selected.stream_status !== "online" &&
                "Без свежих снимков проверка приостановлена. Баллы за сбой не снимаются."}
            </p>
          )}
          {admin && (
            <button className="outlineBtn err" onClick={() => remove(selected)}>
              <Trash2 size={16} />
              Отключить камеру
            </button>
          )}
        </Modal>
      )}
      {adding && (
        <AddCameraModal
          salon={salon}
          salons={salons}
          onClose={() => add(false)}
          onAdded={() => {
            add(false);
            reload();
          }}
        />
      )}
    </section>
  );
}

type Team = { id: string; requests_per_sec: number; budget: number; cameras: number };
function HikConnectImport({ owner, onImported }: { owner: string; onImported: (cam: CameraInfo) => void }) {
  const [teams, setTeams] = useState<Team[]>([]),
    [team, setTeam] = useState("");
  const [devices, setDevices] = useState<HikDevice[]>([]),
    [channels, setChannels] = useState<HikCamera[]>([]);
  const [device, setDevice] = useState(""),
    [ch, setCh] = useState(0),
    [interval, setIntervalSec] = useState(5),
    [name, setName] = useState("");
  const [busy, run] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    req<{ teams: Team[] }>("/hikconnect/teams")
      .then((r) => {
        setTeams(r.teams);
        setTeam(r.teams[0]?.id || "waithaispa");
      })
      .catch((e) => setError(errorMessage(e)));
  }, []);
  useEffect(() => {
    if (!team) return;
    let alive = true;
    const query = "?team=" + encodeURIComponent(team);
    Promise.all([
      req<{ devices: HikDevice[] }>("/hikconnect/devices" + query),
      req<{ cameras: HikCamera[] }>("/hikconnect/cameras" + query),
    ])
      .then(([d, c]) => {
        if (alive) {
          setDevices(d.devices);
          setChannels(c.cameras);
          setError(d.devices.length ? "" : "Нет доступных устройств");
        }
      })
      .catch((e) => {
        if (alive) setError(errorMessage(e));
      });
    return () => {
      alive = false;
    };
  }, [team]);
  const account = teams.find((t) => t.id === team);
  const choices = channels.filter((c) => c.device_serial === device);
  async function submit() {
    run(true);
    try {
      const result = await hikconnectApi.importCamera({
        tenant_id: owner,
        hik_team: team,
        device_serial: device,
        channel_no: ch,
        name: name || choices.find((x) => x.channel_no === ch)?.name,
        poll_interval_sec: interval,
      });
      toast.success("Камера сохранена. Проверьте зоны на первом снимке.");
      onImported(result);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      run(false);
    }
  }
  return (
    <div className="form">
      {teams.length > 1 && (
        <label>
          Команда Hik-Connect
          <select
            value={team}
            onChange={(e) => {
              setTeam(e.target.value);
              setDevice("");
              setDevices([]);
              setChannels([]);
              setCh(0);
            }}
          >
            {teams.map((t) => (
              <option key={t.id}>{t.id}</option>
            ))}
          </select>
        </label>
      )}
      {devices.length > 0 ? (
        <label>
          Регистратор
          <select
            value={device}
            onChange={(e) => {
              setDevice(e.target.value);
              setCh(0);
              setName("");
            }}
          >
            <option value="">Выберите устройство</option>
            {devices.map((d) => (
              <option value={d.serial} key={d.serial}>
                {d.name} · {d.serial}
              </option>
            ))}
          </select>
        </label>
      ) : (
        !error && <span className="muted">Получаем регистраторы…</span>
      )}
      {device && (
        <label>
          Канал
          <select
            value={ch}
            onChange={(e) => {
              setCh(+e.target.value);
              setName("");
            }}
          >
            <option value={0}>Выберите канал</option>
            {choices.map((c) => (
              <option key={c.camera_id} value={c.channel_no}>
                {c.channel_no} · {c.name} · {health[c.status]}
              </option>
            ))}
          </select>
        </label>
      )}
      {!!ch && (
        <>
          <label>
            Название
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Например, Ресепшен" />
          </label>
          <label>
            Интервал снимков, с
            <input
              type="number"
              value={interval}
              min={3}
              max={30}
              onChange={(e) => setIntervalSec(+e.target.value)}
            />
          </label>
        </>
      )}
      {account && (
        <p className="muted">
          {account.cameras} камер в команде · {account.requests_per_sec} из {account.budget} запросов/с
          {interval > 0 && account.requests_per_sec + 1 / interval > account.budget && (
            <span className="err">
              {" "}
              При такой нагрузке снимки будут приходить реже. Выберите другую команду или увеличьте интервал.
            </span>
          )}
        </p>
      )}
      {error && <p className="err">{error}</p>}
      <button
        className="cta"
        onClick={submit}
        disabled={!ch || !owner || interval < 3 || interval > 30 || busy}
      >
        {busy ? "Сохраняем…" : "Подключить канал"}
      </button>
    </div>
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
}: {
  salons: Salon[];
  salon: string;
  onClose: () => void;
  onAdded: (cam: {
    id: string;
    name: string;
    url: string;
    location_id: string;
    enabled: boolean;
    running: boolean;
  }) => void;
}) {
  const [owner, setOwner] = useState(salon);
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
      onAdded(cam);
    } catch (err: unknown) {
      toast.error(errorMessage(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 modal-backdrop" onClick={onClose}>
      <div
        className="w-full max-w-lg glass-card p-6 space-y-4 shadow-2xl max-h-[90vh] overflow-y-auto"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <h3 className="font-bold text-lg" style={{ color: "var(--text)" }}>
            Подключить камеру
          </h3>
          <button onClick={onClose} className="p-1" style={{ color: "var(--text-dim)" }}>
            <X size={18} />
          </button>
        </div>

        <label className="form">
          Салон
          <select value={owner} onChange={(e) => setOwner(e.target.value)}>
            <option value="">Выберите салон</option>
            {salons.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        </label>
        <div className="grid grid-cols-2 gap-2">
          <button
            onClick={() => setMode("cloud")}
            className="flex items-center justify-center gap-2 py-2.5 rounded-xl text-sm font-medium transition-all"
            style={{
              background: mode === "cloud" ? "var(--accent-dim)" : "var(--surface-2)",
              color: mode === "cloud" ? "var(--accent)" : "var(--text-dim)",
              border: mode === "cloud" ? "1px solid rgba(0,229,255,0.25)" : "1px solid transparent",
            }}
          >
            <Cloud size={16} />
            Hik-Connect Cloud
          </button>
          <button
            onClick={() => setMode("rtsp")}
            className="flex items-center justify-center gap-2 py-2.5 rounded-xl text-sm font-medium transition-all"
            style={{
              background: mode === "rtsp" ? "var(--accent-dim)" : "var(--surface-2)",
              color: mode === "rtsp" ? "var(--accent)" : "var(--text-dim)",
              border: mode === "rtsp" ? "1px solid rgba(0,229,255,0.25)" : "1px solid transparent",
            }}
          >
            <Wifi size={16} />
            RTSP (напрямую)
          </button>
        </div>

        {mode === "cloud" && <HikConnectImport owner={owner} onImported={(cam) => onAdded(cam)} />}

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
    </div>
  );
}
