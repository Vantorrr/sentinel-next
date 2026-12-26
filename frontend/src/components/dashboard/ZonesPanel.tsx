"use client";

import { useEffect, useRef, useState, type FormEvent, type PointerEvent } from "react";
import { BookOpen, CameraOff, Check, Plus, RefreshCw, ScanLine, Trash2, Undo2 } from "lucide-react";
import toast from "react-hot-toast";
import { zonesApi, errorMessage, type Camera, type Zone } from "@/lib/api";
import { usePicture } from "./Picture";

const types: Record<string, [string, string]> = {
  reception: ["Ресепшен", "#236BE8"],
  staff_desk: ["За стойкой", "#0A9271"],
  guest_desk: ["Гость у стойки", "#C34D83"],
  entrance: ["Вход", "#9746D0"],
  waiting: ["Ожидание и чай", "#BC6707"],
  service: ["Обслуживание", "#078BAB"],
  staff_only: ["Служебная", "#466180"],
  custom: ["Другая зона", "#70698F"],
};

type Props = {
  salon: string;
  cameras: Camera[];
  canEdit: boolean;
  initialCamera?: string;
  onSaved?: () => void;
};
const guide = [
  ["entrance", "Путь гостя у двери. Таймер ожидания встречи."],
  ["reception", "Общая зона стойки. Включите «Нужен сотрудник» для контроля отсутствия."],
  ["staff_desk", "Только место администратора на том же кадре. Исключите проход для гостей."],
  ["guest_desk", "Где гость стоит напротив сотрудника. Только у стойки, без двери и очереди."],
] as const;
function canDiscard(dirty: boolean) {
  return !dirty || window.confirm("В зоне остались несохранённые изменения. Сбросить черновик и продолжить?");
}
type Shape = Pick<
  Zone,
  | "zone_type"
  | "name"
  | "polygon"
  | "staff_required"
  | "max_absence_seconds"
  | "max_wait_seconds"
  | "is_active"
  | "id"
>;

function createShape(type: string, polygon: number[][] = [], id = ""): Shape {
  return {
    id,
    polygon,
    zone_type: type,
    name: types[type][0],
    staff_required: type === "reception",
    max_wait_seconds: type === "entrance" ? 45 : type === "waiting" ? 90 : 60,
    max_absence_seconds: 180,
    is_active: true,
  };
}

const clamp = (n: number, max: number) => Math.min(max, Math.max(0, Math.round(n)));
const cameraLabel = (cam: Camera) =>
  [cam.hik_serial, cam.name || cam.id, cam.hik_channel && "Канал " + cam.hik_channel]
    .filter(Boolean)
    .join(" · ");

export function ZonesPanel({ salon, cameras, canEdit, initialCamera, onSaved }: Props) {
  const options = cameras.filter((c) => !salon || c.tenant_id === salon);
  if (!options.length)
    return (
      <div className="sheet muted">
        {initialCamera
          ? "Ожидаем обновления списка камер…"
          : canEdit
            ? "Сначала подключите камеру в разделе «Камеры»."
            : "Нет доступных камер."}
      </div>
    );
  return (
    <CameraPicker
      key={salon}
      cameras={options}
      initialCamera={initialCamera}
      canEdit={canEdit}
      onSaved={onSaved}
    />
  );
}

function CameraPicker({ cameras, initialCamera, canEdit, onSaved }: Omit<Props, "salon">) {
  const [selected, setSelected] = useState(
    () =>
      initialCamera ||
      cameras.find((c) => c.stream_status === "online" && c.last_frame_at)?.id ||
      cameras[0].id,
  );
  const [busy, setBusy] = useState(false);
  const dirty = useRef(false);
  const camera = cameras.find((c) => c.id === selected);
  return (
    <section className="sheet">
      <div className="row flex-wrap mb-5">
        <h2 className="text-lg font-semibold">Границы зон</h2>
        <select
          className="max-w-full rounded-xl border border-slate-200 px-3 py-2 text-sm"
          value={camera?.id || ""}
          disabled={busy}
          aria-label="Камера для настройки зон"
          onChange={(e) => {
            if (canDiscard(dirty.current)) setSelected(e.target.value);
          }}
        >
          {!camera && <option value="">Выберите камеру</option>}
          {cameras.map((c) => (
            <option key={c.id} value={c.id}>
              {cameraLabel(c)}
              {c.stream_status !== "online" && " · без свежего кадра"}
            </option>
          ))}
        </select>
      </div>
      {camera ? (
        <Editor
          key={camera.id}
          cam={camera}
          canEdit={canEdit}
          dirtyRef={dirty}
          busy={busy}
          setBusy={setBusy}
          onSaved={onSaved}
        />
      ) : (
        <p className="muted">
          Выбранной камеры пока нет в списке. Дождитесь обновления или выберите другую камеру.
        </p>
      )}
    </section>
  );
}

function Editor({
  cam,
  canEdit,
  dirtyRef,
  busy,
  setBusy,
  onSaved,
}: {
  cam: Camera;
  canEdit: boolean;
  dirtyRef: { current: boolean };
  busy: boolean;
  setBusy: (busy: boolean) => void;
  onSaved?: () => void;
}) {
  const id = encodeURIComponent(cam.id);
  const path = !cam.last_frame_at ? undefined : "/cameras/" + id + "/snapshot";
  const [retry, setRetry] = useState(0);
  const stamp = cam.last_frame_at + "-" + retry;
  const src = usePicture(path, stamp);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 5000);
    return () => window.clearInterval(timer);
  }, []);
  const [zones, setZones] = useState<Shape[]>([]);
  const [draft, setDraft] = useState<Shape>();
  const [loading, setLoading] = useState(true);
  const [preview, setPreview] = useState<Shape[]>();
  const [loadedStamp, setLoadedStamp] = useState("");
  const [loadFailed, setLoadFailed] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [dimensions, setDimensions] = useState<number[]>();
  const frame = useRef<HTMLDivElement>(null);
  const drag = useRef<number | null>(null);
  const width = dimensions?.[0] || cam.frame_width || 1920;
  const height = dimensions?.[1] || cam.frame_height || 1080;
  const hasImage = !!src;
  const timestamp = Date.parse(cam.last_frame_at || "");
  const maxAge = Math.max(60, (cam.poll_interval_sec || 5) * 3) * 1000;
  const fresh = cam.stream_status === "online" && Math.abs(now - timestamp) < maxAge;
  const ready = fresh && hasImage && stamp === loadedStamp;
  const selected = draft ?? zones[0];
  const original = zones.find((z) => z.id === selected?.id);
  const dirty = !!draft && JSON.stringify(original) !== JSON.stringify(draft);
  const vertices = selected?.polygon ?? [];
  const color = selected ? (types[selected.zone_type]?.[1] ?? "#236BE8") : "#236BE8";
  const editable = canEdit && !busy && !loading && !loadFailed && !preview;
  const drawing = editable && !!selected && ready;
  const needsImage =
    !original ||
    (!original.is_active && selected?.is_active) ||
    original.zone_type !== selected?.zone_type ||
    original.polygon !== selected?.polygon;

  useEffect(() => {
    dirtyRef.current = dirty;
    if (!dirty) return;
    function warn(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = true;
    }
    window.addEventListener("beforeunload", warn);
    return () => {
      dirtyRef.current = false;
      window.removeEventListener("beforeunload", warn);
    };
  }, [dirty, dirtyRef]);

  useEffect(() => {
    let current = true;
    zonesApi
      .listForCamera(id)
      .then((items) => {
        if (current) {
          setZones(items);
          setLoadFailed(false);
          setError("");
        }
      })
      .catch((e) => {
        if (current) {
          setLoadFailed(true);
          setError(errorMessage(e));
        }
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [id, revision]);

  function patch(changes: Partial<Shape>) {
    if (editable && selected) setDraft({ ...selected, ...changes });
  }
  function choose(shape: Shape) {
    if (busy || (shape.id && shape === selected)) return;
    if (!canDiscard(dirty)) return;
    setDraft(shape);
    setError("");
  }
  function changePoint(index: number, x: number, y: number) {
    const next = vertices.slice();
    next[index] = [clamp(x, width), clamp(y, height)];
    patch({ polygon: next });
  }
  function point(e: PointerEvent, index: number) {
    if (!drawing || !frame.current || index >= 128) return;
    const bounds = frame.current.getBoundingClientRect();
    changePoint(
      index,
      ((e.clientX - bounds.left) * width) / bounds.width,
      ((e.clientY - bounds.top) * height) / bounds.height,
    );
  }
  async function modify(action: () => Promise<Shape[]>, message: string, selectedId?: string) {
    if (!editable) return;
    setBusy(true);
    setError("");
    try {
      const updated = await action();
      setZones(updated);
      setDraft(updated.find((z) => z.id === selectedId));
      toast.success(message);
      onSaved?.();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  function save(e: FormEvent) {
    e.preventDefault();
    if (!selected || !editable || (needsImage && !ready)) return;
    const {
      id: zoneId,
      zone_type,
      polygon,
      staff_required,
      max_absence_seconds,
      max_wait_seconds,
      is_active,
    } = selected;
    const name = selected.name.trim();
    if (!name) return setError("Укажите название зоны.");
    const area = polygon.reduce((sum, [x, y], i) => {
      const [x2, y2] = polygon[(i + 1) % polygon.length];
      return sum + x * y2 - y * x2;
    }, 0);
    if (!area || polygon.length < 3) return setError("Отметьте на кадре минимум три точки вокруг зоны.");
    if (polygon.some(([x, y]) => x < 0 || y < 0 || x > width || y > height))
      return setError("Границы выходят за пределы кадра. Нарисуйте зону заново.");
    const data = { zone_type, name, polygon, staff_required, max_absence_seconds, max_wait_seconds };
    void modify(
      async () => {
        const result = zoneId
          ? await zonesApi.update(zoneId, { ...data, is_active })
          : await zonesApi.create(id, data);
        return zoneId ? zones.map((z) => (z.id === zoneId ? result : z)) : [result, ...zones];
      },
      zoneId ? "Зона обновлена" : "Зона добавлена",
      zoneId,
    );
  }
  function remove() {
    if (!selected?.id || !window.confirm("Удалить зону «" + selected.name + "»?")) return;
    void modify(async () => {
      await zonesApi.delete(selected.id);
      return zones.filter((z) => z.id !== selected.id);
    }, "Зона удалена");
  }
  async function showPreview() {
    if (!editable || !ready) return;
    setError("");
    setBusy(true);
    try {
      const { presets } = await zonesApi.redbookPresets();
      const shapes = presets.map((z, i) => {
        const type = String(z.zone_type);
        if (!types[type] || !Array.isArray(z.polygon) || z.polygon.length < 3)
          throw new Error("Не удалось прочитать границы зон шаблона.");
        return createShape(type, z.polygon, "preview-" + i);
      });
      if (!shapes.length) throw new Error("Шаблон не содержит зон.");
      setPreview(shapes);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  async function applyPreview() {
    if (!canEdit || !ready || !preview || busy || !canDiscard(dirty)) return;
    if (
      !window.confirm(
        (zones.length ? "Удалить все текущие зоны этой камеры и применить шаблон" : "Применить шаблон") +
          "? Новые зоны будут активны сразу.",
      )
    )
      return;
    if (Math.abs(Date.now() - timestamp) >= maxAge)
      return setError("Снимок устарел. Дождитесь нового кадра и ещё раз проверьте границы.");
    setBusy(true);
    try {
      await zonesApi.applyRedbookPresets(id, {
        frame_width: width,
        frame_height: height,
        replace_existing: zones.length > 0,
      });
      setPreview(undefined);
      setDraft(undefined);
      setZones([]);
      setLoading(true);
      setRevision((n) => n + 1);
      toast.success("Шаблон применён");
      onSaved?.();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  // Match the server-side preset scale from the 1920 × 1080 reference frame.
  const visible = preview
    ? preview.map((z) => ({
        ...z,
        polygon: z.polygon.map(([x, y]) => [Math.floor((x * width) / 1920), Math.floor((y * height) / 1080)]),
      }))
    : selected
      ? [...zones.filter((z) => z.id !== selected.id && z.is_active), selected]
      : zones;
  return (
    <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_300px]">
      {canEdit && !loading && !loadFailed && fresh && hasImage && !preview && (
        <div className="col-span-full space-y-3">
          <p className="muted">
            Отметьте только то, что видно на этой камере. Вход и стойку можно настроить на разных камерах.
          </p>
          <div className="grid gap-2 md:grid-cols-2 2xl:grid-cols-4">
            {guide.map(([type, hint]) => {
              const matches = zones.filter((z) => z.zone_type === type);
              const active = matches.find((z) => z.is_active && (type !== "reception" || z.staff_required));
              const zone = active ?? matches.find((z) => z.is_active) ?? matches[0];
              const current = selected?.zone_type === type && (!zone || zone.id === selected.id);
              const action =
                current && dirty
                  ? "Черновик"
                  : active
                    ? "Настроено"
                    : !zone
                      ? "Нарисовать"
                      : !zone.is_active
                        ? "Включить зону"
                        : "Включить контроль";
              return (
                <button
                  type="button"
                  key={type}
                  className="flex flex-col gap-1 rounded-xl border p-3 text-left hover:bg-slate-50"
                  style={{ borderColor: current ? types[type][1] : "#E0E6EF" }}
                  disabled={!editable || !ready || (current && dirty)}
                  onClick={() =>
                    choose(
                      active ??
                        (zone
                          ? {
                              ...zone,
                              is_active: true,
                              staff_required: type === "reception" || zone.staff_required,
                            }
                          : createShape(type)),
                    )
                  }
                >
                  <span className="row w-full flex-wrap">
                    <strong style={{ color: types[type][1] }}>{types[type][0]}</strong>
                    <span
                      className={
                        "inline-flex items-center gap-1 text-xs font-medium " +
                        (active ? "good" : "text-[var(--accent)]")
                      }
                    >
                      {active ? <Check size={14} /> : !current && !zone ? <Plus size={14} /> : null}
                      {action}
                    </span>
                  </span>
                  <span className="muted">{hint}</span>
                </button>
              );
            })}
          </div>
        </div>
      )}
      <div className="min-w-0">
        <div
          ref={frame}
          style={{ aspectRatio: width + " / " + height }}
          className="relative overflow-hidden rounded-xl bg-slate-100 select-none"
        >
          {!hasImage ? (
            <div className="absolute inset-0 flex flex-col gap-3 justify-center items-center text-center text-sm text-slate-500">
              <CameraOff size={28} />
              {fresh ? "Ожидаем снимок для разметки" : "Нет свежего снимка"}
            </div>
          ) : (
            <>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={src}
                alt={cam.name}
                className="absolute inset-0 w-full h-full"
                draggable={false}
                onLoad={(e) => {
                  setDimensions([e.currentTarget.naturalWidth, e.currentTarget.naturalHeight]);
                  setLoadedStamp(stamp);
                }}
                onError={() => setLoadedStamp("")}
              />
              <svg
                viewBox={`0 0 ${width} ${height}`}
                className={"absolute inset-0 w-full h-full " + (drawing ? "cursor-crosshair" : "")}
                aria-label="Границы зон на снимке"
                onPointerDown={(e) => {
                  if (e.button === 0) point(e, vertices.length);
                }}
              >
                {visible.map((z) => {
                  const tint = types[z.zone_type]?.[1] ?? color;
                  return (
                    <polygon
                      key={z.id}
                      points={z.polygon.map((p) => p.join(",")).join(" ")}
                      fill={tint}
                      fillOpacity={preview || z === selected ? 0.24 : 0.1}
                      stroke={z === selected ? "#fff" : tint}
                      strokeWidth={z === selected ? 2.5 : 2}
                      strokeDasharray={z.is_active ? undefined : "6 6"}
                      vectorEffect="non-scaling-stroke"
                      strokeLinejoin="round"
                    />
                  );
                })}
              </svg>
              {!fresh && (
                <span className="absolute top-3 left-3 p-2 rounded-lg bg-slate-950/75 text-white text-xs">
                  Архивный снимок
                </span>
              )}
              {drawing &&
                vertices.map(([x, y], index) => (
                  <button
                    key={index}
                    aria-label={"Точка " + (index + 1)}
                    className="absolute flex items-center justify-center w-7 h-7 -translate-x-1/2 -translate-y-1/2 touch-none cursor-grab active:cursor-grabbing"
                    style={{ left: (100 * x) / width + "%", top: (100 * y) / height + "%" }}
                    onPointerDown={(e) => {
                      e.currentTarget.setPointerCapture(e.pointerId);
                      drag.current = index;
                    }}
                    onPointerMove={(e) => {
                      if (drag.current === index) point(e, index);
                    }}
                    onLostPointerCapture={() => {
                      drag.current = null;
                    }}
                    onKeyDown={(e) => {
                      const dx = Number(e.key === "ArrowRight") - Number(e.key === "ArrowLeft");
                      const dy = Number(e.key === "ArrowDown") - Number(e.key === "ArrowUp");
                      if (dx || dy) {
                        e.preventDefault();
                        changePoint(index, x + dx, y + dy);
                      }
                      if (e.key === "Delete") patch({ polygon: vertices.filter((_, n) => n !== index) });
                    }}
                  >
                    <span
                      style={{ backgroundColor: color }}
                      className="w-3.5 h-3.5 rounded-full border-2 border-white shadow"
                    />
                  </button>
                ))}
            </>
          )}
        </div>
        <div className="row flex-wrap mt-3 text-xs">
          <span className="muted">
            {hasImage ? width + " × " + height : "Ожидаем кадр"}
            {hasImage && Number.isFinite(timestamp) && " · " + new Date(timestamp).toLocaleString("ru")}
            {!preview && selected && " · Точек " + vertices.length}
          </span>
          {drawing && (
            <div className="flex items-center flex-wrap gap-4">
              {!selected?.id && <strong style={{ color }}>{selected.name}</strong>}
              <button
                type="button"
                className="link inline-flex gap-1 items-center"
                disabled={!vertices.length}
                onClick={() => patch({ polygon: vertices.slice(0, -1) })}
              >
                <Undo2 size={15} /> Убрать точку
              </button>
              <button
                type="button"
                className="link"
                disabled={!vertices.length}
                onClick={() => patch({ polygon: [] })}
              >
                Заново
              </button>
            </div>
          )}
        </div>
        {(!fresh || !hasImage) && (
          <div className="notice mt-4" role="status">
            {cam.last_error && <p>{cam.last_error}</p>}
            <p>
              {canEdit
                ? "Для разметки и применения шаблона нужен свежий кадр."
                : "Свежий снимок недоступен."}
            </p>
            {fresh && !hasImage && (
              <button type="button" className="mt-1" onClick={() => setRetry((n) => n + 1)}>
                <RefreshCw size={14} /> Запросить снимок снова
              </button>
            )}
          </div>
        )}
        {drawing && (
          <p className="mt-4 muted text-sm">
            Поставьте по контуру хотя бы три точки. Перетаскивайте их для уточнения границ. Учитывайте, где в
            кадре находится центр фигуры человека.
          </p>
        )}
        {!preview && (
          <div className="mt-5 flex flex-wrap gap-2">
            {zones.map((z) => (
              <button
                key={z.id}
                disabled={busy}
                aria-pressed={z.id === selected?.id}
                onClick={() => choose(z)}
                className="flex items-center gap-2 min-w-0 rounded-xl border py-2 px-3 text-sm text-left"
                style={{
                  borderColor: z.id === selected?.id ? color : "#E0E6EF",
                  background: z.id === selected?.id ? color + "0D" : "white",
                }}
              >
                <span
                  className="rounded-full w-2 h-2 flex-none"
                  style={{ backgroundColor: z.is_active ? types[z.zone_type]?.[1] : "#A1ABBC" }}
                />
                <span className="truncate">
                  {z.name}
                  {!z.is_active && " · Выкл."}
                </span>
              </button>
            ))}
          </div>
        )}
        {canEdit && !preview && (
          <div className="flex items-center gap-3 flex-wrap mt-5">
            <button
              className="outlineBtn"
              disabled={!editable || !ready}
              onClick={() => {
                const has = (type: string) => zones.some((z) => z.zone_type === type);
                const type =
                  has("reception") && !has("staff_desk")
                    ? "staff_desk"
                    : ["reception", "entrance", "waiting", "custom"].find((key) => !has(key)) || "custom";
                choose(createShape(type));
              }}
            >
              <Plus size={16} />
              Добавить зону
            </button>
            <button
              className="link inline-flex gap-2 items-center"
              disabled={!editable || !ready}
              onClick={showPreview}
            >
              <BookOpen size={16} />
              Шаблон Красной книги
            </button>
          </div>
        )}
      </div>
      <div className="min-w-0">
        {error && (
          <div role="alert" className="err text-sm mb-3">
            {error}{" "}
            {loadFailed && (
              <button
                className="link"
                onClick={() => {
                  setLoading(true);
                  setRevision((v) => v + 1);
                }}
              >
                Обновить
              </button>
            )}
          </div>
        )}
        {loading ? (
          <p className="muted">Загружаем зоны…</p>
        ) : loadFailed ? null : preview ? (
          <div className="form">
            <h3>Предпросмотр шаблона</h3>
            {preview.map((z) => (
              <div key={z.id} className="flex gap-2 items-center">
                <span className="rounded-full w-3 h-3" style={{ backgroundColor: types[z.zone_type][1] }} />
                <strong>{z.name}</strong>
              </div>
            ))}
            {fresh && hasImage && (
              <p className="muted">
                Сверьте границы с кадром. Если они не совпадают, нарисуйте зоны вручную. Рабочее место за
                стойкой настраивается отдельно.
              </p>
            )}
            {zones.length > 0 && (
              <p className="err">Шаблон заменит все зоны этой камеры, включая отключённые.</p>
            )}
            <button className="cta" disabled={busy || !ready} onClick={applyPreview}>
              Применить шаблон
            </button>
            <button className="link" disabled={busy} onClick={() => setPreview(undefined)}>
              Вернуться без изменений
            </button>
          </div>
        ) : !selected ? (
          <div className="flex flex-col gap-3 mt-4">
            <ScanLine size={28} color="#236BE8" />
            <strong>Зоны ещё не настроены</strong>
            {canEdit && fresh && hasImage && (
              <p className="muted text-sm">
                Выберите тип зоны над снимком или нажмите «Добавить зону». Границы появятся в кабинете после
                сохранения.
              </p>
            )}
          </div>
        ) : (
          <form onSubmit={save}>
            <fieldset disabled={!editable} className="form min-w-0">
              <div className="row">
                <strong>{selected.id ? "Параметры зоны" : "Новая зона"}</strong>
                {selected.id && canEdit && (
                  <button
                    type="button"
                    aria-label="Удалить зону"
                    className="text-red-600 p-2"
                    onClick={remove}
                  >
                    <Trash2 size={17} />
                  </button>
                )}
              </div>
              {dirty && (
                <small className="text-amber-700" role="status">
                  Черновик · изменения ещё не сохранены
                </small>
              )}
              <label>
                Название
                <input
                  required
                  maxLength={255}
                  value={selected.name}
                  onChange={(e) => patch({ name: e.target.value })}
                />
              </label>
              <label>
                Тип зоны
                <select
                  value={selected.zone_type}
                  onChange={(e) => {
                    const next = createShape(e.target.value, vertices, selected.id);
                    patch({
                      ...next,
                      is_active: selected.is_active,
                      name: selected.name === types[selected.zone_type]?.[0] ? next.name : selected.name,
                    });
                  }}
                >
                  {Object.entries(types).map(([key, [title]]) => (
                    <option key={key} value={key}>
                      {title}
                    </option>
                  ))}
                </select>
              </label>
              {selected.id && (
                <label className="row" style={{ flexDirection: "row", alignItems: "center" }}>
                  <span>Зона активна</span>
                  <input
                    type="checkbox"
                    style={{ width: 18, height: 18 }}
                    checked={selected.is_active}
                    onChange={(e) => patch({ is_active: e.target.checked })}
                  />
                </label>
              )}
              {selected.zone_type === "guest_desk" ? (
                <p className="muted text-sm">
                  Отметьте место гостя перед стойкой внутри зоны входа. Когда ИИ видит людей по обе
                  стороны стойки, он останавливает таймер ожидания для этого гостя. Нужна одна зона
                  «За стойкой» и одна зона «Гость у стойки» на одной камере.
                </p>
              ) : selected.zone_type === "staff_desk" ? (
                <p className="muted text-sm">
                  Если лицо не распознано, система считает человека за стойкой сотрудником. Гостевой проход
                  должен оставаться за пределами этой зоны.
                </p>
              ) : (
                <>
                  {["entrance", "waiting", "reception"].includes(selected.zone_type) && (
                    <label>
                      Ожидание гостя, сек.
                      <input
                        required
                        type="number"
                        min={1}
                        max={86400}
                        value={selected.max_wait_seconds || ""}
                        onChange={(e) => patch({ max_wait_seconds: Number(e.target.value) })}
                      />
                    </label>
                  )}
                  {selected.zone_type !== "staff_only" && (
                    <label className="row" style={{ flexDirection: "row", alignItems: "center" }}>
                      <span>Нужен сотрудник</span>
                      <input
                        type="checkbox"
                        style={{ width: 18, height: 18 }}
                        checked={selected.staff_required}
                        onChange={(e) => patch({ staff_required: e.target.checked })}
                      />
                    </label>
                  )}
                  {selected.staff_required && (
                    <label>
                      Отсутствие сотрудника, сек.
                      <input
                        required
                        type="number"
                        min={1}
                        max={86400}
                        value={selected.max_absence_seconds || ""}
                        onChange={(e) => patch({ max_absence_seconds: Number(e.target.value) })}
                      />
                    </label>
                  )}
                </>
              )}
              {canEdit && (
                <>
                  <button
                    className="cta"
                    type="submit"
                    disabled={!editable || vertices.length < 3 || (needsImage && !ready)}
                  >
                    <Check size={17} />
                    {selected.id ? "Сохранить" : "Создать зону"}
                  </button>
                  {dirty && (
                    <button
                      type="button"
                      className="link"
                      onClick={() => {
                        setDraft(undefined);
                        setError("");
                      }}
                    >
                      Сбросить черновик
                    </button>
                  )}
                </>
              )}
            </fieldset>
          </form>
        )}
      </div>
    </div>
  );
}
