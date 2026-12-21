"use client";
import { useState, useCallback, useContext, useEffect, useRef } from "react";
import { Bell, CalendarDays, ChevronDown, Menu, RefreshCw } from "lucide-react";
import toast from "react-hot-toast";
import { adminApi, authApi, camerasApi, errorMessage, req, type Camera } from "@/lib/api";
import {
  dayStart,
  dayString,
  defaultPlan,
  demoCameras,
  demoSalons,
  sampleStats,
  samples,
  shift,
  type Remark,
  type Plan,
  type Salon,
  type Stats,
  type Status,
} from "@/lib/pilot";
import { useSentinelStore } from "@/lib/store";
import { Preview } from "../LoginGate";
import { Sidebar, type Tab, nav } from "./Sidebar";
import { CameraGrid } from "./CameraGrid";
import { Metrics, Remarks, Review, Report, Modal } from "./OverviewPanel";
import { Settings } from "./Settings";
import { EventFeed } from "./EventFeed";
import { ChatDrawer } from "./ChatDrawer";
import { HeatmapView } from "./HeatmapView";
import { PersonsPanel } from "./PersonsPanel";
import { ZonesPanel } from "./ZonesPanel";
import { AdminPanel } from "../admin/AdminPanel";
import { ErrorBoundary } from "../ErrorBoundary";
import { AnalyticsPanel } from "./AnalyticsPanel";
export type { Tab } from "./Sidebar";

export function DashboardShell() {
  const demo = useContext(Preview),
    superuser = demo || authApi.isSuperadmin();
  const [inviteSalon] = useState(() => {
    if (demo || typeof window === "undefined") return "";
    const link = new URLSearchParams(location.search).get("notifications") || "";
    return /^[a-zA-Z0-9_-]{1,80}$/.test(link) ? link : "";
  });
  const [tab, setTab] = useState<Tab>(inviteSalon ? "notifications" : "overview"),
    [mobile, setMobile] = useState(false),
    [chat, setChat] = useState(false);
  const [salon, setSalon] = useState(superuser ? inviteSalon : authApi.getUser()?.tenant_id || "");
  const [salons, setSalons] = useState<Salon[]>(
    demo ? demoSalons : superuser ? [] : [{ id: salon, name: authApi.getUser()?.tenant_name || "Мой салон" }],
  );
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
  const [demoRows, setDemoRows] = useState<Record<string, Remark[]>>({});
  const [picked, pick] = useState<Remark | null>(null),
    [error, setError] = useState(""),
    [rev, refresh] = useState(0);
  const [limit, setLimit] = useState(100),
    [filter, setFilter] = useState("");
  const auto = useRef(false),
    main = useRef<HTMLElement>(null);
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
  const go = (id: Tab) => {
    setTab(id);
    setMobile(false);
    setFilter("");
    main.current?.scrollTo(0, 0);
  };
  function choose(id: string) {
    if (inviteSalon) history.replaceState(null, "", "/");
    setSalon(id);
    setDate("");
    setPlan(defaultPlan);
    pick(null);
    setLimit(100);
  }
  useEffect(() => {
    if (!demo && superuser)
      adminApi
        .listTenants()
        .then((x) => setSalons(x.filter((t) => t.is_active && t.slug !== "legacy")))
        .catch(() => toast.error("Не удалось получить список салонов"));
  }, [demo, superuser, tab, rev]);
  useEffect(() => {
    let active = true;
    if (!demo && salon)
      req<Plan>("/analytics/redbook/schedule?" + scope)
        .then((x) => {
          if (active) setPlan(x);
        })
        .catch(() => toast.error("Не удалось получить расписание"));
    return () => {
      active = false;
    };
  }, [scope, demo, salon]);
  useEffect(() => {
    if (demo) return;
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
    const timer = setInterval(load, tab === "cameras" ? 5000 : 15000);
    document.addEventListener("visibilitychange", load);
    return () => {
      alive = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", load);
    };
  }, [demo, key, period, scope, day, timezone, limit, tab, rev, lastEvent]);
  useEffect(() => {
    if (!demo && !auto.current) {
      auto.current = true;
      const id = new URLSearchParams(location.search).get("incident");
      if (id && /^\d+$/.test(id))
        req<Remark>("/analytics/alerts/" + id)
          .then(pick)
          .catch(() => toast.error("Замечание недоступно"));
    }
  }, [demo]);
  const loaded = data?.key === key ? data : null;
  const rows = demo
    ? (demoRows[day] || samples(day)).filter((x) => !salon || x.tenant_id === salon)
    : loaded?.rows || [];
  const all = demo ? demoCameras(today) : loaded?.cameras || [],
    cams = all.filter((c) => !salon || c.tenant_id === salon);
  const stats = demo ? sampleStats(rows, day) : loaded?.stats;
  const trend = demo ? stats?.daily : loaded?.trend;
  const unread = rows.filter((x) => x.status === "new").length;
  const canEdit = demo || authApi.getUser()?.role !== "viewer";
  const real = !demo && superuser;
  async function review(status: Status, note: string) {
    if (!picked) return;
    if (demo) {
      const updated = {
        ...picked,
        status,
        resolution_note: note,
        acknowledged_at:
          picked.acknowledged_at || new Date(Date.parse(picked.created_at) + 120000).toISOString(),
      };
      setDemoRows({
        ...demoRows,
        [day]: (demoRows[day] || samples(day)).map((x) => (x.id === updated.id ? updated : x)),
      });
    } else {
      await req("/analytics/alerts/" + picked.id, {
        method: "PATCH",
        body: JSON.stringify({ status, resolution_note: note || undefined }),
      });
      reload();
    }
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
        demo={demo}
        open={mobile}
        close={() => setMobile(false)}
        ask={() => setChat(true)}
      />
      <main className="workspace" ref={main}>
        <div className="page">
          <header className="head">
            <button aria-label="Меню" className="hamb" onClick={() => setMobile(true)}>
              <Menu />
            </button>
            <h1>{nav[tab][0]}</h1>
            {demo ? (
              <span className="preview">Демо</span>
            ) : (
              <span className="connection">
                <i className={connected ? "ok" : "off"} />
                {connected ? "В сети" : "Переподключение"}
              </span>
            )}
            <div className="headActions">
              {showDate && (
                <label className="datepick">
                  <CalendarDays size={17} />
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
                    onClick={(e) => e.currentTarget.showPicker?.()}
                    onChange={(e) => setDate(e.target.value === today ? "" : e.target.value)}
                  />
                </label>
              )}
              <button className="notify" aria-label="Новые замечания" onClick={openNew}>
                <Bell size={20} />
                {unread > 0 && <i />}
              </button>
            </div>
          </header>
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
                  admin={real}
                  ready={!!stats}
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
                    salons={salons}
                    all={all}
                    demo={demo}
                    superuser={superuser}
                  />
                  {!demo && !superuser && (
                    <details className="sheet">
                      <summary>Посещения и сводки</summary>
                      <AnalyticsPanel />
                    </details>
                  )}
                </>
              )}
              {(tab === "book" || tab === "schedule" || tab === "notifications") && (
                <Settings
                  tab={tab}
                  demo={demo}
                  scope={scope}
                  plan={plan}
                  setPlan={setPlan}
                  canEdit={canEdit}
                  cameras={cams}
                  salons={salons}
                  choose={choose}
                  superuser={superuser}
                />
              )}
              {tab === "zones" && <ZonesPanel salon={salon} demo={demo} cameras={cams} canEdit={canEdit} />}
              {tab === "events" && (
                <div className="h-[75vh]">
                  <EventFeed />
                </div>
              )}
              {tab === "persons" && <PersonsPanel />}
              {tab === "heatmap" && <HeatmapView />}
              {tab === "admin" && real && (
                <AdminPanel
                  openSalon={(id, tab) => {
                    choose(id);
                    go(tab);
                  }}
                />
              )}
            </div>
          </ErrorBoundary>
        </div>
      </main>
      {picked && (
        <Review
          item={picked}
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
      {chat &&
        (demo ? (
          <Modal title="Сводка смены" close={() => setChat(false)}>
            <p>
              За день зафиксировано замечаний — {stats?.total}. Критичных — {stats?.critical}. Новых на разбор
              — {unread}.
            </p>
            <button
              className="cta"
              onClick={() => {
                openNew();
                setChat(false);
              }}
            >
              Разобрать новые
            </button>
          </Modal>
        ) : (
          <ChatDrawer onClose={() => setChat(false)} />
        ))}
    </div>
  );
}
