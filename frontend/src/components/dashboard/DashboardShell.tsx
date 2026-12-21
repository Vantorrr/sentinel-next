"use client";
import { useState, useCallback, useEffect, useMemo, useRef } from "react";
import { Bell, CalendarDays, ChevronDown, Menu, RefreshCw, Sparkles } from "lucide-react";
import toast from "react-hot-toast";
import { adminApi, authApi, camerasApi, errorMessage, req, type Camera, type TenantSummary } from "@/lib/api";
import {
  dayStart,
  dayString,
  defaultPlan,
  shift,
  type Remark,
  type Plan,
  type Salon,
  type Stats,
  type Status,
} from "@/lib/pilot";
import { useSentinelStore } from "@/lib/store";

import { MobileTabs, Sidebar, type Tab, nav } from "./Sidebar";
import { CameraGrid } from "./CameraGrid";
import { Metrics, Remarks, Review, Report } from "./OverviewPanel";
import { ScoreDetails } from "./ScoreDetails";
import { Settings } from "./Settings";
import { EventFeed } from "./EventFeed";
import { ChatDrawer } from "./ChatDrawer";
import { HeatmapView } from "./HeatmapView";
import { PersonsPanel } from "./PersonsPanel";
import { ZonesPanel } from "./ZonesPanel";
import { AdminPanel } from "../admin/AdminPanel";
import { SalonSetup } from "../admin/SalonSetup";
import { ErrorBoundary } from "../ErrorBoundary";
import { AnalyticsPanel } from "./AnalyticsPanel";
export type { Tab } from "./Sidebar";

export function DashboardShell() {
  const superuser = authApi.isSuperadmin();
  const [inviteSalon] = useState(() => {
    if (typeof window === "undefined") return "";
    const link = new URLSearchParams(location.search).get("notifications") || "";
    return /^[a-zA-Z0-9_-]{1,80}$/.test(link) ? link : "";
  });
  const [setup, setSetup] = useState(() => {
    if (!superuser || typeof window === "undefined" || inviteSalon) return "";
    const id = new URLSearchParams(location.search).get("setup") || "";
    return /^[a-zA-Z0-9_-]{1,80}$/.test(id) ? id : "";
  });
  const [initialCamera, setInitialCamera] = useState("");
  const directoryRequested =
    superuser && typeof window !== "undefined" && new URLSearchParams(location.search).has("admin");
  const [tab, setTab] = useState<Tab>(
      inviteSalon ? "notifications" : setup ? "cameras" : directoryRequested ? "admin" : "overview",
    ),
    [mobile, setMobile] = useState(false),
    [chat, setChat] = useState(false);
  const [salon, setSalon] = useState(superuser ? inviteSalon || setup : authApi.getUser()?.tenant_id || "");
  const [directory, setDirectory] = useState<TenantSummary[]>();
  const [directoryError, setDirectoryError] = useState(false);
  const salons = useMemo<Salon[]>(
    () =>
      superuser
        ? (directory || []).filter((t) => t.is_active && t.slug !== "legacy")
        : [{ id: salon, name: authApi.getUser()?.tenant_name || "Мой салон" }],
    [directory, superuser, salon],
  );
  const setupSalon = directory?.find((t) => t.id === setup && t.is_active && t.slug !== "legacy");
  const [plan, setPlan] = useState<Plan>(defaultPlan),
    [date, setDate] = useState("");
  const timezone = plan.timezone,
    today = dayString(timezone),
    day = date || today;
  const [data, setData] = useState<{
    key: string;
    rows: Remark[];
    stats: Stats;
    trend: Stats["daily"];
    cameras: Camera[];
  }>();

  const [picked, pick] = useState<Remark | null>(null),
    [error, setError] = useState(""),
    [rev, refresh] = useState(0);
  const [limit, setLimit] = useState(100),
    [filter, setFilter] = useState("");
  const auto = useRef(false),
    main = useRef<HTMLElement>(null),
    content = useRef<HTMLDivElement>(null);
  const salonName = salons.find((s) => s.id === salon)?.name || (salon ? "Салон" : "Все салоны");
  useEffect(() => {
    if (!mobile) return;
    const wide = window.matchMedia("(min-width: 1081px)");
    const reset = () => {
      if (wide.matches) setMobile(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) setMobile(false);
    };
    wide.addEventListener("change", reset);
    document.addEventListener("keydown", escape);
    return () => {
      wide.removeEventListener("change", reset);
      document.removeEventListener("keydown", escape);
    };
  }, [mobile]);
  const connected = useSentinelStore((s) => s.wsConnected);
  const lastEvent = useSentinelStore((s) => s.events.find((e) => e.payload?.incident_id)?.id);
  const scope = salon ? "tenant_id=" + encodeURIComponent(salon) : "";
  const period =
    new URLSearchParams({
      start: dayStart(day, timezone),
      end: dayStart(shift(day, 1), timezone),
    }).toString() +
    "&" +
    scope;
  const key = period + "-" + limit;
  const reload = useCallback(() => refresh((x) => x + 1), []);
  function top() {
    main.current?.scrollTo(0, 0);
    content.current?.scrollTo(0, 0);
  }
  function openChat() {
    setMobile(false);
    setChat(true);
  }
  const go = (id: Tab) => {
    if (id !== "admin" && new URLSearchParams(location.search).has("admin"))
      history.replaceState(null, "", "/");
    if (id !== "zones") setInitialCamera("");
    if (setup && !["cameras", "zones", "book", "notifications", "schedule"].includes(id)) {
      setSetup("");
      history.replaceState(null, "", "/");
    }
    setTab(id);
    setMobile(false);
    setFilter("");
    top();
  };
  function choose(id: string) {
    top();
    if (inviteSalon || setup) history.replaceState(null, "", "/");
    setSetup("");
    setInitialCamera("");
    setSalon(id);
    setDate("");
    setPlan(defaultPlan);
    pick(null);
    setLimit(100);
  }
  function startSetup(id: string) {
    choose(id);
    setSetup(id);
    history.replaceState(null, "", "/?setup=" + encodeURIComponent(id));
    go("cameras");
    reload();
  }
  const watchDirectory = !!setup || tab === "admin";
  useEffect(() => {
    if (!superuser) return;
    let active = true,
      busy = false;
    const load = async () => {
      if (busy || document.hidden) return;
      busy = true;
      try {
        const list = await adminApi.listTenants();
        if (active) {
          setDirectory(list);
          setDirectoryError(false);
        }
      } catch {
        if (active) setDirectoryError(true);
      } finally {
        busy = false;
      }
    };
    void load();
    const timer = watchDirectory ? setInterval(load, 10000) : undefined;
    document.addEventListener("visibilitychange", load);
    return () => {
      active = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", load);
    };
  }, [superuser, watchDirectory, tab, rev]);
  useEffect(() => {
    let active = true;
    if (salon)
      req<Plan>("/analytics/redbook/schedule?" + scope)
        .then((x) => {
          if (active) setPlan(x);
        })
        .catch(() => toast.error("Не удалось получить расписание"));
    return () => {
      active = false;
    };
  }, [scope, salon]);
  useEffect(() => {
    let alive = true,
      busy = false;
    const load = async () => {
      if (busy || document.hidden) return;
      busy = true;
      try {
        const [cameras, rows, stats, trend] = await Promise.all([
          camerasApi.list(),
          req<Remark[]>("/analytics/alerts?" + period + "&limit=" + limit),
          req<Stats>("/analytics/redbook/remarks?" + period),
          req<Stats>(
            "/analytics/redbook/remarks?" +
              new URLSearchParams({
                start: dayStart(shift(day, -13), timezone),
                end: dayStart(shift(day, 1), timezone),
              }) +
              "&" +
              scope,
          ),
        ]);
        if (alive) {
          setData({ key, rows, stats, trend: trend.daily, cameras });
          useSentinelStore.getState().setCameras(cameras);
          setError("");
        }
      } catch (e) {
        if (alive) setError(errorMessage(e));
      } finally {
        busy = false;
      }
    };
    void load();
    const timer = setInterval(load, tab === "cameras" || setup || picked ? 5000 : 15000);
    document.addEventListener("visibilitychange", load);
    return () => {
      alive = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", load);
    };
  }, [key, period, scope, day, timezone, limit, tab, rev, lastEvent, setup, picked]);
  useEffect(() => {
    if (!auto.current) {
      auto.current = true;
      const id = new URLSearchParams(location.search).get("incident");
      if (id && /^\d+$/.test(id))
        req<Remark>("/analytics/alerts/" + id)
          .then(pick)
          .catch(() => toast.error("Замечание недоступно"));
    }
  }, []);
  const loaded = data?.key === key ? data : null;
  const rows = loaded?.rows || [];
  const all = loaded?.cameras || [],
    cams = all.filter((c) => !salon || c.tenant_id === salon);
  const stats = loaded?.stats;
  const trend = loaded?.trend;
  const unread = rows.filter((x) => x.status === "new").length;
  const canEdit = authApi.getUser()?.role !== "viewer";

  async function review(status: Status, note: string) {
    if (!picked) return;
    await req("/analytics/alerts/" + picked.id, {
      method: "PATCH",
      body: JSON.stringify({ status, resolution_note: note || undefined }),
    });
    reload();
    pick(null);
    toast.success("Статус обновлён");
  }
  const openNew = () => {
    go("alerts");
    setFilter("new");
  };
  const showDate = ["overview", "alerts", "analytics"].includes(tab);
  return (
    <div className="desk">
      <Sidebar
        active={tab}
        go={go}
        choose={choose}
        salon={salon}
        salons={salons}
        unread={unread}
        open={mobile}
        close={() => setMobile(false)}
        ask={openChat}
      />
      <main className="workspace" ref={main} inert={mobile}>
        <div className="page">
          <header className="head">
            <button aria-label="Меню" className="hamb" onClick={() => setMobile(true)}>
              <Menu />
            </button>
            <div className="screenTitle">
              <h1>{nav[tab][0]}</h1>
              <small>{salonName}</small>
            </div>
            <span className="connection">
              <i className={connected ? "ok" : "off"} />
              {connected ? "Лента в сети" : "Подключаем ленту"}
            </span>
            <div className="headActions">
              {showDate && (
                <label className="datepick">
                  <CalendarDays size={17} />
                  <b className="mobileDate">
                    {today === day
                      ? "Сегодня"
                      : new Date(day + "T12:00").toLocaleDateString("ru", {
                          day: "numeric",
                          month: "short",
                        })}
                  </b>
                  <span>
                    {today === day && <em>Сегодня, </em>}
                    {new Date(day + "T12:00").toLocaleDateString("ru", { day: "numeric", month: "long" })}
                  </span>
                  <ChevronDown size={15} />
                  <input
                    type="date"
                    aria-label="Выбрать дату"
                    value={day}
                    max={today}
                    onClick={(e) => {
                      try {
                        e.currentTarget.showPicker?.();
                      } catch {
                        /* Use the native date control. */
                      }
                    }}
                    onChange={(e) => {
                      top();
                      setDate(e.target.value === today ? "" : e.target.value);
                    }}
                  />
                </label>
              )}
              <button className="notify" aria-label="Новые замечания" onClick={openNew}>
                <Bell size={20} />
                {unread > 0 && <i />}
              </button>
              <button className="mobileAsk" aria-label="AI-ассистент" onClick={openChat}>
                <Sparkles size={21} />
              </button>
            </div>
          </header>
          <div className="pageScroll" ref={content}>
            {directoryError && (
              <div className="notice err" role="alert">
                Не удалось обновить список салонов. <button onClick={reload}>Повторить</button>
              </div>
            )}
            {error && (
              <div role="alert" className="notice err">
                Не удалось обновить данные. {error.slice(0, 120)}
                <button onClick={reload}>
                  <RefreshCw size={17} />
                  Повторить
                </button>
              </div>
            )}
            <ErrorBoundary>
              {superuser && setupSalon && setup === salon && (
                <SalonSetup
                  key={setup}
                  tenant={setupSalon}
                  cameras={cams}
                  go={go}
                  leave={() => {
                    choose("");
                    go("admin");
                  }}
                  tab={tab}
                  reload={reload}
                />
              )}
              <div className="bodyStack" key={tab + salon}>
                {tab === "overview" && (
                  <Metrics
                    stats={stats}
                    trend={trend || []}
                    rows={rows}
                    cams={cams}
                    go={go}
                    historical={day !== today}
                  />
                )}
                {["overview", "cameras"].includes(tab) && (
                  <CameraGrid
                    cameras={cams}
                    compact={tab === "overview"}
                    full={() => go("cameras")}
                    salons={salons}
                    salon={salon}
                    reload={reload}
                    timezone={timezone}
                    admin={superuser}
                    ready={!!stats}
                    onZones={(id) => {
                      setInitialCamera(id);
                      go("zones");
                      reload();
                    }}
                  />
                )}
                {(tab === "overview" || tab === "alerts") && (
                  <>
                    <Remarks
                      compact={tab === "overview"}
                      rows={rows}
                      cams={cams}
                      salons={salons}
                      timezone={timezone}
                      select={pick}
                      full={() => go("alerts")}
                      filter={filter}
                      setFilter={setFilter}
                      ready={!!stats}
                    />
                    {tab === "alerts" && rows.length === limit && limit < 500 && (
                      <button className="outlineBtn" onClick={() => setLimit(limit + 100)}>
                        Показать ещё
                      </button>
                    )}
                  </>
                )}
                {tab === "analytics" && (
                  <>
                    <Report
                      stats={stats}
                      trend={trend || []}
                      period={period}
                      all={all}
                      superuser={superuser}
                    />
                    {!superuser && (
                      <details className="sheet">
                        <summary>Посещения и сводки</summary>
                        <AnalyticsPanel />
                      </details>
                    )}
                  </>
                )}
                {tab === "book" && salon && stats &&
                  (stats.total > 0 || (day === today && cams.some((cam) => cam.rules_active))) && (
                    <ScoreDetails stats={stats} day={day} onReview={() => go("alerts")} />
                  )}
                {(tab === "book" || tab === "schedule" || tab === "notifications") && (
                  <Settings
                    tab={tab}
                    scope={scope}
                    setPlan={(p) => {
                      setPlan(p);
                      reload();
                    }}
                    canEdit={canEdit}
                    cameras={cams}
                    salons={salons}
                    choose={choose}
                    superuser={superuser}
                  />
                )}
                {tab === "zones" && (
                  <ZonesPanel
                    salon={salon}
                    cameras={cams}
                    canEdit={canEdit}
                    initialCamera={initialCamera}
                    onSaved={reload}
                  />
                )}
                {tab === "events" && (
                  <div className="h-[75vh]">
                    <EventFeed />
                  </div>
                )}
                {tab === "persons" && <PersonsPanel />}
                {tab === "heatmap" && <HeatmapView />}
                {tab === "admin" && superuser && (
                  <AdminPanel
                    tenants={directory || []}
                    cameras={all}
                    ready={!!directory && !!loaded}
                    start={startSetup}
                    refresh={reload}
                    openSalon={(id, tab) => {
                      choose(id);
                      go(tab);
                    }}
                  />
                )}
              </div>
            </ErrorBoundary>
          </div>
        </div>
      </main>
      <MobileTabs active={tab} go={go} unread={unread} open={mobile} menu={() => setMobile(true)} />
      {picked && (
        <Review
          item={rows.find((x) => x.id === picked.id) ?? picked}
          cams={all}
          salons={salons}
          close={() => {
            pick(null);
            if (location.search.includes("incident=")) history.replaceState(null, "", "/");
          }}
          timezone={timezone}
          save={review}
          canEdit={canEdit}
        />
      )}
      {chat && <ChatDrawer tenantId={salon || undefined} onClose={() => setChat(false)} />}
    </div>
  );
}
