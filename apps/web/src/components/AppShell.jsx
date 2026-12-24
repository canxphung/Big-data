import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  BellRing,
  Bot,
  CalendarClock,
  ChevronDown,
  FileText,
  History,
  Info,
  LayoutDashboard,
  LayoutGrid,
  Lightbulb,
  LogOut,
  Menu as MenuIcon,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  TrendingUp,
  User,
  Users,
  Warehouse,
  Waves,
  X,
} from "lucide-react";
import { AdminGate, PermissionGate } from "../contexts/AuthContext";
import { useAuth } from "../contexts/authContextStore";
import { usePolling } from "../hooks/usePolling";
import { getActiveAlerts, getCatalog, getZones } from "../utils/bigdataService";
import { AI_ENABLED, PERMISSIONS } from "../utils/constants";
import { formatAlertMessage, formatRuleLabel } from "../pages/Zones/zoneFormat";
import NotificationButton from "./NotificationButton";
import BrandLogo from "./ui/BrandLogo";
import IconButton from "./ui/IconButton";
import DropdownMenu from "./ui/Menu";

const SIDEBAR_STORAGE_KEY = "smartwater_sidebar_collapsed";
const ALERTS_POLL_MS = 15000;

const NAV_GROUPS = [
  {
    label: "Giám sát",
    items: [
      { name: "Tổng quan", path: "/", icon: LayoutDashboard, permission: PERMISSIONS.VIEW_DASHBOARD },
      { name: "Khu vực", path: "/bigdata", icon: LayoutGrid, permission: PERMISSIONS.VIEW_DASHBOARD },
      { name: "Cảnh báo", path: "/alerts", icon: BellRing, permission: PERMISSIONS.VIEW_DASHBOARD },
    ],
  },
  {
    label: "Vận hành",
    items: [
      { name: "Lịch tưới", path: "/schedule", icon: CalendarClock, permission: PERMISSIONS.MANAGE_SCHEDULES },
      { name: "Nhật ký điều khiển", path: "/audit-log", icon: History, roles: ["admin", "manager"] },
      { name: "Cấu hình", path: "/config-device", icon: Settings, permission: PERMISSIONS.VIEW_SETTINGS },
    ],
  },
  {
    label: "Phân tích",
    items: [
      { name: "Hiệu quả tưới", path: "/irrigation-analytics", icon: Waves, roles: ["admin", "manager"] },
      { name: "Báo cáo", path: "/reports", icon: FileText, permission: PERMISSIONS.VIEW_REPORTS },
      ...(AI_ENABLED
        ? [
            { name: "Trợ lý AI", path: "/ai-chat", icon: Bot, permission: PERMISSIONS.VIEW_DASHBOARD },
            { name: "Khuyến nghị AI", path: "/ai-recommendations", icon: Lightbulb, permission: PERMISSIONS.VIEW_REPORTS },
            { name: "Phân tích AI", path: "/advanced-analytics", icon: TrendingUp, permission: PERMISSIONS.VIEW_REPORTS },
          ]
        : []),
    ],
  },
  {
    label: "Hệ thống",
    items: [
      { name: "Nhà kính", path: "/greenhouses", icon: Warehouse, adminOnly: true },
      { name: "Người dùng", path: "/admin", icon: Users, adminOnly: true },
      { name: "Hồ sơ", path: "/profile", icon: User, permission: PERMISSIONS.EDIT_PROFILE },
    ],
  },
];

const ROUTE_TITLES = {
  "/": "Tổng quan hệ thống",
  "/bigdata": "Giám sát khu vực",
  "/alerts": "Cảnh báo hệ thống",
  "/schedule": "Lịch tưới tự động",
  "/audit-log": "Nhật ký điều khiển",
  "/config-device": "Cấu hình thiết bị",
  "/reports": "Báo cáo dữ liệu",
  "/irrigation-analytics": "Hiệu quả tưới",
  "/ai-chat": "Trợ lý AI nhà kính",
  "/ai-recommendations": "Khuyến nghị tưới AI",
  "/advanced-analytics": "Phân tích nâng cao",
  "/admin": "Quản lý người dùng",
  "/greenhouses": "Quản lý nhà kính",
  "/profile": "Hồ sơ cá nhân",
  "/about": "Giới thiệu hệ thống",
};

function resolvePageTitle(pathname) {
  if (pathname.startsWith("/zones/")) {
    const [, , gh, zone] = pathname.split("/");
    return gh && zone ? `Chi tiết zone ${gh} / ${zone}` : "Chi tiết zone";
  }
  return ROUTE_TITLES[pathname] || "SmartWater";
}

function roleDisplay(role) {
  if (role === "admin") return "Quản trị viên";
  if (role === "manager") return "Quản lý";
  return "Người dùng";
}

async function fetchShellAlerts(signal) {
  const [catalog, zones] = await Promise.all([getCatalog(signal), getZones(signal)]);
  const greenhouses = zones?.greenhouses || [];
  if (!greenhouses.length) return { catalog, zones, alerts: [] };
  const pages = await Promise.allSettled(
    greenhouses.map((g) =>
      getActiveAlerts(g.greenhouse_id, signal).then((page) => ({
        gh: g.greenhouse_id,
        alerts: page.alerts || [],
      }))
    )
  );
  const alerts = pages
    .filter((r) => r.status === "fulfilled")
    .flatMap((r) => r.value.alerts.map((a) => ({ ...a, greenhouse_id: a.greenhouse_id || r.value.gh })))
    .sort((a, b) => (a.started_at < b.started_at ? 1 : -1));
  return { catalog, zones, alerts, partial: pages.some(p => p.status === "rejected") };
}

const AppShell = () => {
  const { currentUser, logout, loading: authLoading, hasRole } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();

  const [mobileOpen, setMobileOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(SIDEBAR_STORAGE_KEY) === "1";
    } catch {
      return false;
    }
  });

  const openBtnRef = useRef(null);
  const closeBtnRef = useRef(null);
  const drawerRef = useRef(null);

  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? "1" : "0");
      } catch {
        // Bỏ qua nếu trình duyệt chặn storage
      }
      return next;
    });
  };

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!mobileOpen) return undefined;
    const focusTimer = setTimeout(() => {
      closeBtnRef.current?.focus();
    }, 0);

    const handleKeyDown = (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setMobileOpen(false);
        openBtnRef.current?.focus();
        return;
      }
      if (event.key !== "Tab" || !drawerRef.current) return;
      const focusables = Array.from(drawerRef.current.querySelectorAll("a[href], button:not([disabled])"));
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      clearTimeout(focusTimer);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [mobileOpen]);

  const pollAlerts = useCallback((signal) => fetchShellAlerts(signal), []);
  const shellData = usePolling(pollAlerts, ALERTS_POLL_MS, []);
  const catalogSensors = useMemo(
    () => Object.fromEntries((shellData.data?.catalog?.sensors || []).map((s) => [s.sensor_type, s])),
    [shellData.data?.catalog]
  );

  const alertNotifications = useMemo(
    () =>
      (shellData.data?.alerts || []).map((alert) => ({
        id: alert.alert_id,
        severity: alert.severity,
        to: alert.zone_id ? `/zones/${alert.greenhouse_id}/${alert.zone_id}` : "/alerts",
        title: `${formatRuleLabel(alert.rule || alert.alert_type)} · ${alert.greenhouse_id || ""}${alert.zone_id ? ` / ${alert.zone_id}` : ""}`,
        message: formatAlertMessage(alert, catalogSensors),
        time: alert.started_at ? new Date(alert.started_at).toLocaleString("vi-VN") : "",
      })),
    [shellData.data?.alerts, catalogSensors]
  );

  const displayName = currentUser
    ? [currentUser.firstName, currentUser.lastName].filter(Boolean).join(" ").trim() || currentUser.username || currentUser.email
    : "Tài khoản";
  const roleText = roleDisplay(currentUser?.role);
  const pageTitle = resolvePageTitle(location.pathname);

  const renderNavLink = (item, onItemClick) => {
    const IconComponent = item.icon;
    const isZoneMatch = item.path === "/bigdata" && location.pathname.startsWith("/zones/");
    return (
      <li key={item.path}>
        <NavLink
          to={item.path}
          end={item.path === "/"}
          onClick={onItemClick}
          title={collapsed ? item.name : undefined}
          className={({ isActive }) => {
            const active = isActive || isZoneMatch;
            return `flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-semibold transition-colors ${
              active
                ? "bg-brand-700 text-white"
                : "text-ink-muted hover:bg-surface-muted hover:text-ink"
            } ${collapsed ? "md:justify-center md:px-2" : ""}`;
          }}
        >
          <IconComponent size={18} className="shrink-0" aria-hidden="true" />
          <span className={collapsed ? "md:hidden" : "truncate"}>{item.name}</span>
        </NavLink>
      </li>
    );
  };

  const navContent = (onItemClick) => (
    <nav aria-label="Điều hướng chính" className="flex-1 space-y-5 overflow-y-auto px-3 py-4">
      {NAV_GROUPS.map((group) => (
        <div key={group.label}>
          {!collapsed && (
            <p className="mb-1.5 px-3 text-xs font-semibold text-ink-subtle">{group.label}</p>
          )}
          <ul className="space-y-1">
            {group.items.map((item) => {
              if (item.adminOnly) {
                return (
                  <AdminGate key={item.path}>
                    {renderNavLink(item, onItemClick)}
                  </AdminGate>
                );
              }
              if (Array.isArray(item.roles)) {
                return item.roles.some((r) => hasRole(r)) ? renderNavLink(item, onItemClick) : null;
              }
              if (item.permission) {
                return (
                  <PermissionGate key={item.path} permission={item.permission}>
                    {renderNavLink(item, onItemClick)}
                  </PermissionGate>
                );
              }
              return renderNavLink(item, onItemClick);
            })}
          </ul>
        </div>
      ))}
    </nav>
  );

  return (
    <div className="flex min-h-screen bg-canvas text-ink">
      {/* Desktop sidebar */}
      <aside
        className={`hidden md:flex md:flex-col md:shrink-0 border-r border-border bg-surface transition-[width] duration-200 ${
          collapsed ? "md:w-[72px]" : "md:w-60"
        }`}
      >
        <div className={`flex h-16 items-center border-b border-border px-4 ${collapsed ? "justify-center" : "justify-between"}`}>
          <Link to="/" aria-label="Trang chủ SmartWater" className="rounded focus-visible:outline-brand-700">
            <BrandLogo size={28} withWordmark={!collapsed} />
          </Link>
        </div>
        {!authLoading && navContent(undefined)}
      </aside>

      {/* Mobile drawer backdrop + sidebar */}
      {mobileOpen && (
        <button
          type="button"
          aria-label="Đóng menu điều hướng"
          onClick={() => {
            setMobileOpen(false);
            openBtnRef.current?.focus();
          }}
          className="fixed inset-0 z-40 bg-black/50 md:hidden"
        />
      )}
      <aside
        ref={drawerRef}
        id="mobile-nav-drawer"
        aria-label="Menu điều hướng di động"
        className={`fixed inset-y-0 left-0 z-50 flex w-64 flex-col border-r border-border bg-surface shadow-lg transition-transform duration-200 md:hidden ${
          mobileOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex h-16 items-center justify-between border-b border-border px-4">
          <Link to="/" onClick={() => setMobileOpen(false)} className="rounded">
            <BrandLogo size={28} withWordmark />
          </Link>
          <IconButton
            ref={closeBtnRef}
            label="Đóng menu"
            onClick={() => {
              setMobileOpen(false);
              openBtnRef.current?.focus();
            }}
          >
            <X size={18} aria-hidden="true" />
          </IconButton>
        </div>
        {!authLoading && navContent(() => setMobileOpen(false))}
      </aside>

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-16 items-center justify-between gap-3 border-b border-border bg-surface px-4 sm:px-6">
          <div className="flex min-w-0 items-center gap-2.5">
            <IconButton
              ref={openBtnRef}
              label="Mở menu điều hướng"
              variant="outline"
              className="md:hidden"
              aria-expanded={mobileOpen}
              aria-controls="mobile-nav-drawer"
              onClick={() => setMobileOpen(true)}
            >
              <MenuIcon size={18} aria-hidden="true" />
            </IconButton>

            <IconButton
              label={collapsed ? "Mở rộng thanh bên" : "Thu gọn thanh bên"}
              className="hidden md:inline-flex"
              aria-expanded={!collapsed}
              onClick={toggleCollapsed}
            >
              {collapsed ? <PanelLeftOpen size={18} aria-hidden="true" /> : <PanelLeftClose size={18} aria-hidden="true" />}
            </IconButton>

            <span className="truncate text-sm font-semibold text-ink sm:text-base">{pageTitle}</span>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <NotificationButton
              items={alertNotifications}
              key={currentUser?.id || currentUser?._id}
              userId={currentUser?.id || currentUser?._id}
              unavailable={!!shellData.error || !!shellData.data?.partial}
              loading={shellData.loading}
              refresh={shellData.refresh}
              title="Trung tâm thông báo"
              emptyText="Không có cảnh báo đang mở"
            />

            <DropdownMenu
              label="Menu tài khoản"
              widthClass="w-64"
              trigger={({ toggle, ...aria }) => (
                <button
                  type="button"
                  onClick={toggle}
                  {...aria}
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-border-control bg-surface px-2.5 text-sm font-semibold text-ink hover:bg-surface-muted"
                >
                  <span className="flex h-6 w-6 items-center justify-center rounded-full bg-brand-700 text-xs font-bold text-white">
                    {displayName.charAt(0).toUpperCase()}
                  </span>
                  <span className="hidden max-w-28 truncate sm:inline">{displayName}</span>
                  <ChevronDown size={14} className="text-ink-subtle" aria-hidden="true" />
                </button>
              )}
            >
              {({ close }) => (
                <div className="space-y-1">
                  <div className="border-b border-border px-3 py-2">
                    <p className="truncate text-sm font-semibold text-ink">{displayName}</p>
                    <p className="truncate text-xs text-ink-subtle">{currentUser?.email}</p>
                    <span className="mt-1 inline-block rounded-full bg-brand-50 px-2 py-0.5 text-[11px] font-semibold text-brand-700">
                      {roleText}
                    </span>
                  </div>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      close();
                      navigate("/profile");
                    }}
                    className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm text-ink hover:bg-surface-muted"
                  >
                    <User size={15} className="text-ink-subtle" aria-hidden="true" />
                    <span>Hồ sơ cá nhân</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      close();
                      navigate("/about");
                    }}
                    className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm text-ink hover:bg-surface-muted"
                  >
                    <Info size={15} className="text-ink-subtle" aria-hidden="true" />
                    <span>Giới thiệu hệ thống</span>
                  </button>
                  <div className="border-t border-border pt-1">
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        close();
                        logout();
                      }}
                      className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm font-semibold text-danger-700 hover:bg-danger-50"
                    >
                      <LogOut size={15} aria-hidden="true" />
                      <span>Đăng xuất</span>
                    </button>
                  </div>
                </div>
              )}
            </DropdownMenu>
          </div>
        </header>

        <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6">
          <Outlet context={{ shellData }} />
        </main>
      </div>
    </div>
  );
};

export default AppShell;
