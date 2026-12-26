"use client";
import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  Building2,
  ChartNoAxesCombined,
  Check,
  ChevronDown,
  ChevronUp,
  ClipboardList,
  Clapperboard,
  LayoutDashboard,
  LogOut,
  MapPinned,
  Ellipsis,
  PanelsTopLeft,
  Scan,
  Search,
  Send,
  Settings2,
  Sparkles,
  Users,
  Video,
  X,
} from "lucide-react";
import { Brand } from "../LoginGate";
import { InstallPrompt } from "../InstallPrompt";
import { authApi } from "@/lib/api";
import type { Salon } from "@/lib/pilot";

export const nav = {
  overview: ["Обзор", LayoutDashboard],
  alerts: ["Замечания", ClipboardList],
  cameras: ["Камеры", Video],
  book: ["Красная книга", BookOpen],
  analytics: ["Аналитика", ChartNoAxesCombined],
  zones: ["Зоны камер", Scan],
  notifications: ["Уведомления", Send],
  schedule: ["Расписание", Settings2],
  events: ["Лента событий", Clapperboard],
  persons: ["Люди", Users],
  heatmap: ["Карта активности", MapPinned],
  admin: ["Салоны и доступы", Building2],
} as const;
export type Tab = keyof typeof nav;

const primary: Tab[] = ["overview", "cameras", "alerts", "book"];

export function MobileTabs({
  active,
  go,
  unread,
  open,
  menu,
}: Pick<Props, "active" | "go" | "unread" | "open"> & { menu: () => void }) {
  return (
    <nav className="mobileTabs" aria-label="Быстрый доступ" inert={open}>
      {primary.map((id) => {
        const [title, Icon] = nav[id];
        return (
          <button
            key={id}
            aria-label={title}
            aria-current={active === id ? "page" : undefined}
            onClick={() => go(id)}
          >
            <span>
              <Icon size={22} />
              {id === "alerts" && unread > 0 && <b aria-hidden>{unread > 99 ? "99+" : unread}</b>}
            </span>
            {id === "book" ? "Книга" : title}
          </button>
        );
      })}
      <button
        aria-label="Меню"
        aria-controls="sections"
        aria-expanded={open}
        aria-current={!primary.includes(active) ? "page" : undefined}
        onClick={menu}
      >
        <span>
          <Ellipsis size={24} />
        </span>
        Ещё
      </button>
    </nav>
  );
}

type Props = {
  active: Tab;
  go: (tab: Tab) => void;
  salons: Salon[];
  salon: string;
  choose: (id: string) => void;
  close: () => void;
  open: boolean;

  unread: number;
  ask: () => void;
};
export function Sidebar({ active, go, salons, salon, choose, close, open, unread, ask }: Props) {
  const [picker, setPicker] = useState(false),
    [search, setSearch] = useState(""),
    [more, setMore] = useState(false);
  const superuser = authApi.isSuperadmin();
  const user = authApi.getUser();
  const dismiss = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement;
    dismiss.current?.focus({ preventScroll: true });
    return () => {
      if (previous instanceof HTMLElement) previous.focus({ preventScroll: true });
    };
  }, [open]);
  const title = salons.find((x) => x.id === salon)?.name || (superuser ? "Все салоны" : user?.tenant_name);
  const name = user?.name || user?.email || "Пользователь";
  const links = (keys: Tab[]) =>
    keys.map((id) => {
      const [label, Icon] = nav[id];
      return (
        <button
          key={id}
          onClick={() => go(id)}
          className={active === id ? "active" : ""}
          aria-current={active === id ? "page" : undefined}
        >
          <Icon size={19} />
          {label}
          {id === "alerts" && unread > 0 && <b className="counter">{unread}</b>}
        </button>
      );
    });
  return (
    <>
      {open && <button className="veil" aria-label="Скрыть панель" onClick={close} />}
      <aside id="sections" className={`side ${open ? "shown" : ""}`} aria-label="Разделы кабинета">
        <div className="row">
          <Brand />
          <button className="hamb" ref={dismiss} onClick={close} aria-label="Закрыть меню">
            <X />
          </button>
        </div>
        <button
          className="location"
          disabled={!superuser}
          aria-expanded={picker}
          onClick={() => {
            setPicker(!picker);
            setSearch("");
          }}
        >
          <span className="lotus">
            <svg
              width="26"
              viewBox="0 0 32 32"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.7"
              strokeLinejoin="round"
            >
              <path d="M16 26C10 22 7 15 16 4c9 11 6 18 0 22ZM16 26C5 26 3 19 2 11c8 2 12 6 14 15Zm0 0c11 0 13-7 14-15-8 2-12 6-14 15Z" />
            </svg>
          </span>
          <span>
            <strong>Вай Тай</strong>
            <small>{title?.replace(/^Вай Тай /, "")}</small>
          </span>
          {superuser && <ChevronDown size={16} />}
        </button>
        {picker && (
          <>
            <button className="dismiss" aria-label="Отменить" onClick={() => setPicker(false)} />
            <div className="picker sheet">
              <label>
                <Search size={16} />
                <input
                  autoFocus
                  placeholder="Найти салон"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </label>
              {[{ id: "", name: "Все салоны" }, ...salons]
                .filter((x) => x.name.toLowerCase().includes(search.toLowerCase()))
                .map((x) => (
                  <button
                    key={x.id}
                    onClick={() => {
                      choose(x.id);
                      setPicker(false);
                      close();
                    }}
                  >
                    {x.name}
                    {x.id === salon && <Check size={16} />}
                  </button>
                ))}
            </div>
          </>
        )}
        <nav className="sidenav" aria-label="Все разделы">
          <div className="primaryLinks">{links(primary)}</div>
          {links(["analytics"])}
          <hr />
          {links(["notifications", "zones", "schedule"])}

          <button onClick={() => setMore(!more)}>
            <PanelsTopLeft size={19} />
            Инструменты
            {more ? (
              <ChevronUp className="ml-auto" size={15} />
            ) : (
              <ChevronDown className="ml-auto" size={15} />
            )}
          </button>
          {more && links(["events", "persons", "heatmap"])}
          {superuser && links(["admin"])}
        </nav>
        <div className="lower">
          <button className="ask" onClick={ask}>
            <Sparkles size={18} />
            AI-ассистент
          </button>
          <InstallPrompt />
          <button
            className="profile"
            title="Выйти"
            onClick={async () => {
              if ("serviceWorker" in navigator && "PushManager" in window) {
                try {
                  const reg = await navigator.serviceWorker.getRegistration();
                  const sub = await reg?.pushManager.getSubscription();
                  await sub?.unsubscribe();
                } catch {
                  /* Logging out must work offline as well. */
                }
              }
              authApi.logout();
              location.assign("/?login");
            }}
          >
            <span className="avatar">
              {name
                .split(" ")
                .slice(0, 2)
                .map((s) => s[0])
                .join("")
                .toUpperCase()}
            </span>
            <span>
              <strong>{name}</strong>
              <small>
                {superuser
                  ? "Суперадмин"
                  : user?.role === "viewer"
                    ? "Наблюдатель"
                    : user?.telegram_role === "owner"
                      ? "Владелец"
                      : user?.telegram_role === "admin"
                        ? "Смена"
                        : "Управляющий"}
              </small>
            </span>
            <LogOut size={17} />
          </button>
        </div>
      </aside>
    </>
  );
}
