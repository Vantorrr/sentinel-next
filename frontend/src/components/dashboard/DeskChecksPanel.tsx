"use client";

import { useEffect, useState } from "react";
import { req } from "@/lib/api";
import { clock } from "@/lib/pilot";

type DeskChecks = {
  frames: number;
  occupied: number;
  uncertain: number;
  not_seen: number;
  pauses: number;
  vetoes: number;
  first_at: string | null;
  last_at: string | null;
};

type Props = { period: string; timezone: string; current: boolean };

export function DeskChecksPanel({ period, timezone, current }: Props) {
  const [data, setData] = useState<DeskChecks | null>(null);
  useEffect(() => {
    const request = new AbortController();
    let loading = false;
    async function load() {
      if (document.hidden || loading) return;
      loading = true;
      try {
        const checks = await req<DeskChecks>("/analytics/desk-checks?" + period, { signal: request.signal });
        if (!request.signal.aborted) setData(checks);
      } catch {
        // Never show counts from an earlier response as current during an outage.
        if (!request.signal.aborted) setData(null);
      } finally {
        loading = false;
      }
    }
    void load();
    const timer = current ? window.setInterval(load, 30_000) : undefined;
    document.addEventListener("visibilitychange", load);
    return () => {
      request.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", load);
    };
  }, [period, current]);

  if (!data?.frames) return null;
  const groups = [
    { label: "Виден", count: data.occupied, color: "bg-emerald-500" },
    { label: "Неясно", count: data.uncertain, color: "bg-slate-300" },
    { label: "Не виден", count: data.not_seen, color: "bg-amber-500" },
  ];
  return (
    <section className="sheet grid min-w-0 gap-3 tabular-nums" aria-label="Проверки ресепшена за день">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2>Проверки ресепшена</h2>
        <span className="text-sm font-semibold">Кадров за день · {data.frames.toLocaleString("ru")}</span>
      </div>
      <div className="muted flex flex-wrap gap-x-5 gap-y-1">
        <span>Первый кадр · {clock(data.first_at ?? undefined, timezone, true)}</span>
        <span>Последний · {clock(data.last_at ?? undefined, timezone, true)}</span>
        <span>Возобновлений после пауз · {data.pauses}</span>
      </div>
      <div className="grid gap-2">
        <p className="text-sm font-semibold">Сотрудник за стойкой</p>
        <div className="flex h-2 overflow-hidden rounded-full" aria-hidden="true">
          {groups.map(({ label, count, color }) => (
            <div key={label} className={color} style={{ width: (100 * count) / data.frames + "%" }} />
          ))}
        </div>
        <dl className="grid grid-cols-3 gap-x-1 sm:flex sm:gap-x-8">
          {groups.map(({ label, count, color }) => (
            <div key={label} className="flex flex-col gap-1 sm:flex-row sm:items-baseline sm:gap-2">
              <dt className="flex items-center gap-1 text-xs">
                <i className={`size-2 shrink-0 rounded-full ${color}`} aria-hidden="true" />
                {label}
              </dt>
              <dd className="text-sm font-semibold">{count.toLocaleString("ru")}</dd>
            </div>
          ))}
        </dl>
      </div>
      <p className="muted">
        {data.vetoes > 0 && (
          <>
            Дополнительная проверка остановила отсчёт отсутствия на {data.vetoes.toLocaleString("ru")} из{" "}
            {data.uncertain.toLocaleString("ru")} неясных кадров.{" "}
          </>
        )}
        Здесь посчитаны кадры. Для проверки нарушений и пропусков нужна запись смены.
      </p>
    </section>
  );
}
