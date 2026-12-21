"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  BookOpen,
  Check,
  ChevronRight,
  CircleAlert,
  ClipboardCheck,
  Clock3,
  Filter,
  Search,
  Video,
  X,
} from "lucide-react";
import {
  clock,
  duration,
  severity,
  statuses,
  type Salon,
  type Stats,
  type Remark,
  type Status,
} from "@/lib/pilot";
import { errorMessage, req, type Camera } from "@/lib/api";
import { Picture } from "./Picture";
import type { Tab } from "./Sidebar";
import toast from "react-hot-toast";

function Sparkline({ values, color, uid }: { values: number[]; color: string; uid: string }) {
  if (values.length < 2) return null;
  const bottom = Math.min(...values),
    range = Math.max(1, Math.max(...values) - bottom);
  const pts = values.map((n, i) => [(i * 104) / (values.length - 1), 32 - ((n - bottom) * 26) / range]);
  const curve = pts.reduce((s, [x, y], i) => {
    if (!i) return `M0,${y}`;
    const [px, py] = pts[i - 1];
    return s + ` C${px + (x - px) * 0.5},${py} ${px + (x - px) * 0.5},${y} ${x},${y}`;
  }, "");
  return (
    <svg viewBox="-3 0 111 45" className="spark" aria-hidden="true">
      <defs>
        <linearGradient id={uid} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stopColor={color} stopOpacity=".21" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={curve + " V45 H0 Z"} fill={"url(#" + uid + ")"} />
      <path d={curve} strokeWidth="2" stroke={color} strokeLinecap="round" fill="none" />
    </svg>
  );
}
function covered(c: Camera) {
  return (
    c.stream_status === "online" && !["error", "unavailable", "starting"].includes(c.analysis_status || "")
  );
}
export function Metrics({
  stats,
  trend,
  rows,
  cams,
  go,
  historical,
}: {
  stats?: Stats;
  trend: Stats["daily"];
  rows: Remark[];
  cams: Camera[];
  go: (id: Tab) => void;
  historical: boolean;
}) {
  const online = cams.filter((x) => x.stream_status === "online").length;
  const score = stats && (stats.total || (!historical && cams.some(covered))) ? stats.score : null;
  const open = rows.filter((x) => x.status === "new" || x.status === "acknowledged").length;
  const response = trend.flatMap((x) => (x.avg_response_seconds == null ? [] : [x.avg_response_seconds]));
  const prev = trend.at(-2)?.score;
  return (
    <section className="metrics" aria-label="Сводка">
      <button className="metric blue" onClick={() => go("book")}>
        <div>
          <span className="mini">
            <BookOpen />
          </span>
          Красная книга
        </div>
        <strong>
          {score ?? "—"}
          <small> / 100</small>
        </strong>
        <span>
          {score === null ? (
            "Нет данных"
          ) : prev != null && prev !== score ? (
            <>
              <b className={score > prev ? "good" : "err"}>
                {score > prev ? "↑" : "↓"} {Math.abs(score - prev)}
              </b>{" "}
              к прошлой оценке
            </>
          ) : (
            "Оценка за день"
          )}
        </span>
        <svg className="scoreRing" viewBox="0 0 68 68" aria-hidden="true">
          <circle cx="34" cy="34" r="28" fill="none" stroke="#eaf0ff" strokeWidth="7" />
          <circle
            cx="34"
            cy="34"
            r="28"
            stroke="currentColor"
            strokeWidth="7"
            strokeLinecap="round"
            pathLength="100"
            strokeDasharray={`${score || 0} 100`}
            fill="none"
            transform="rotate(-90 34 34)"
          />
          <path
            d="M25 34l6 6 12-13"
            stroke="currentColor"
            strokeWidth="3"
            strokeLinecap="round"
            strokeLinejoin="round"
            fill="none"
          />
        </svg>
      </button>
      <button className="metric coral" onClick={() => go("alerts")}>
        <div>
          <span className="mini">
            <CircleAlert />
          </span>
          Замечания
        </div>
        <strong>{stats?.total ?? "—"}</strong>
        <span>
          {stats?.critical ? (
            <>
              <b className="err">{stats.critical} критич.</b> из {stats.total}
            </>
          ) : (
            "Без критичных"
          )}
        </span>
        <Sparkline values={trend.map((x) => x.total)} color="#f36a58" uid="incidents" />
      </button>
      <button className="metric purple" onClick={() => go("analytics")}>
        <div>
          <span className="mini">
            <Clock3 />
          </span>
          Время реакции
        </div>
        <strong>{duration(stats?.avg_response_seconds)}</strong>
        <span>В среднем, мин:сек</span>
        <Sparkline values={response} color="#8965ef" uid="reaction" />
      </button>
      <button className="metric mint" onClick={() => go("cameras")}>
        <div>
          <span className="mini">
            <Video />
          </span>
          Камеры онлайн
        </div>
        <strong>
          {stats ? online : "—"}
          <small> / {cams.length}</small>
        </strong>
        <span>
          {!cams.length
            ? "Нет камер"
            : online === cams.length
              ? "Все в сети"
              : cams.length - online + " без связи"}
        </span>
        <div className="bars" aria-hidden="true">
          {Array.from({ length: Math.min(cams.length, 12) }, (_, i) => (
            <i
              key={i}
              className={i < (online / cams.length) * Math.min(cams.length, 12) ? "available" : ""}
            />
          ))}
        </div>
      </button>
      <span className="sr-only">В работе и новых {open}</span>
    </section>
  );
}

type ListProps = {
  compact: boolean;
  rows: Remark[];
  cams: Camera[];
  salons: Salon[];
  timezone: string;
  select: (x: Remark) => void;
  full: () => void;
  filter: string;
  setFilter: (v: string) => void;
  ready: boolean;
};
export function Remarks({
  compact,
  rows,
  cams,
  salons,
  timezone,
  select,
  full,
  filter,
  setFilter,
  ready,
}: ListProps) {
  const [query, search] = useState(""),
    [level, setLevel] = useState("");
  const display = compact
    ? rows.slice(0, 5)
    : rows.filter(
        (x) =>
          (!filter || filter === x.status) &&
          (!level || level === x.severity) &&
          [x.title, x.remark_code, x.zone_name, x.description, salons.find((s) => s.id === x.tenant_id)?.name]
            .join(" ")
            .toLowerCase()
            .includes(query.toLowerCase()),
      );
  return (
    <section className="sheet ledger">
      {compact ? (
        <div className="row ledgerHead">
          <h2>Последние замечания</h2>
          <button className="link" onClick={full}>
            Все замечания
            <ChevronRight size={16} />
          </button>
        </div>
      ) : (
        <div className="tools">
          <label>
            <Search size={16} />
            <input
              aria-label="Поиск"
              placeholder="Поиск по замечаниям"
              value={query}
              onChange={(e) => search(e.target.value)}
            />
          </label>
          <label>
            <Filter size={15} />
            <select aria-label="Статус" value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="">Все статусы</option>
              {Object.entries(statuses).map(([v, n]) => (
                <option key={v} value={v}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <label>
            <select aria-label="Важность" value={level} onChange={(e) => setLevel(e.target.value)}>
              <option value="">Любая важность</option>
              {Object.entries(severity).map(([v, n]) => (
                <option key={v} value={v}>
                  {n}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      {display.length > 0 ? (
        <>
          <div className="entry headerRow">
            <span>Замечание</span>
            <span>Салон</span>
            <span>Важность</span>
            <span>Время</span>
            <span>Статус</span>
          </div>
          {display.map((item) => (
            <button key={item.id} className="entry" onClick={() => select(item)}>
              <div className="what">
                <span className="thumb">
                  <Picture sample={item.sample} path={item.snapshot_url} />
                </span>
                <div>
                  <strong>{item.title || item.description || item.type}</strong>
                  <small>
                    {item.zone_name || cams.find((x) => x.id === item.camera_id)?.name || item.camera_id}
                  </small>
                </div>
              </div>
              <span className="where">
                {salons.find((x) => x.id === item.tenant_id)?.name || "Мой салон"}
              </span>
              <span className="level">
                <i className={item.severity} />
                {severity[item.severity] || item.severity}
              </span>
              <time>{clock(item.created_at, timezone)}</time>
              <span className={"pill " + item.status}>{statuses[item.status]}</span>
              <ChevronRight size={16} />
            </button>
          ))}
        </>
      ) : (
        <div className="empty">
          <ClipboardCheck size={24} />
          {!ready
            ? "Загружаем замечания…"
            : filter || query || level
              ? "Нет совпадений"
              : "За этот день замечаний нет"}
        </div>
      )}
    </section>
  );
}

export function Modal({
  title,
  children,
  close,
  wide = false,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = ref.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className={wide ? "wide" : ""}
      onCancel={close}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
      aria-label={title}
    >
      <div className="form">
        <div className="row">
          <h2>{title}</h2>
          <button className="square" onClick={close} aria-label="Закрыть">
            <X size={20} />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}

export function Review({
  item,
  close,
  cams,
  salons,
  timezone,
  save,
  canEdit,
}: {
  item: Remark;
  close: () => void;
  cams: Camera[];
  salons: Salon[];
  timezone: string;
  save: (s: Status, n: string) => Promise<void>;
  canEdit: boolean;
}) {
  const [note, setNote] = useState(item.resolution_note || ""),
    [busy, setBusy] = useState(false);
  const actions: Status[] =
    item.status === "new"
      ? ["acknowledged", "resolved", "false_positive", "disputed"]
      : item.status === "acknowledged"
        ? ["resolved", "false_positive", "disputed"]
        : item.status === "disputed"
          ? ["acknowledged", "resolved", "false_positive"]
          : [];
  const labels = {
    ...statuses,
    acknowledged: item.status === "disputed" ? "Подтвердить и взять в работу" : "Взять в работу",
    resolved: item.status === "disputed" ? "Подтвердить и закрыть" : "Устранено",
    false_positive: "Ложное срабатывание",
    disputed: "Оспорить",
  };
  async function submit(s: Status) {
    setBusy(true);
    try {
      await save(s, note);
    } catch (e) {
      toast.error(errorMessage(e));
      setBusy(false);
    }
  }
  const camera = cams.find((c) => c.id === item.camera_id);
  return (
    <Modal title={item.title || "Замечание №" + item.id} close={close}>
      <div className="row">
        <span className={"pill " + item.status}>{statuses[item.status]}</span>
        <small>
          {salons.find((s) => s.id === item.tenant_id)?.name} ·{" "}
          {new Date(item.created_at).toLocaleString("ru", { timeZone: timezone })}
        </small>
      </div>
      {item.snapshot_url || item.sample != null ? (
        <div className="evidence">
          <Picture sample={item.sample} path={item.snapshot_url} />
        </div>
      ) : (
        <p className="muted">Снимок недоступен или срок хранения истёк.</p>
      )}
      <div>
        <strong>
          {item.zone_name || camera?.name} · {severity[item.severity]}
        </strong>
        <p>{item.description}</p>
      </div>
      {item.vlm_verdict && (
        <p className="muted">
          Визуальная проверка · {item.vlm_verdict.reason}{" "}
          {item.vlm_verdict.confidence != null && Math.round(item.vlm_verdict.confidence * 100) + "%"}
        </p>
      )}
      <div className="notice">
        <strong>{item.chapter}</strong> {item.source_ref}
        <p>{item.action}</p>
        <small>
          {item.remark_code} ·{" "}
          {["disputed", "false_positive"].includes(item.status) || !item.score_penalty
            ? "Без штрафа"
            : `−${item.score_penalty} баллов`}
        </small>
      </div>
      {item.status === "disputed" && item.score_penalty > 0 && (
        <p className="muted">
          Если подтвердить замечание, оценка за день снизится на {item.score_penalty} баллов. Ложное
          срабатывание на оценку не влияет.
        </p>
      )}
      {canEdit && actions.length ? (
        <>
          <label>
            Комментарий
            <textarea
              rows={2}
              placeholder="Что произошло?"
              value={note}
              maxLength={2000}
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          <div className="actions">
            {actions.map((s, i) => (
              <button
                key={s}
                disabled={busy}
                className={i === 0 ? "cta" : "outlineBtn"}
                onClick={() => submit(s)}
              >
                {i === 0 && <Check size={17} />}
                {labels[s]}
              </button>
            ))}
          </div>
        </>
      ) : (
        <p>{note}</p>
      )}
    </Modal>
  );
}

export function Report({
  stats,
  trend,
  period,
  salons,
  all,
  demo,
  superuser,
}: {
  stats?: Stats;
  trend: Stats["daily"];
  period: string;
  salons: Salon[];
  all: Camera[];
  demo: boolean;
  superuser: boolean;
}) {
  const [ranking, setRanking] = useState<(Stats & { name: string; tenant_id: string })[]>([]);
  useEffect(() => {
    if (!superuser || demo) return;
    let active = true;
    req<typeof ranking>("/analytics/redbook/ranking?" + period)
      .then((x) => {
        if (active) setRanking(x);
      })
      .catch((e) => toast.error(errorMessage(e)));
    return () => {
      active = false;
    };
  }, [period, demo, superuser]);
  if (!stats) return null;
  const list = demo ? salons.map((s) => ({ ...stats, name: s.name, tenant_id: s.id })) : ranking;
  return (
    <>
      <div className="sheet form">
        <h2>Динамика за 14 дней</h2>
        <p className="muted">Показаны дни с учтёнными замечаниями. Под столбцами — среднее время реакции.</p>
        <div className="chart">
          {trend.map((d) => (
            <div key={d.date} title={d.date}>
              <b>{d.score}</b>
              <i style={{ height: Math.max(d.score, 1) }} />
              <span>{d.date.slice(5).split("-").reverse().join(".")}</span>
              <small>{duration(d.avg_response_seconds)}</small>
            </div>
          ))}
          {!trend.length && <p className="muted">Пока нет данных</p>}
        </div>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <div className="sheet form">
          <h2>Замечания по главам</h2>
          {Object.entries(stats.chapters).map(([chapter, n]) => (
            <div className="row" key={chapter}>
              {chapter}
              <b>{n}</b>
            </div>
          ))}
          {!stats.total && "Нет замечаний"}
        </div>
        <div className="sheet form">
          <h2>Точность по правилам</h2>
          <p className="muted">Доля подтверждённых среди устранённых и ложных срабатываний.</p>
          {Object.entries(stats.precision).map(([rule, n]) => (
            <div className="row" key={rule}>
              {rule}
              <b>{n == null ? "—" : Math.round(n * 100) + "%"}</b>
            </div>
          ))}
        </div>
      </div>
      {superuser && (
        <div className="sheet form">
          <h2>Рейтинг салонов</h2>
          {list.map((x) => (
            <div className="row" key={x.tenant_id}>
              {x.name}
              <strong>
                {all.some((c) => c.tenant_id === x.tenant_id && covered(c)) || (x.total && !demo)
                  ? x.score + " / 100"
                  : "Нет данных"}
              </strong>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
