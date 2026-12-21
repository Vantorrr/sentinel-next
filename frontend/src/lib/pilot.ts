import type { Camera, Alert } from "./api";

export type Status = "new" | "acknowledged" | "resolved" | "false_positive" | "disputed";
export type Salon = { id: string; name: string };
export type Remark = Alert & {
  tenant_id: string;
  title?: string;
  status: Status;
  zone_name?: string;
  action?: string;
  chapter?: string;
  source_ref?: string;
  remark_code?: string;
  snapshot_url?: string;
  acknowledged_at?: string;
  resolved_at?: string;
  resolution_note?: string;
  escalated_level: number;
  ended_at?: string;
  score_penalty: number;
  vlm_verdict?: { status: string; confidence?: number; reason: string };
  sample?: number;
};
export type Plan = { timezone: string; closed: boolean; schedule: Record<string, string[][]> };
export type Stats = {
  score: number;
  total: number;
  critical: number;
  avg_response_seconds: number | null;
  precision: Record<string, number | null>;
  chapters: Record<string, number>;
  daily: { date: string; score: number; total: number; avg_response_seconds: number | null }[];
};
export const statuses: Record<Status, string> = {
  new: "Новое",
  acknowledged: "В работе",
  resolved: "Устранено",
  false_positive: "Ложное",
  disputed: "На проверке",
};
export const severity: Record<string, string> = {
  critical: "Критично",
  high: "Высокая",
  medium: "Средняя",
  low: "Низкая",
};
export const demoSalons = [
  { id: "a", name: "Вай Тай Мытищи" },
  { id: "b", name: "Вай Тай Ленинградка" },
];
export const defaultPlan: Plan = {
  timezone: "Europe/Moscow",
  closed: false,
  schedule: Object.fromEntries(Array.from({ length: 7 }, (_, i) => [i, [["10:00", "22:00"]]])),
};
export const dayString = (timeZone: string, date = new Date()) =>
  date.toLocaleDateString("sv-SE", { timeZone });
export function dayStart(day: string, timeZone: string) {
  const utc = Date.parse(day + "T00:00:00Z");
  let t = utc;
  const fmt = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });
  for (let i = 0; i < 3; i++) {
    const part = Object.fromEntries(fmt.formatToParts(t).map(({ type, value }) => [type, Number(value)]));
    const offset = utc - Date.UTC(part.year, part.month - 1, part.day, part.hour, part.minute, part.second);
    if (!offset) break;
    t += offset;
  }
  return new Date(t).toISOString();
}
export function shift(day: string, n: number) {
  return new Date(Date.parse(day) + n * 86400000).toISOString().slice(0, 10);
}
export const clock = (timestamp: string | undefined, timeZone: string, seconds = false) =>
  timestamp
    ? new Date(timestamp).toLocaleTimeString("ru", {
        timeZone,
        hour: "2-digit",
        minute: "2-digit",
        second: seconds ? "2-digit" : undefined,
      })
    : "—";
export function duration(seconds?: number | null) {
  if (seconds == null) return "—";
  const n = Math.round(seconds);
  return [Math.floor(n / 60), n % 60].map((x) => String(x).padStart(2, "0")).join(":");
}
export function demoCameras(day: string): Camera[] {
  return ["Ресепшен", "Вход", "Зона ожидания", "Вход", "Кабинеты", "Ресепшен", "Коридор"].map((name, i) => ({
    id: "cam" + i,
    tenant_id: i < 3 ? "a" : "b",
    name,
    location_id: i < 3 ? "Мытищи" : "Ленинградка",
    url: "",
    enabled: true,
    running: i < 3,
    stream_status: i < 3 ? "online" : i === 5 ? "timeout" : "offline",
    last_error: i === 5 ? "OPEN000555" : undefined,
    source_type: "hikconnect_openapi",
    hik_channel: i + (i < 3 ? 1 : 2),
    sample: i < 3 ? i : undefined,
    poll_interval_sec: 5,
    last_frame_at: i < 3 ? day + "T14:32:0" + (7 - i * 2) + "+03:00" : undefined,
  }));
}
export function samples(day: string): Remark[] {
  const list: [string, number, number, Status, string, number?][] = [
    ["Гость без внимания", 1, 1, "new", "14:28"],
    ["Ресепшен без присмотра", 0, 3, "acknowledged", "14:12", 90],
    ["Нарушение формы одежды", 0, 0, "new", "13:54"],
    ["Ожидание у чайного стола", 2, 2, "disputed", "13:10"],
    ["Встреча стоя", 0, 0, "resolved", "12:45", 126],
    ["Гость без внимания", 1, 1, "false_positive", "11:23", 112],
  ];
  return list.map(([title, camera, sample, status, time, response], i) => {
    const created_at = day + "T" + time + ":00+03:00";
    const code = [
      "RB-CH3-UNATTENDED",
      "RB-CH11-RECEPTION-EMPTY",
      "RB-CH3-UNIFORM",
      "RB-CH3-UNATTENDED",
      "RB-CH3-STANDING",
      "RB-CH3-UNATTENDED",
    ][i];
    return {
      id: 120 - i,
      title,
      camera_id: "cam" + camera,
      tenant_id: "a",
      sample,
      status,
      created_at,
      type: code,
      remark_code: code,
      chapter:
        i === 1
          ? "Глава 17 — Присмотр за стойкой"
          : i === 2
            ? "Глава 1 — Внешний вид"
            : "Глава 3 — Встреча гостя",
      source_ref: i === 1 ? "§ 17.3 п. 2, с. 52" : i === 2 ? "§ 1.2, с. 5–6" : "§ 3.1, с. 11",
      acknowledged: !!response,
      acknowledged_at: response
        ? new Date(Date.parse(created_at) + response * 1000).toISOString()
        : undefined,
      severity: ["critical", "high", "medium", "critical", "medium", "critical"][i],
      escalated_level: 0,
      score_penalty: [15, 5, 0, 15, 0, 15][i],
      description: [
        "У входа гость ждёт встречи больше 45 секунд.",
        "Стойка оставалась без сотрудника более трёх минут.",
        "Проверьте соответствие одежды стандартам салона.",
        "Гость в зоне ожидания больше 90 секунд.",
        "Проверьте положение администратора при встрече.",
        "У входа ожидал посетитель.",
      ][i],
      action: [
        "Подойдите к гостю, поприветствуйте и предложите помощь.",
        "Вернитесь за стойку и проверьте, есть ли гости у входа.",
        "Сверьте форму с требованиями салона.",
        "Предложите гостю чай или воду.",
        "Встретьте гостя стоя.",
        "Проверьте зону входа.",
      ][i],
    };
  });
}
export function sampleStats(rows: Remark[], day: string): Stats {
  const relevant = rows.filter((x) => x.status !== "false_positive" && x.status !== "disputed");
  const replies = rows.flatMap((x) =>
    x.acknowledged_at ? [Math.max(0, Date.parse(x.acknowledged_at) - Date.parse(x.created_at)) / 1000] : [],
  );
  const score = Math.max(0, 100 - relevant.reduce((s, x) => s + x.score_penalty, 0));
  const avg = replies.length ? replies.reduce((s, x) => s + x, 0) / replies.length : null;
  const precision: Stats["precision"] = {};
  const chapters: Stats["chapters"] = {};
  for (const x of relevant) if (x.chapter) chapters[x.chapter] = (chapters[x.chapter] || 0) + 1;
  for (const code of new Set(rows.map((x) => x.type))) {
    const reviews = rows.filter((x) => x.type === code && ["resolved", "false_positive"].includes(x.status));
    precision[code] = reviews.length
      ? reviews.filter((x) => x.status === "resolved").length / reviews.length
      : null;
  }
  return {
    score,
    avg_response_seconds: avg,
    total: relevant.length,
    critical: relevant.filter((x) => x.severity === "critical").length,
    chapters,
    precision,
    daily: rows.length
      ? [80, 85, 80, 95, 85, 90, 75, 80, 95, 90, 100, 85, 90, score].map((s, i) => ({
          date: shift(day, i - 13),
          score: s,
          total: [3, 2, 4, 3, 6, 5, 4, 5, 2, 4, 3, 5, 2, rows.length][i],
          avg_response_seconds: [132, 120, 128, 95, 107, 91, 107, 82, 84, 108, 76, 108, 100, avg][i],
        }))
      : [],
  };
}
