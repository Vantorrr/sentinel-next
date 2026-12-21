"use client";

import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  Building2,
  Check,
  ChevronDown,
  Clock3,
  Copy,
  Plus,
  RotateCcw,
  ScanEye,
  Timer,
  X,
} from "lucide-react";
import toast from "react-hot-toast";
import { errorMessage, req, type Camera } from "@/lib/api";
import { type Plan, type Salon } from "@/lib/pilot";
import { Notifications } from "./Notifications";
import { BrowserPush } from "./BrowserPush";

type Props = {
  tab: "book" | "schedule" | "notifications";
  demo: boolean;
  superuser: boolean;
  canEdit: boolean;
  scope: string;
  plan: Plan;
  setPlan: (plan: Plan) => void;
  cameras: Camera[];
  salons: Salon[];
  choose: (id: string) => void;
};
type Change = { enabled: boolean; params_json: Record<string, number> };
type Rule = Change & {
  code: string;
  title: string;
  description: string;
  source_ref: string;
  score_penalty: number;
  detector_type: string;
  detector_available: boolean;
  scope: "network" | "salon" | "camera";
};

const base = "/analytics/redbook/";
const days = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"];
const levels = { network: "Сеть", salon: "Салон", camera: "Камера" };
const custom = (scope: string, cam: string) => scope + (cam ? "&camera_id=" + encodeURIComponent(cam) : "");
const thresholds: Record<string, string> = {
  "RB-CH3-UNATTENDED": "max_wait_seconds",
  "RB-CH11-RECEPTION-EMPTY": "max_absence_seconds",
};
const sample: [string, string, string, string, number][] = [
  [
    "RB-CH3-UNATTENDED",
    "Гость без встречи",
    "§ 3.1, пп. 2, 3 и 6, с. 11",
    "Если гостя уже встретили и пригласили подождать, эпизод требует ручной проверки.",
    15,
  ],
  [
    "RB-CH11-RECEPTION-EMPTY",
    "Ресепшен без присмотра",
    "§ 17.3, п. 2, с. 52",
    "Мастер может подменять администратора у стойки.",
    5,
  ],
  [
    "RB-CH3-STANDING",
    "Встреча стоя",
    "§ 3.1, п. 3, с. 11",
    "Видно ли позу администратора в момент встречи.",
    0,
  ],
  [
    "RB-CH3-UNIFORM",
    "Форма администратора",
    "§ 1.2, пп. 1 и 7, с. 5–6",
    "Проверьте роль сотрудника и сезонные варианты одежды.",
    0,
  ],
  ["RB-CH3-DESK", "Порядок на стойке", "Гл. 12, п. 5, с. 39", "Крупные видимые загрязнения на стойке.", 0],
  [
    "RB-CH3-WAI",
    "Приветствие «вай»",
    "§ 3.1, п. 3, с. 11",
    "Короткий жест может оказаться между снимками.",
    0,
  ],
  [
    "RB-CH6-TEA",
    "Чай после процедуры",
    "Гл. 6, п. 1, с. 18 · гл. 15, п. 22, с. 45",
    "Уточните этап визита и загрузку салона.",
    0,
  ],
  [
    "RB-CH3-PHONE",
    "Телефон при госте",
    "Локальная проверка",
    "По изображению нельзя отличить служебный звонок от личного.",
    0,
  ],
];

// Separate, in-memory preview state. No authenticated data is read or written in demo.
const demoPlans = new Map<string, Plan>();
const demoChanges = new Map<string, Change>();
function previewRules(scope: string, cam: string): Rule[] {
  return sample.map(([code, title, source_ref, description, score_penalty]) => {
    const salon = demoChanges.get(scope + ":" + code),
      camera = cam ? demoChanges.get(custom(scope, cam) + ":" + code) : undefined;
    return {
      code,
      title,
      source_ref,
      description,
      score_penalty,
      detector_type: thresholds[code] ? "timer" : "vlm",
      detector_available: true,
      scope: camera ? "camera" : salon ? "salon" : "network",
      enabled: camera?.enabled ?? salon?.enabled ?? code !== "RB-CH3-PHONE",
      params_json: { ...salon?.params_json, ...camera?.params_json },
    };
  });
}

function Switch({
  label,
  value,
  change,
  disabled,
}: {
  label: string;
  value: boolean;
  change: () => void;
  disabled: boolean;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      role="switch"
      aria-checked={value}
      onClick={change}
      disabled={disabled}
      className={
        "inline-flex h-6 w-11 shrink-0 items-center rounded-full p-0.5 disabled:cursor-default disabled:opacity-70 " +
        (value ? "bg-blue-600" : "bg-slate-300")
      }
    >
      <span
        className={
          "block size-5 rounded-full bg-white shadow-sm motion-safe:transition-transform " +
          (value ? "translate-x-5" : "")
        }
      />
    </button>
  );
}

function RuleRow({
  rule,
  edit,
  canReset,
  save,
}: {
  rule: Rule;
  edit: boolean;
  canReset: boolean;
  save: (v: Change | null) => Promise<void>;
}) {
  const param = thresholds[rule.code];
  const [enabled, toggle] = useState(rule.enabled);
  const [value, setValue] = useState(String(rule.params_json[param] ?? ""));
  const [busy, setBusy] = useState(false);
  const manual = ["RB-CH3-WAI", "RB-CH6-TEA"].includes(rule.code);
  const dirty = rule.enabled !== enabled || value !== String(rule.params_json[param] ?? "");
  const Icon = param ? Timer : ScanEye;
  async function submit(reset = false) {
    if (value && !reset && (!Number.isInteger(+value) || +value < 1 || +value > 86400)) {
      toast.error("Укажите целое число от 1 до 86 400 секунд");
      return;
    }
    setBusy(true);
    try {
      await save(reset ? null : { enabled, params_json: param && value ? { [param]: Number(value) } : {} });
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="group py-4">
      <summary className="flex cursor-pointer list-none items-center gap-3 [&::-webkit-details-marker]:hidden">
        <span
          className={
            "hidden size-10 shrink-0 items-center justify-center rounded-xl sm:flex " +
            (param ? "bg-blue-50 text-blue-700" : "bg-slate-100 text-slate-600")
          }
        >
          <Icon size={20} />
        </span>
        <span className="min-w-0 flex-1">
          <strong className="block text-[15px]">{rule.title}</strong>
          <span className="muted text-xs">{rule.source_ref}</span>
        </span>
        <span className="hidden text-sm font-medium text-slate-600 lg:block">{levels[rule.scope]}</span>
        <span
          className={
            "hidden w-24 text-right text-sm font-semibold sm:block " +
            (rule.score_penalty === 15
              ? "text-rose-600"
              : rule.score_penalty
                ? "text-amber-700"
                : "text-slate-500")
          }
        >
          {rule.score_penalty ? "−" + rule.score_penalty + " баллов" : "Без штрафа"}
        </span>
        <span
          className={
            "w-24 text-right text-xs font-semibold sm:w-32 sm:text-sm " +
            (rule.enabled && rule.detector_available && !manual ? "text-emerald-700" : "text-slate-500")
          }
        >
          {!rule.enabled
            ? "Выключено"
            : manual
              ? "Вручную"
              : !rule.detector_available
                ? "ИИ отключён"
                : param
                  ? value
                    ? value + " с"
                    : "По зоне"
                  : "По снимку"}
        </span>
        <ChevronDown size={17} className="shrink-0 text-slate-400 group-open:rotate-180" />
      </summary>
      <div className="mt-4 space-y-3 rounded-xl bg-slate-50 p-4 text-sm">
        <div className="flex flex-wrap gap-2 text-xs text-slate-500">
          <span>{rule.code}</span>·<span>{levels[rule.scope]}</span>·
          <span>{rule.score_penalty ? "−" + rule.score_penalty + " баллов" : "Без штрафа"}</span>
        </div>
        <p>{rule.description}</p>
        {param && (
          <p className="muted">
            {param === "max_wait_seconds"
              ? "В пресете пороги для входа, стойки и ожидания составляют 45, 60 и 90 секунд. В зоне ожидания сначала нужен ручной разбор."
              : "В пресете стойки порог составляет 180 секунд. Администратора может подменить мастер."}
          </p>
        )}
        {!manual && !rule.detector_available && (
          <p className="muted">
            Проверка по снимкам станет доступна после подключения визуальной модели на сервере.
          </p>
        )}
        {edit && !manual && (
          <>
            <div className="row">
              <span>Включить правило</span>
              <Switch label={rule.title} value={enabled} change={() => toggle(!enabled)} disabled={busy} />
            </div>
            {param && (
              <label className="flex flex-wrap items-center gap-3">
                Порог, с
                <input
                  type="number"
                  min={1}
                  max={86400}
                  className="w-36 rounded-lg border border-slate-300 bg-white px-3 py-2"
                  placeholder="По умолчанию"
                  disabled={busy}
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                />
                <span className="muted text-xs">Пустое поле сохраняет унаследованный порог.</span>
              </label>
            )}
            <div className="flex flex-wrap items-center gap-4">
              <button type="button" className="cta" disabled={busy || !dirty} onClick={() => submit()}>
                <Check size={16} />
                Сохранить
              </button>
              {canReset && (
                <button type="button" className="link" disabled={busy} onClick={() => submit(true)}>
                  <RotateCcw size={15} />
                  Вернуть настройки {rule.scope === "camera" ? "салона" : "сети"}
                </button>
              )}
            </div>
          </>
        )}
      </div>
    </details>
  );
}

function Rules({ scope, demo, canEdit, cameras }: Props) {
  const [cam, select] = useState("");
  const query = custom(scope, cam);
  const [data, setData] = useState<{ query: string; rows: Rule[] }>();
  const [error, setError] = useState("");
  const [revision, reload] = useState(0);
  useEffect(() => {
    let current = true;
    const load = demo ? Promise.resolve(previewRules(scope, cam)) : req<Rule[]>(base + "rules?" + query);
    load
      .then((rows) => {
        if (current) {
          setData({ query, rows });
          setError("");
        }
      })
      .catch((e) => {
        if (current) setError(errorMessage(e));
      });
    return () => {
      current = false;
    };
  }, [scope, cam, demo, query, revision]);
  async function save(rule: Rule, value: Change | null) {
    if (demo) {
      if (value) demoChanges.set(query + ":" + rule.code, value);
      else demoChanges.delete(query + ":" + rule.code);
    } else {
      await req(
        base + "rules/" + encodeURIComponent(rule.code) + "?" + query,
        value ? { method: "PUT", body: JSON.stringify(value) } : { method: "DELETE" },
      );
    }
    reload((n) => n + 1);
    toast.success(demo ? "Изменения сохранены в демо" : "Правило обновлено");
  }
  const rows = data?.query === query ? data.rows : null;
  return (
    <section className="sheet">
      <div className="row flex-wrap">
        <h2 className="flex items-center gap-2">
          <BookOpen size={22} className="text-rose-600" />
          Правила сервиса
        </h2>
        {scope && (
          <select
            className="max-w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm"
            aria-label="Область действия правил"
            value={cam}
            onChange={(e) => select(e.target.value)}
          >
            <option value="">Весь салон</option>
            {cameras.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name || c.id}
              </option>
            ))}
          </select>
        )}
      </div>
      <p className="muted mt-2 mb-4 text-sm">
        {scope
          ? "Камеры наследуют правила салона. Откройте правило, чтобы увидеть подробности."
          : "Сейчас показаны правила сети. Для индивидуальных настроек выберите салон."}
      </p>
      {error ? (
        <div className="row err" role="alert">
          {error}
          <button className="link" onClick={() => reload((v) => v + 1)}>
            Повторить
          </button>
        </div>
      ) : !rows ? (
        <p role="status">Загружаем правила…</p>
      ) : (
        <div className="divide-y divide-slate-100">
          {[...rows]
            .sort((a, b) => b.score_penalty - a.score_penalty || a.title.localeCompare(b.title, "ru"))
            .map((rule) => (
              <RuleRow
                key={query + rule.code + JSON.stringify(rule)}
                rule={rule}
                edit={!!scope && canEdit}
                canReset={rule.scope === (cam ? "camera" : "salon")}
                save={(change) => save(rule, change)}
              />
            ))}
        </div>
      )}
    </section>
  );
}

const minutes = (clock: string) => Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3));
const hhmm = (n: number) =>
  String(Math.floor(n / 60)).padStart(2, "0") + ":" + String(n % 60).padStart(2, "0");
const zones = [
  "Europe/Kaliningrad",
  "Europe/Moscow",
  "Europe/Samara",
  "Asia/Yekaterinburg",
  "Asia/Omsk",
  "Asia/Krasnoyarsk",
  "Asia/Irkutsk",
  "Asia/Yakutsk",
  "Asia/Vladivostok",
  "Asia/Magadan",
  "Asia/Kamchatka",
];

function Hours({ demo, scope, plan, setPlan, canEdit }: Props) {
  const [initial, setInitial] = useState<Plan>();
  const [draft, setDraft] = useState<Plan>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [revision, reload] = useState(0);
  const mounted = useRef(false);
  const [previewPlan] = useState(plan);
  useEffect(() => {
    mounted.current = true;
    let current = true;
    const task = demo
      ? Promise.resolve(demoPlans.get(scope) ?? previewPlan)
      : req<Plan>(base + "schedule?" + scope);
    task
      .then((value) => {
        if (current) {
          setDraft(value);
          setInitial(value);
          setError("");
        }
      })
      .catch((e) => {
        if (current) setError(errorMessage(e));
      });
    return () => {
      current = false;
      mounted.current = false;
    };
  }, [scope, demo, revision, previewPlan]);
  if (error)
    return (
      <section className="sheet row err">
        <span role="alert">{error}</span>
        <button className="link" onClick={() => reload((n) => n + 1)}>
          Повторить
        </button>
      </section>
    );
  if (!draft)
    return (
      <section className="sheet" role="status">
        Загружаем расписание…
      </section>
    );
  function slots(day: number, values: string[][]) {
    setDraft((old) => old && { ...old, schedule: { ...old.schedule, [day]: values } });
  }
  function split(day: number, values: string[][]) {
    const lengths = values.map(([a, b]) => minutes(b) - minutes(a));
    const longest = lengths.indexOf(Math.max(...lengths));
    if (lengths[longest] < 3) return toast.error("Недостаточно времени для перерыва");
    const [a, b] = values[longest];
    const pause = lengths[longest] >= 90 ? 30 : 1;
    const mid = minutes(a) + Math.floor((lengths[longest] - pause) / 2);
    const result = values.slice();
    result.splice(longest, 1, [a, hhmm(mid)], [hhmm(mid + pause), b]);
    slots(day, result);
  }
  async function save(next: Plan) {
    for (const [day, values] of Object.entries(next.schedule)) {
      if (values.some(([a, b], i) => !a || !b || b <= a || (i > 0 && a < values[i - 1][1]))) {
        toast.error(days[+day] + ". Проверьте начало и конец каждого интервала");
        return;
      }
    }
    try {
      new Intl.DateTimeFormat("ru", { timeZone: next.timezone });
    } catch {
      toast.error("Проверьте часовой пояс");
      return;
    }
    setSaving(true);
    try {
      if (demo) demoPlans.set(scope, next);
      const saved = demo
        ? next
        : await req<Plan>(base + "schedule?" + scope, { method: "PUT", body: JSON.stringify(next) });
      if (mounted.current) {
        setInitial(saved);
        setDraft(saved);
        setPlan(saved);
        toast.success(demo ? "Расписание сохранено в демо" : "Расписание сохранено");
      }
    } catch (e) {
      toast.error(errorMessage(e));
    } finally {
      if (mounted.current) setSaving(false);
    }
  }
  const disabled = !canEdit || saving;
  return (
    <section className="sheet">
      <div className="row flex-wrap">
        <h2 className="flex items-center gap-2">
          <Clock3 size={21} className="text-blue-600" />
          Рабочая неделя
        </h2>
        <label className="flex flex-wrap items-center gap-2 text-sm">
          Часовой пояс
          <input
            aria-label="Часовой пояс"
            list="salon-zones"
            className="w-52 rounded-lg border border-slate-200 px-3 py-2"
            value={draft.timezone}
            disabled={disabled}
            onChange={(e) => setDraft({ ...draft, timezone: e.target.value })}
          />
          <datalist id="salon-zones">
            {zones.map((z) => (
              <option key={z} value={z} />
            ))}
          </datalist>
        </label>
      </div>
      <div className={"row my-4 rounded-xl p-4 " + (draft.closed ? "bg-amber-50" : "bg-slate-50")}>
        <div>
          <strong>Временно закрыть салон</strong>
          <p className="muted mt-1 text-sm">
            Проверки сервиса приостановятся до ручного открытия. Технические уведомления останутся включены.
          </p>
        </div>
        <Switch
          label="Временно закрыть салон"
          value={draft.closed}
          disabled={disabled}
          change={() => setDraft({ ...draft, closed: !draft.closed })}
        />
      </div>
      <div className="divide-y divide-slate-100">
        {days.map((name, i) => {
          const values = draft.schedule[i];
          return (
            <div
              key={name}
              className="grid items-start gap-3 py-3 sm:grid-cols-[145px_1fr] xl:grid-cols-[165px_1fr_180px]"
            >
              <div className="flex items-center justify-between gap-2 sm:mt-2 sm:flex-row-reverse">
                <span className="grow text-sm font-semibold">{name}</span>
                <Switch
                  label={name + " — рабочий день"}
                  value={!!values.length}
                  disabled={disabled}
                  change={() =>
                    slots(
                      i,
                      values.length
                        ? []
                        : initial?.schedule[i]?.length
                          ? initial.schedule[i]
                          : [["10:00", "22:00"]],
                    )
                  }
                />
              </div>
              <div className="space-y-2">
                {!values.length && <p className="muted py-2 text-sm">Выходной</p>}
                {values.map((pair, j) => (
                  <div className="flex items-center gap-2" key={j}>
                    {pair.map((time, n) => (
                      <div key={n} className="flex min-w-0 items-center gap-2">
                        {n === 1 && <span className="text-slate-400">–</span>}
                        <input
                          aria-label={name + ", интервал " + (j + 1) + (n ? ", до" : ", с")}
                          type="time"
                          required
                          value={time === "24:00" ? "00:00" : time}
                          className="min-w-0 rounded-lg border border-slate-200 bg-white px-2 py-2 text-sm tabular-nums"
                          disabled={disabled}
                          onChange={(e) =>
                            slots(
                              i,
                              values.map((old, k) =>
                                k !== j
                                  ? old
                                  : old.map((t, l) =>
                                      l !== n
                                        ? t
                                        : n && e.target.value === "00:00"
                                          ? "24:00"
                                          : e.target.value,
                                    ),
                              ),
                            )
                          }
                        />
                      </div>
                    ))}
                    {canEdit && values.length > 1 && (
                      <button
                        type="button"
                        aria-label={"Убрать интервал " + (j + 1) + ", " + name}
                        className="p-1 text-slate-500 hover:text-rose-600"
                        disabled={saving}
                        onClick={() =>
                          slots(
                            i,
                            values.filter((_, k) => k !== j),
                          )
                        }
                      >
                        <X size={17} />
                      </button>
                    )}
                  </div>
                ))}
                {!!values.length && canEdit && (
                  <button
                    type="button"
                    className="link inline-flex items-center gap-1 text-xs"
                    disabled={saving}
                    onClick={() => split(i, values)}
                  >
                    <Plus size={14} />
                    Перерыв
                  </button>
                )}
              </div>
              {values.length > 0 && (
                <div className="relative mt-5 hidden h-2 rounded-full bg-slate-100 xl:block" aria-hidden>
                  {values.map(([a, b], j) => (
                    <span
                      key={j}
                      className="absolute inset-y-0 rounded-full bg-blue-500"
                      style={{
                        left: minutes(a) / 14.4 + "%",
                        width: Math.max(0, minutes(b) - minutes(a)) / 14.4 + "%",
                      }}
                    />
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {canEdit && (
        <div className="row flex-wrap border-t border-slate-100 pt-4">
          <button
            className="link inline-flex items-center gap-2"
            disabled={saving}
            onClick={() =>
              setDraft({ ...draft, schedule: Object.fromEntries(days.map((_, i) => [i, draft.schedule[0]])) })
            }
          >
            <Copy size={16} />
            Применить понедельник ко всем дням
          </button>
          <div className="flex items-center gap-3">
            <button className="outlineBtn" disabled={saving} onClick={() => setDraft(initial)}>
              Отменить
            </button>
            <button
              className="cta"
              disabled={saving || JSON.stringify(initial) === JSON.stringify(draft)}
              onClick={() => save(draft)}
            >
              <Check size={16} />
              {saving ? "Сохранение…" : "Сохранить"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

export function Settings(props: Props) {
  const { tab, scope, demo, superuser, salons, choose, canEdit } = props;
  if (tab === "notifications")
    return canEdit ? (
      <>
        <Notifications {...{ scope, demo, superuser, salons, choose }} />
        {!demo && !superuser && <BrowserPush />}
      </>
    ) : (
      <div className="sheet muted">Получателей настраивает администратор салона.</div>
    );
  if (tab === "schedule" && !scope)
    return (
      <section className="sheet">
        <h2>Выберите салон</h2>
        <p className="muted mt-2 mb-4 text-sm">У каждого салона свой часовой пояс, часы работы и перерывы.</p>
        <div className="divide-y divide-slate-100">
          {salons.map((s) => (
            <button
              key={s.id}
              type="button"
              className="flex w-full items-center gap-3 rounded-xl px-2 py-4 text-left hover:bg-blue-50"
              onClick={() => choose(s.id)}
            >
              <span className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-blue-50 text-blue-700">
                <Building2 size={20} />
              </span>
              <span className="grow text-sm font-semibold">{s.name}</span>
              <span className="hidden text-sm font-medium text-blue-700 sm:inline">Открыть расписание</span>
              <ChevronDown size={17} className="-rotate-90 text-slate-400" />
            </button>
          ))}
          {!salons.length && <p className="muted text-sm">Нет доступных салонов.</p>}
        </div>
      </section>
    );
  return (
    <>
      {superuser && (
        <section className="sheet row flex-wrap">
          <h2 className="flex items-center gap-2">
            <Building2 size={20} />
            {scope ? "Салон" : "Выберите салон"}
          </h2>
          <select
            aria-label="Выберите салон"
            className="max-w-full rounded-xl border border-slate-200 bg-white px-3 py-2"
            value={new URLSearchParams(scope).get("tenant_id") || ""}
            onChange={(e) => choose(e.target.value)}
          >
            <option value="">{tab === "book" ? "Все салоны" : "Выбрать салон"}</option>
            {salons.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        </section>
      )}
      {tab === "book" ? <Rules {...props} /> : <Hours {...props} />}
    </>
  );
}
