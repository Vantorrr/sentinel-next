import { ChevronDown, ChevronRight } from "lucide-react";
import type { Stats } from "@/lib/pilot";

type Props = { stats: Stats; day: string; onReview: () => void };

export function ScoreDetails({ stats, day, onReview }: Props) {
  const rows = (stats.remarks ?? []).filter((r) => r.status !== "false_positive" && r.status !== "disputed");
  const groups = new Map<string, { title: string; penalty: number; count: number }>();
  let deducted = 0;
  let pending = 0;
  for (const row of rows) {
    const title = row.title || row.remark_code || "Замечание";
    const penalty = row.score_penalty;
    const key = `${penalty}:${title}`;
    const group = groups.get(key);
    if (group) group.count++;
    else groups.set(key, { title, penalty, count: 1 });
    deducted += penalty;
    if (row.status === "new") pending++;
  }
  // The endpoint calculates the full day but only returns the latest 100 remarks.
  const complete = rows.length === stats.total && Math.max(0, 100 - deducted) === stats.score;
  const date = new Date(day + "T12:00").toLocaleDateString("ru", { dateStyle: "long" });

  return (
    <details className="sheet group">
      <summary className="flex min-h-11 list-none items-center gap-3 [&::-webkit-details-marker]:hidden">
        <span className="shrink-0 rounded-xl bg-blue-50 px-3 py-2 text-blue-700 tabular-nums">
          {stats.score} / 100
        </span>
        <span className="grow">
          Как рассчитан балл
          <small className="block">{date}</small>
        </span>
        <ChevronDown size={18} className="text-slate-500 group-open:rotate-180" />
      </summary>
      <div className="mt-4 grid gap-3 border-t border-slate-100 pt-4 text-sm">
        <p>Каждый день салон начинает со 100 баллов. У каждого правила свой вычет. Минимальная оценка — 0.</p>
        {complete ? (
          <dl className="grid gap-2">
            {Array.from(groups, ([key, { title, penalty, count }]) => (
              <div key={key} className="row">
                <dt className="min-w-0 break-words">{title}</dt>
                <dd className="shrink-0 tabular-nums">
                  {count} × {penalty} <b className="ml-2">{penalty ? `−${count * penalty}` : "0"}</b>
                </dd>
              </div>
            ))}
            <div className="row rounded-lg bg-slate-50 px-3 py-2 font-semibold">
              <dt>За день</dt>
              <dd className="tabular-nums">
                {deducted > 100 ? `100 − ${deducted} → 0` : `100 − ${deducted} = ${stats.score}`}
              </dd>
            </div>
          </dl>
        ) : (
          <p>Учтено за день — {stats.total}. Разбивка по правилам недоступна, пока загружена только часть списка.</p>
        )}
        <p className="muted">
          Новые замечания уже влияют на балл. Статусы «В работе» и «Устранено» сохраняют вычет.
          Ложные и оспоренные замечания исключены. Если у одного эпизода отсутствия за стойкой
          несколько карточек с одинаковым началом отсчёта, баллы снимаются один раз.
        </p>
        {stats.total > 0 && (
          <button type="button" className="link justify-self-start" onClick={onReview}>
            Перейти к замечаниям{complete && pending > 0 && ` · новых ${pending}`} <ChevronRight size={16} />
          </button>
        )}
      </div>
    </details>
  );
}
