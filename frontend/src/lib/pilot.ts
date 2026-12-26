import type { Alert } from "./api";

export type Status = "new" | "acknowledged" | "resolved" | "false_positive" | "disputed";
export type Salon = { id: string; name: string; timezone?: string };
export type Remark = Alert & {
  tenant_id: string;
  timezone?: string;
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
  last_seen_at?: string | null;
  ended_at?: string | null;
  absence_started_at?: string | null;
  absence_seconds?: number | null;
  score_penalty: number;
  vlm_verdict?: { status: string; confidence?: number; reason: string };
};
export type Plan = { timezone: string; closed: boolean; schedule: Record<string, string[][]> };
export type Stats = {
  score: number;
  total: number;
  pending_review?: number;
  remarks?: Remark[];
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
export function deskDuration(seconds: number) {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (!hours && !minutes) return `${seconds} с`;
  const prefix = hours ? `${hours} ч ${String(minutes).padStart(2, "0")}` : minutes;
  return `${prefix} мин ${String(seconds % 60).padStart(2, "0")} с`;
}
