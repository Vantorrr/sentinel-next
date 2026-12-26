"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  BookOpen,
  Check,
  ChevronDown,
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
  dayString,
  deskDuration,
  duration,
  severity,
  statuses,
  type Salon,
  type Stats,
  type Remark,
  type Status,
} from "@/lib/pilot";
import { chatApi, errorMessage, req, type Camera } from "@/lib/api";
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
  return c.rules_active === true;
}
export function Metrics({
  stats,
  pending,
  trend,
  rows,
  cams,
  go,
  historical,
}: {
  stats?: Stats;
  pending: number;
  trend: Stats["daily"];
  rows: Remark[];
  cams: Camera[];
  go: (id: Tab) => void;
  historical: boolean;
}) {
  const online = cams.filter((x) => x.stream_status === "online").length;
  const score = stats && (stats.total || pending || (!historical && cams.some(covered))) ? stats.score : null;
  const open = rows.filter((x) => x.status === "new" || x.status === "acknowledged").length;
  const response = trend.flatMap((x) => (x.avg_response_seconds == null ? [] : [x.avg_response_seconds]));
  const prev = trend.at(-2)?.score;
  const reaction = duration(stats?.avg_response_seconds);
  const analyzed = cams.filter((c) => c.analysis_active).length;
  return (
    <section className="metrics overviewMetrics" aria-label="Сводка" aria-busy={!stats}>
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
        <svg className="scoreRing" data-empty={score === null} viewBox="0 0 68 68" aria-hidden="true">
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
        <strong data-long={(stats?.total ?? 0) > 9999}>{stats?.total ?? "—"}</strong>
        <span>
          {!stats ? (
            "Загрузка…"
          ) : pending && !stats.total ? (
            "Учтено за день"
          ) : stats.critical ? (
            <>
              <b className="err">{stats.critical} критич.</b>
              <span className="hidden md:inline"> из {stats.total}</span>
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
        <strong data-long={reaction.length > 6}>{reaction}</strong>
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
        <strong data-long={cams.length >= 100}>
          {stats ? online : "—"}
          <small> / {cams.length}</small>
        </strong>
        <span>
          {!stats ? "Загрузка…" : !cams.length ? "Нет камер" : online > 0 ? (
            <>
              <span className="md:hidden">Анализ · {analyzed} из {cams.length}</span>
              <span className="hidden md:inline">ИИ работает · {analyzed} из {cams.length}</span>
            </>
          ) : (
            <>
              <span className="md:hidden">Нет снимков</span>
              <span className="hidden md:inline">Снимки не поступают</span>
            </>
          )}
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

export function ReviewQueue({ count, open }: { count: number; open: () => void }) {
  return (
    <button
      type="button"
      className="flex items-center gap-3 rounded-2xl border border-amber-200 bg-amber-50 px-3 py-2.5 text-left text-amber-950 hover:bg-amber-100 md:px-4"
      onClick={open}
    >
      <span className="grid min-h-9 min-w-9 shrink-0 place-items-center rounded-xl bg-amber-100 px-2 text-base font-bold tabular-nums">
        {count}
      </span>
      <span className="min-w-0 grow">
        <strong className="block text-sm">На проверке</strong>
        <span className="block text-xs leading-5 text-amber-900">Пока без вычета баллов</span>
      </span>
      <span className="hidden text-sm font-semibold md:inline">Посмотреть</span>
      <ChevronRight className="shrink-0" size={18} aria-hidden />
    </button>
  );
}

function isDeskRemark(item: Remark) {
  return item.remark_code === "RB-CH11-RECEPTION-EMPTY" || item.type === "staff.absent";
}

function dismissedDesk(item: Remark) {
  return isDeskRemark(item) && item.status === "false_positive";
}

function measuredDesk(item: Remark) {
  // The detector skips gaps and counts from before the first alert. Wall time cannot recover this.
  const seconds = item.absence_seconds;
  if (!isDeskRemark(item) || !item.absence_started_at || !item.last_seen_at) return null;
  return seconds != null && Number.isSafeInteger(seconds) && seconds >= 0 ? deskDuration(seconds) : null;
}

function isTimer(item: Remark) {
  return isDeskRemark(item) || item.remark_code === "RB-CH3-UNATTENDED" || item.type === "client.unattended";
}

function reviewTitle(item: Remark, fallback?: string) {
  if (dismissedDesk(item)) return "Проверка ресепшена";
  if (item.status === "disputed" && isTimer(item))
    return isDeskRemark(item) ? "Проверка ресепшена" : "Проверка встречи гостя";
  return item.title || fallback || "Замечание №" + item.id;
}

function ReviewStatus({ item }: { item: Remark }) {
  const pending = item.status === "new" && !!item.ended_at;
  return (
    <span className={pending ? "pill" : "pill " + item.status}>
      <span className="sr-only">Разбор · </span>
      {pending ? "Ждёт разбора" : statuses[item.status]}
    </span>
  );
}

function escalation(level: number) {
  if (level === 1) return "Уровень 1 · Управляющий";
  if (level === 2) return "Уровень 2 · Владелец";
  return level > 0 ? "Уровень " + level : "Смена · Без эскалации";
}

function localTime(at: string, start: string, timeZone: string, seconds = true) {
  const date = new Date(at);
  const sameDay = dayString(timeZone, date) === dayString(timeZone, new Date(start));
  const time = clock(at, timeZone, seconds);
  return sameDay ? time : time + ", " + date.toLocaleDateString("ru", { timeZone });
}

function Episode({ item, zone, compact = false }: { item: Remark; zone: string; compact?: boolean }) {
  const at = (stamp: string) => localTime(stamp, item.created_at, zone, !compact);
  const desk = isDeskRemark(item);
  const last = item.last_seen_at && at(item.last_seen_at);
  const end = item.ended_at && at(item.ended_at);
  const dismissed = dismissedDesk(item);
  const elapsed = measuredDesk(item);
  let seen = last && `Последнее подтверждение в ${last}`;
  let ended = end && (compact ? `С ${end} нет подтверждений ИИ` : `С ${end} ИИ больше не подтверждает нарушение`);
  if (item.status === "disputed" && !desk) {
    seen = last && `Последняя отметка ИИ в ${last}`;
    ended = end && `Наблюдение завершено в ${end}`;
  } else if (desk) {
    if (last) {
      seen = dismissed
        ? `Последняя отметка ИИ в ${last}`
        : compact ? `ИИ счёл стойку пустой в ${last}` : `В ${last} ИИ в последний раз счёл стойку пустой`;
    }
    if (end) ended = `Наблюдение ИИ завершено в ${end}`;
    // Expiration reuses the last confirmation time. There was no separate observation of a return.
    if (item.last_seen_at && item.ended_at && Date.parse(item.ended_at) === Date.parse(item.last_seen_at)) {
      ended = compact ? `После ${last} нет новых подтверждений` : "Новых подтверждений нет";
    }
  }
  if (compact)
    return (
      <small className="remarkObservation text-slate-600">
        {elapsed ? (
          <>
            <span className="font-semibold tabular-nums text-blue-800">{elapsed}</span> по кадрам
            {end && " · наблюдение завершено"}
          </>
        ) : ended || seen || "Нет данных о подтверждениях ИИ"}
      </small>
    );
  return (
    <section className="reviewObservation rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
      <h3 className="mb-1 flex flex-wrap items-center justify-between gap-x-2 font-semibold">
        <span className="inline-flex items-center gap-2">
          <Video size={16} aria-hidden /> Наблюдение ИИ
        </span>
        {elapsed && <span className="text-lg font-bold tabular-nums text-blue-800">{elapsed}</span>}
      </h3>
      {elapsed && item.absence_started_at ? (
        <>
          <p>{dismissed ? "Срабатывание признано ложным." : "На снимках ИИ не видел сотрудника за стойкой."}</p>
          <p className="tabular-nums">
            Первая отметка в {at(item.absence_started_at)}. Последняя в {last}.
          </p>
        </>
      ) : seen && <p>{seen}.</p>}
      {ended && <p>{ended}.</p>}
      {elapsed ? (
        <p className="muted mt-1 text-xs">
          Пропуски кадров в расчёт не входят.{!dismissed && " Точное время ухода и возвращения неизвестно."}
        </p>
      ) : desk && ended && <p>По этим отметкам нельзя определить время ухода и возвращения сотрудника.</p>}
      {!seen && !ended && <p>Нет данных о последних подтверждениях.</p>}
      {(item.status === "new" || item.status === "acknowledged" || item.status === "disputed") && (
        <p className={"muted mt-1 text-xs" + (ended ? "" : " md:hidden")}>
          Перед закрытием замечания проверьте, что произошло.
        </p>
      )}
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
  level: string;
  setLevel: (v: string) => void;
  paginated: boolean;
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
  level,
  setLevel,
  paginated,
  ready,
}: ListProps) {
  const [query, search] = useState("");
  const display = compact
    ? rows.slice(0, 5)
    : rows.filter(
        (x) =>
          [reviewTitle(x), x.title, x.remark_code, x.zone_name, x.description, salons.find((s) => s.id === x.tenant_id)?.name]
            .join(" ")
            .toLowerCase()
            .includes(query.toLowerCase()),
      );
  return (
    <section className="sheet ledger remarkList" aria-busy={!ready}>
      {compact ? (
        <div className="row ledgerHead">
          <h2>Последние замечания</h2>
          <button className="link" aria-label="Все замечания" onClick={full}>
            <span className="md:hidden">Все</span>
            <span className="hidden md:inline">Все замечания</span>
            <ChevronRight size={16} />
          </button>
        </div>
      ) : (
        <div className="tools">
          <label>
            <Search size={16} />
            <input
              aria-label="Поиск"
              placeholder={paginated ? "Поиск на странице" : "Поиск по замечаниям"}
              value={query}
              onChange={(e) => search(e.target.value)}
            />
          </label>
          <label className="remarkFilter">
            <Filter size={15} />
            <span className="md:hidden" aria-hidden>
              {filter === "new" ? "Новые" : statuses[filter as Status] || "Все статусы"}
            </span>
            <ChevronDown className="md:hidden" size={15} />
            <select aria-label="Статус" value={filter} onChange={(e) => setFilter(e.target.value)}>
              <option value="">Все статусы</option>
              {Object.entries(statuses).map(([v, n]) => (
                <option key={v} value={v}>
                  {v === "new" ? "Новые и ждущие разбора" : n}
                </option>
              ))}
            </select>
          </label>
          <label className="remarkFilter">
            <span className="md:hidden" aria-hidden>{severity[level] || "Важность"}</span>
            <ChevronDown className="md:hidden" size={15} />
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
            <span>Создано</span>
            <span>Разбор</span>
          </div>
          {display.map((item) => {
            const salon = salons.find((x) => x.id === item.tenant_id);
            const zone = item.timezone || salon?.timezone || timezone;
            return (
              <button key={item.id} className="entry" onClick={() => select(item)}>
                <div className="what">
                  <span className="thumb">
                    <Picture path={item.snapshot_url} />
                  </span>
                  <div className="remarkText min-w-0 wrap-anywhere">
                    <strong>{reviewTitle(item, item.description || item.type)}</strong>
                    <small className="remarkZone">
                      {item.zone_name || cams.find((x) => x.id === item.camera_id)?.name || item.camera_id}
                    </small>
                    {isTimer(item) && <Episode item={item} zone={zone} compact />}
                  </div>
                </div>
                <span className="where wrap-anywhere">
                  <span className="remarkSalon">{salon?.name || "Мой салон"}</span>
                  {item.escalated_level > 0 && (
                    <small className="remarkEscalation mt-1 block text-[11px] text-slate-600">
                      <span className="hidden md:inline">{escalation(item.escalated_level)}</span>
                      <span className="md:hidden" aria-label={escalation(item.escalated_level)}>
                        {item.escalated_level === 1 ? "Управляющий" : item.escalated_level === 2 ? "Владелец" : escalation(item.escalated_level)}
                      </span>
                    </small>
                  )}
                </span>
                <span className="level">
                  <i className={item.severity} />
                  {severity[item.severity] || item.severity}
                </span>
                <time dateTime={item.created_at}>{clock(item.created_at, zone)}</time>
                <ReviewStatus item={item} />
                <ChevronRight size={16} />
              </button>
            );
          })}
        </>
      ) : (
        <div className="empty">
          <ClipboardCheck size={24} />
          {!ready
            ? "Загружаем замечания…"
            : query && paginated
              ? "На этой странице совпадений нет"
            : filter === "disputed" && !query && !level
              ? "Нет случаев на проверке"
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
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
      aria-label={title}
    >
      <div className="form">
        <div className="row dialogBar">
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

const timerQuestions: Record<string, string> = {
  "RB-CH11-RECEPTION-EMPTY": "Может ли мастер подменить администратора?",
  "RB-CH3-UNATTENDED": "Как приветствовать гостя при входе?",
};

function BookReference({ tenantId, question }: { tenantId: string; question: string }) {
  const [available, setAvailable] = useState(false);
  const [reply, setReply] = useState<Awaited<ReturnType<typeof chatApi.ask>>>();
  const [failed, setFailed] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    chatApi.bookStatus(tenantId, controller.signal).then(
      (status) => {
        if (!controller.signal.aborted) setAvailable(status.available);
      },
      () => setAvailable(false),
    );
    return () => {
      controller.abort();
      pending.current?.abort();
    };
  }, [tenantId]);

  async function load() {
    if (!available || pending.current || reply) return;
    const controller = new AbortController();
    pending.current = controller;
    setFailed(false);
    try {
      const result = await chatApi.ask(question, [], "book", tenantId, controller.signal);
      if (!controller.signal.aborted) setReply(result);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      pending.current = null;
    }
  }

  if (!available) return null;
  return (
    <details
      className="mt-2 border-t border-blue-100 pt-2 text-sm"
      onToggle={(e) => {
        if (e.currentTarget.open) void load();
      }}
    >
      <summary className="font-semibold text-blue-700">Сверить с книгой</summary>
      <div className="mt-2 space-y-2 text-slate-700">
        <strong>{question}</strong>
        {failed ? (
          <div className="flex flex-wrap gap-2" role="alert">
            Не удалось получить выдержку.
            <button type="button" onClick={load}>Повторить</button>
          </div>
        ) : reply ? (
          <>
            <p className="whitespace-pre-wrap wrap-anywhere">{reply.answer}</p>
            {reply.sources?.map((source, i) => (
              <details key={i} className="group rounded-xl bg-white px-3 py-2 text-[13px]">
                <summary className="font-medium text-rose-800">
                  Страница {source.page}{source.ocr && " · Текст со скана"}
                  <span className="mt-1 line-clamp-2 font-normal text-slate-600 wrap-anywhere group-open:hidden">
                    {source.excerpt}
                  </span>
                </summary>
                <blockquote className="mt-2 whitespace-pre-wrap wrap-anywhere">{source.excerpt}</blockquote>
              </details>
            ))}
          </>
        ) : (
          <p role="status">Ищу выдержку…</p>
        )}
        <p className="text-xs text-slate-600">
          Порог в секундах задан в настройках пилота. Сверьте ситуацию с кадрами и пояснениями сотрудников.
        </p>
      </div>
    </details>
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
  const salon = salons.find((s) => s.id === item.tenant_id);
  const zone = item.timezone || salon?.timezone || timezone;
  const timer = isTimer(item);
  const dismissed = dismissedDesk(item);
  const question = item.remark_code && timerQuestions[item.remark_code];
  return (
    <Modal title={reviewTitle(item)} close={close}>
      <div className="reviewMeta row flex-wrap">
        <small>{salon?.name || "Мой салон"}</small>
        <small>
          Создано{" "}
          <time dateTime={item.created_at}>
            {new Date(item.created_at).toLocaleString("ru", {
              timeZone: zone,
              timeZoneName: "short",
            })}
          </time>
        </small>
      </div>
      {timer && <Episode item={item} zone={zone} />}
      <section className="reviewDecision space-y-1 text-sm">
        <div className="row flex-wrap">
          <strong>Разбор замечания</strong>
          <ReviewStatus item={item} />
        </div>
        {item.status === "disputed" ? (
          <p>
            Баллы не сняты.{" "}
            {!item.acknowledged_at && (
              <>
                {timer && !isDeskRemark(item) && "Гостя могли встретить раньше. "}
                Для спорных случаев автоуведомления смене в Telegram отключены.
              </>
            )}
          </p>
        ) : (timer || item.escalated_level > 0) && <p className="muted">{escalation(item.escalated_level)}</p>}
        {item.acknowledged_at && item.acknowledged_at !== item.resolved_at && (
          <p>Первая реакция в {localTime(item.acknowledged_at, item.created_at, zone)}</p>
        )}
        {item.resolved_at && <p>Решение принято в {localTime(item.resolved_at, item.created_at, zone)}</p>}
      </section>
      {item.snapshot_url ? (
        <figure className="shrink-0">
          <div className="reviewEvidence evidence">
            <Picture path={item.snapshot_url} />
          </div>
          {isDeskRemark(item) && <figcaption className="muted mt-1 text-xs">Снимок при создании замечания</figcaption>}
        </figure>
      ) : (
        <p className="muted">Снимок недоступен или срок хранения истёк.</p>
      )}
      <div className="reviewDescription">
        <strong>
          {item.zone_name || camera?.name} · {severity[item.severity]}
        </strong>
        {!dismissed && !measuredDesk(item) && (
          <>
            {timer && <p className="muted mt-2 text-xs">При создании замечания</p>}
            <p>{item.description}</p>
          </>
        )}
      </div>
      {!dismissed && item.vlm_verdict && (
        <p className="reviewVisual muted">
          Визуальная проверка · {item.vlm_verdict.reason}{" "}
          {item.vlm_verdict.confidence != null && Math.round(item.vlm_verdict.confidence * 100) + "%"}
        </p>
      )}
      <div className="notice reviewSource">
        <strong>{item.chapter}</strong> {item.source_ref}
        {!dismissed && <p>{item.action}</p>}
        <small>
          {item.remark_code} ·{" "}
          {["disputed", "false_positive"].includes(item.status) || !item.score_penalty
            ? "Без штрафа"
            : `−${item.score_penalty} баллов`}
        </small>
        {timer && question && item.tenant_id && (
          <BookReference key={item.tenant_id + ":" + item.id} tenantId={item.tenant_id} question={question} />
        )}
      </div>
      {item.status === "disputed" && item.score_penalty > 0 && (
        <p className="muted">
          Если подтвердить замечание, оценка за день снизится на {item.score_penalty} баллов. Ложное
          срабатывание на оценку не влияет.
        </p>
      )}
      {canEdit && actions.length ? (
        <>
          <label className="reviewComment">
            Комментарий
            <textarea
              rows={2}
              placeholder="Что произошло?"
              value={note}
              maxLength={2000}
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          <div className="actions reviewActions" data-status={item.status}>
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
        <p className="reviewNote">{note}</p>
      )}
    </Modal>
  );
}

export function Report({
  stats,
  trend,
  period,

  all,

  superuser,
}: {
  stats?: Stats;
  trend: Stats["daily"];
  period: string;

  all: Camera[];

  superuser: boolean;
}) {
  const [ranking, setRanking] = useState<(Stats & { name: string; tenant_id: string })[]>([]);
  useEffect(() => {
    if (!superuser) return;
    let active = true;
    req<typeof ranking>("/analytics/redbook/ranking?" + period)
      .then((x) => {
        if (active) setRanking(x);
      })
      .catch((e) => toast.error(errorMessage(e)));
    return () => {
      active = false;
    };
  }, [period, superuser]);
  if (!stats) return null;

  return (
    <>
      <div className="sheet form overviewTrend">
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
      <div className="overviewBreakdown grid gap-4 md:grid-cols-2">
        <div className="sheet form">
          <h2>Замечания по главам</h2>
          {Object.entries(stats.chapters).map(([chapter, n]) => (
            <div className="row" key={chapter}>
              {chapter}
              <b>{n}</b>
            </div>
          ))}
          {!stats.total && (stats.pending_review ? "Пока нет учтённых замечаний" : "Нет замечаний")}
        </div>
        <div className="sheet form">
          <h2>Разбор по правилам</h2>
          <p className="muted">
            Доля замечаний со статусом «Устранено» среди устранённых и ложных. Пропущенные события в расчёт не входят.
          </p>
          {Object.entries(stats.precision).map(([rule, n]) => (
            <div className="row" key={rule}>
              {rule}
              <b>{n == null ? "—" : Math.round(n * 100) + "%"}</b>
            </div>
          ))}
        </div>
      </div>
      {superuser && (
        <div className="sheet form overviewRanking">
          <h2>Рейтинг салонов</h2>
          {ranking.map((x) => (
            <div className="row" key={x.tenant_id}>
              {x.name}
              <strong>
                {all.some((c) => c.tenant_id === x.tenant_id && covered(c)) || x.total || x.pending_review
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
