"use client";

import { useEffect, useRef, useState, type FormEvent, type PointerEvent } from "react";
import { BookOpen, CameraOff, Check, Plus, ScanLine, Trash2, Undo2 } from "lucide-react";
import toast from "react-hot-toast";
import { zonesApi, errorMessage, type Camera, type Zone } from "@/lib/api";
import { usePicture } from "./Picture";

const types: Record<string, [string, string]> = {
  reception: ["Ресепшен", "#236BE8"],
  staff_desk: ["За стойкой", "#0A9271"],
  entrance: ["Вход", "#9746D0"],
  waiting: ["Ожидание и чай", "#BC6707"],
  service: ["Обслуживание", "#078BAB"],
  staff_only: ["Служебная", "#466180"],
  custom: ["Другая зона", "#70698F"],
};

type Props = { salon: string; demo: boolean; cameras: Camera[]; canEdit: boolean };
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

function examples(sample?: number): Shape[] {
  const desk = createShape(
    "staff_desk",
    [
      [536, 276],
      [1190, 149],
      [1190, 448],
      [560, 650],
    ],
    "2",
  );
  const reception = createShape(
    "reception",
    [
      [417, 280],
      [1456, 90],
      [1594, 618],
      [1100, 1022],
      [480, 808],
    ],
    "1",
  );
  if (sample === 0) return [reception, desk];
  if (sample === 1)
    return [
      createShape(
        "entrance",
        [
          [953, 55],
          [1881, 125],
          [1661, 987],
          [949, 674],
        ],
        "3",
      ),
    ];
  if (sample === 2)
    return [
      createShape(
        "waiting",
        [
          [121, 320],
          [1255, 245],
          [1744, 856],
          [255, 1040],
        ],
        "4",
      ),
    ];
  return [];
}

const demoPreset = () => [
  createShape(
    "entrance",
    [
      [40, 200],
      [700, 200],
      [700, 1000],
      [40, 1000],
    ],
    "1",
  ),
  createShape(
    "reception",
    [
      [720, 180],
      [1500, 180],
      [1500, 900],
      [720, 900],
    ],
    "2",
  ),
  createShape(
    "waiting",
    [
      [1100, 400],
      [1850, 400],
      [1850, 1050],
      [1100, 1050],
    ],
    "3",
  ),
];

const clamp = (n: number, max: number) => Math.min(max, Math.max(0, Math.round(n)));
const cameraLabel = (cam: Camera, demo: boolean) =>
  [demo ? cam.location_id : cam.hik_serial, cam.name || cam.id, cam.hik_channel && "Канал " + cam.hik_channel]
    .filter(Boolean)
    .join(" · ");

export function ZonesPanel({ salon, demo, cameras, canEdit }: Props) {
  const [selected, setSelected] = useState("");
  const options = cameras.filter((c) => !salon || c.tenant_id === salon);
  const camera = options.find((c) => c.id === selected) ?? options.find((c) => c.last_frame_at) ?? options[0];
  if (!camera) return <div className="sheet muted">Сначала подключите камеру в разделе «Камеры».</div>;
  return (
    <section className="sheet">
      <div className="row flex-wrap mb-5">
        <h2 className="text-lg font-semibold">Границы зон</h2>
        <select
          className="max-w-full rounded-xl border border-slate-200 px-3 py-2 text-sm"
          value={camera.id}
          aria-label="Камера для настройки зон"
          onChange={(e) => setSelected(e.target.value)}
        >
          {options.map((c) => (
            <option key={c.id} value={c.id}>
              {cameraLabel(c, demo)}
            </option>
          ))}
        </select>
      </div>
      <Editor key={camera.id} cam={camera} demo={demo} canEdit={canEdit} />
    </section>
  );
}

function Editor({ cam, demo, canEdit }: { cam: Camera; demo: boolean; canEdit: boolean }) {
  const id = encodeURIComponent(cam.id);
  const path = demo || !cam.last_frame_at ? undefined : "/cameras/" + id + "/snapshot";
  const src = usePicture(path, cam.last_frame_at);
  const [zones, setZones] = useState<Shape[]>([]);
  const [draft, setDraft] = useState<Shape>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [dimensions, setDimensions] = useState<number[]>();
  const frame = useRef<HTMLDivElement>(null);
  const drag = useRef<number | null>(null);
  const width = dimensions?.[0] || cam.frame_width || 1920;
  const height = dimensions?.[1] || cam.frame_height || 1080;
  const hasImage = demo ? cam.sample != null : !!src;
  const selected = draft ?? zones[0];
  const vertices = selected?.polygon ?? [];
  const color = selected ? (types[selected.zone_type]?.[1] ?? "#236BE8") : "#236BE8";
  const editable = canEdit && !busy && !loading;
  const drawing = editable && !!selected && hasImage;
  const storageKey = "sentinel.demo.zones." + id;
  const sample = cam.sample;

  useEffect(() => {
    let current = true;
    const load = async () => {
      if (!demo) return zonesApi.listForCamera(id);
      const saved = sessionStorage.getItem(storageKey);
      return saved ? (JSON.parse(saved) as Shape[]) : examples(sample);
    };
    load()
      .then((items) => {
        if (current) {
          setZones(items);
          setError("");
        }
      })
      .catch((e) => {
        if (current) setError(errorMessage(e));
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [demo, id, revision, sample, storageKey]);

  function patch(changes: Partial<Shape>) {
    if (editable && selected) setDraft({ ...selected, ...changes });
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
      if (demo) sessionStorage.setItem(storageKey, JSON.stringify(updated));
      setZones(updated);
      setDraft(updated.find((z) => z.id === selectedId));
      toast.success(message);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  function save(e: FormEvent) {
    e.preventDefault();
    if (!selected || !editable) return;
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
        const result = demo
          ? { ...selected, name, id: zoneId || crypto.randomUUID() }
          : zoneId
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
      if (!demo) await zonesApi.delete(selected.id);
      return zones.filter((z) => z.id !== selected.id);
    }, "Зона удалена");
  }
  function preset() {
    if (
      !window.confirm(
        (zones.length ? "Заменить все зоны этой камеры" : "Добавить три зоны") +
          " по Красной книге? Таймеры начнут работать сразу. Проверьте границы по снимку.",
      )
    )
      return;
    void modify(async () => {
      if (demo) return demoPreset();
      await zonesApi.applyRedbookPresets(id, {
        frame_width: width,
        frame_height: height,
        replace_existing: zones.length > 0,
      });
      return zonesApi.listForCamera(id);
    }, "Шаблон применён. Проверьте границы зон.");
  }
  const visible = selected ? [...zones.filter((z) => z.id !== selected.id && z.is_active), selected] : zones;
  return (
    <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_300px]">
      <div className="min-w-0">
        <div
          ref={frame}
          style={{ aspectRatio: width + " / " + height }}
          className="relative overflow-hidden rounded-xl bg-slate-100 select-none"
        >
          {!hasImage ? (
            <div className="absolute inset-0 flex flex-col gap-3 justify-center items-center text-center text-sm text-slate-500">
              <CameraOff size={28} />
              {cam.last_frame_at ? "Загружаем снимок…" : "Нет снимка для разметки"}
            </div>
          ) : (
            <>
              {demo ? (
                <div className={"sample sample" + cam.sample} />
              ) : (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={src}
                  alt={cam.name}
                  className="absolute inset-0 w-full h-full"
                  draggable={false}
                  onLoad={(e) => setDimensions([e.currentTarget.naturalWidth, e.currentTarget.naturalHeight])}
                />
              )}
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
                      fillOpacity={z === selected ? 0.24 : 0.1}
                      stroke={z === selected ? "#fff" : tint}
                      strokeWidth={z === selected ? 2.5 : 2}
                      strokeDasharray={z.is_active ? undefined : "6 6"}
                      vectorEffect="non-scaling-stroke"
                      strokeLinejoin="round"
                    />
                  );
                })}
              </svg>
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
            {hasImage ? width + " × " + height : cam.last_error || "Ожидаем кадр"}
            {selected && " · Точек " + vertices.length}
          </span>
          {drawing && (
            <div className="flex items-center flex-wrap gap-4">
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
        {drawing && (
          <p className="mt-4 muted text-sm">
            Нажмите на кадр, чтобы добавить точку. Перетаскивайте точки, чтобы изменить границы.
          </p>
        )}
        <div className="mt-5 flex flex-wrap gap-2">
          {zones.map((z) => (
            <button
              key={z.id}
              disabled={busy}
              aria-pressed={z.id === selected?.id}
              onClick={() => {
                setDraft(z);
                setError("");
              }}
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
        {canEdit && (
          <div className="flex items-center gap-3 flex-wrap mt-5">
            <button
              className="outlineBtn"
              disabled={!editable || !hasImage}
              onClick={() => {
                const has = (type: string) => zones.some((z) => z.zone_type === type);
                const type =
                  has("reception") && !has("staff_desk")
                    ? "staff_desk"
                    : ["reception", "entrance", "waiting", "custom"].find((key) => !has(key)) || "custom";
                setDraft(createShape(type));
                setError("");
              }}
            >
              <Plus size={16} />
              Добавить зону
            </button>
            <button
              className="link inline-flex gap-2 items-center"
              disabled={!editable || !hasImage}
              onClick={preset}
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
            <button className="link" onClick={() => setRevision((v) => v + 1)}>
              Обновить
            </button>
          </div>
        )}
        {loading ? (
          <p className="muted">Загружаем зоны…</p>
        ) : !selected ? (
          <div className="flex flex-col gap-3 mt-4">
            <ScanLine size={28} color="#236BE8" />
            <strong>Зоны ещё не настроены</strong>
            <p className="muted text-sm">
              Для ресепшена отметьте общую зону и отдельно выделите рабочее место администратора за стойкой.
            </p>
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
              {selected.zone_type === "staff_desk" ? (
                <p className="muted text-sm">
                  Обведите только рабочее место за стойкой. Человека в этой зоне система считает сотрудником,
                  если лицо не распознано.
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
                  <button className="cta" type="submit" disabled={!editable || vertices.length < 3}>
                    <Check size={17} />
                    {selected.id ? "Сохранить" : "Создать зону"}
                  </button>
                  {draft && (
                    <button
                      type="button"
                      className="link"
                      onClick={() => {
                        setDraft(undefined);
                        setError("");
                      }}
                    >
                      Отменить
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
