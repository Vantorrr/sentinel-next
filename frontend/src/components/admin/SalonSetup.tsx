"use client";
import { useState } from "react";
import {
  ArrowRight,
  Check,
  ChevronLeft,
  KeyRound,
  Scan,
  Video,
  Bell,
  Clock3,
  BookOpenCheck,
} from "lucide-react";
import type { Camera, TenantSummary } from "@/lib/api";
import type { Tab } from "../dashboard/Sidebar";
import { PersonalKey, usePersonalKeyGuard } from "./PersonalKey";
import { Modal } from "../dashboard/OverviewPanel";

export function readiness(tenant: TenantSummary, cameras: Camera[]) {
  const scoped = cameras.filter((c) => c.tenant_id === tenant.id && c.enabled);
  const online = scoped.filter((c) => c.stream_status === "online");
  const desk = tenant.reception_camera_ids ?? [],
    entry = tenant.entrance_camera_ids ?? [];
  const receptionOk = scoped.some(
    (c) => desk.includes(c.id) && c.entry_reception_checks?.includes("RB-CH11-RECEPTION-EMPTY"),
  );
  const entranceOk = scoped.some(
    (c) => entry.includes(c.id) && c.entry_reception_checks?.includes("RB-CH3-UNATTENDED"),
  );
  const zones = !!(desk.length && entry.length);
  const noSignal = scoped.length > 0 && online.length !== scoped.length;
  const shift = tenant.shift_chats || 0,
    verified = tenant.confirmed_chats || 0;
  const tested = shift > 0 && verified === shift;
  const steps = [
    {
      id: "cameras",
      label: "Камеры",
      icon: Video,
      done: !!scoped.length && !noSignal,
      hint: !scoped.length
        ? "Выберите регистратор и каналы для этого салона."
        : "Проверьте камеры без снимков. Откройте карточку, чтобы увидеть причину.",
    },
    {
      id: "zones",
      label: "Зоны",
      icon: Scan,
      done: zones,
      hint: !desk.length
        ? "Отметьте «Ресепшен» с обязательным сотрудником и «За стойкой» на одной камере."
        : "Отметьте вход в салон. Улицу в проверку сервиса не включайте.",
    },
    {
      id: "access",
      label: "Владелец",
      icon: KeyRound,
      done: !!tenant.owner_keys,
      hint: "Выпустите для владельца личный ключ этого салона и передайте его отдельно.",
    },
    {
      id: "notifications",
      label: "Telegram",
      icon: Bell,
      done: tested,
      hint: !shift
        ? "Добавьте получателя «Смена». Ему придут срочные замечания сразу."
        : "Нажмите «Проверить доставку» у смены. Подтверждено чатов — " + verified + " из " + shift + ".",
    },
    {
      id: "schedule",
      label: "Смена",
      icon: Clock3,
      done: !tenant.closed,
      hint: "Проверьте расписание, отключите «Временно закрыть салон» и сохраните. Это запустит проверки в часы работы.",
    },
    {
      id: "book",
      label: "Правила",
      icon: BookOpenCheck,
      done: !!tenant.working_now && receptionOk && entranceOk,
      hint: tenant.working_now
        ? "Проверьте, что оба таймера включены. После разметки дождитесь новых кадров со входа и стойки."
        : "Вне смены таймеры на паузе. Во время работы подтвердим проверку входа и стойки.",
    },
  ] as const;
  const next = steps.find((x) => !x.done);
  const ready = tenant.is_active && !next;
  const status = !tenant.is_active
    ? "Отключён"
    : noSignal
      ? "Нет связи"
      : !scoped.length
        ? "Нет камер"
        : !zones
          ? "Нужна разметка"
          : tenant.closed
            ? "На паузе"
            : !tenant.working_now
              ? "Вне смены"
              : !receptionOk || !entranceOk
                ? "Проверить ИИ"
                : !tested
                  ? "Проверить Telegram"
                  : !tenant.owner_keys
                    ? "Нет ключа владельца"
                    : "В работе";
  return {
    steps,
    next,
    ready,
    status,
    online: online.length,
    count: scoped.length,
    noSignal,
    shift,
    verified,
  };
}

export function SalonSetup({
  tenant,
  cameras,
  go,
  leave,
  tab,
  reload,
}: {
  tenant: TenantSummary;
  cameras: Camera[];
  go: (tab: Tab) => void;
  leave: () => void;
  tab: Tab;
  reload: () => void;
}) {
  const [access, setAccess] = useState(false);
  const guard = usePersonalKeyGuard();
  function closeAccess() {
    setAccess(false);
    reload();
  }
  const { steps, next, ready } = readiness(tenant, cameras);
  function visit(target: (typeof steps)[number]["id"]) {
    if (target === "access") setAccess(true);
    else go(target);
  }
  return (
    <section className="setupSteps" aria-label="Подключение салона">
      <div className="row flex-wrap gap-2">
        <button className="link" onClick={leave}>
          <ChevronLeft size={16} />К салонам
        </button>
        <strong>{tenant.name}</strong>
        <span className="text-xs muted">
          {steps.filter((s) => s.done).length} из {steps.length} шагов
        </span>
      </div>
      <div className="setupTrack">
        {steps.map((s, i) => (
          <button
            key={s.id}
            aria-current={tab === s.id ? "step" : undefined}
            className={s.done ? "complete" : ""}
            onClick={() => visit(s.id)}
          >
            <span>{s.done ? <Check size={14} /> : i + 1}</span> {s.label}
            <s.icon size={16} />
          </button>
        ))}
      </div>
      <div className="row flex-wrap gap-2 text-sm">
        <p className="flex-1 min-w-[180px]">
          {ready ? "Камеры, правила и доставка смене проверены." : next?.hint}
        </p>
        {next && next.id !== tab && (
          <button className="link" onClick={() => visit(next.id)}>
            {next.id === "access" ? "Выдать ключ" : next.label}
            <ArrowRight size={15} />
          </button>
        )}
        {ready && (
          <button className="cta" onClick={() => go("overview")}>
            К обзору
          </button>
        )}
      </div>
      {access && (
        <Modal title="Доступ владельца" close={() => guard.requestClose(closeAccess)}>
          <PersonalKey tenant={tenant} initialOpen guard={guard} finish={closeAccess} />
        </Modal>
      )}
    </section>
  );
}
