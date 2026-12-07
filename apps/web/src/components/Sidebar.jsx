import React, { useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { AdminGate, PermissionGate } from '../contexts/AuthContext';
import { useAuth } from '../contexts/authContextStore';
import { PERMISSIONS } from '../utils/constants';
import { Home, LayoutDashboard, LayoutGrid, Settings, User, Users, Bot, Lightbulb, Activity, LogOut, FileText, Menu, X } from 'lucide-react';

const navItems = [
  { name: 'Trang chủ', icon: Home, path: '/', permission: PERMISSIONS.VIEW_DASHBOARD },
  { name: 'Giám sát 12 zone', icon: LayoutGrid, path: '/bigdata', permission: PERMISSIONS.VIEW_DASHBOARD },
  { name: 'Thiết bị', icon: LayoutDashboard, path: '/devices', permission: PERMISSIONS.VIEW_DASHBOARD },
  { name: 'Lịch tưới', icon: Activity, path: '/schedule', permission: PERMISSIONS.MANAGE_SCHEDULES },
  { name: 'Báo cáo', icon: FileText, path: '/reports', permission: PERMISSIONS.VIEW_REPORTS },
  { name: 'Cấu hình', icon: Settings, path: '/config-device', permission: PERMISSIONS.VIEW_SETTINGS },
  { name: 'Trợ lý AI', icon: Bot, path: '/ai-chat', permission: PERMISSIONS.VIEW_DASHBOARD },
  { name: 'Khuyến nghị AI', icon: Lightbulb, path: '/ai-recommendations', permission: PERMISSIONS.VIEW_REPORTS },
  { name: 'Phân tích AI', icon: Activity, path: '/advanced-analytics', permission: PERMISSIONS.VIEW_REPORTS },
  { name: 'Hồ sơ', icon: User, path: '/profile', permission: PERMISSIONS.EDIT_PROFILE },
];

const Sidebar = () => {
  const { logout, currentUser, loading } = useAuth();
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const openBtnRef = useRef(null);
  const closeBtnRef = useRef(null);
  const sidebarRef = useRef(null);

  useEffect(() => {
    setOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!open) return undefined;
    const focusTimer = setTimeout(() => {
      closeBtnRef.current?.focus();
    }, 0);

    const handleKeyDown = (event) => {
      if (event.key === 'Escape') {
        setOpen(false);
        openBtnRef.current?.focus();
        return;
      }
      if (event.key !== 'Tab' || !sidebarRef.current) return;
      const focusables = Array.from(
        sidebarRef.current.querySelectorAll('a[href], button:not([disabled])')
      );
      if (focusables.length === 0) return;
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

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      clearTimeout(focusTimer);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  const handleClose = () => {
    setOpen(false);
    openBtnRef.current?.focus();
  };

  return (
    <>
      <button
        ref={openBtnRef}
        type="button"
        onClick={() => setOpen(true)}
        aria-label="Mở menu điều hướng"
        aria-controls="main-sidebar"
        aria-expanded={open}
        className="fixed left-3 top-2.5 z-40 rounded-lg bg-gray-700/90 p-2 text-white shadow hover:bg-gray-700 focus-visible:outline-white md:hidden"
      >
        <Menu size={22} aria-hidden="true" />
      </button>
      {open && (
        <button
          type="button"
          aria-label="Đóng menu điều hướng"
          onClick={handleClose}
          className="fixed inset-0 z-40 bg-black/50 md:hidden"
        />
      )}
      <aside
        ref={sidebarRef}
        id="main-sidebar"
        aria-label="Điều hướng chính"
        className={`fixed left-0 top-0 z-50 flex h-screen w-64 flex-col overflow-y-auto bg-gray-800 p-4 text-white shadow-lg transition-transform md:translate-x-0 ${open ? 'translate-x-0' : '-translate-x-full'}`}
      >
        <div className="mb-6 flex shrink-0 items-center justify-between gap-2">
          <div className="min-w-0">
            <h2 className="text-2xl font-bold text-brand-400">SmartWater</h2>
            {currentUser && (
              <p className="mt-1 truncate text-sm text-gray-300">
                Xin chào, {currentUser.firstName || currentUser.email?.split('@')[0] || 'Người dùng'}!
              </p>
            )}
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            onClick={handleClose}
            aria-label="Đóng menu"
            className="rounded p-1 text-gray-300 hover:bg-gray-700 hover:text-white focus-visible:outline-white md:hidden"
          >
            <X size={22} aria-hidden="true" />
          </button>
        </div>

        {loading ? (
          <div className="flex flex-grow items-center justify-center" aria-label="Đang tải quyền người dùng">
            <div className="h-8 w-8 animate-spin rounded-full border-b-2 border-t-2 border-brand-400" />
          </div>
        ) : (
          <>
            <nav className="flex-grow">
              <span className="mb-2 ml-3 block text-xs font-semibold uppercase text-gray-400">Chức năng</span>
              <ul className="space-y-1.5">
                {navItems.map((item) => (
                  <li key={item.path}>
                    <Link
                      to={item.path}
                      aria-current={location.pathname === item.path ? 'page' : undefined}
                      className={`flex items-center rounded-lg px-3 py-2.5 text-sm font-medium transition-colors focus-visible:outline-white ${location.pathname === item.path ? 'bg-brand-600 text-white shadow-md' : 'text-gray-300 hover:bg-gray-700'}`}
                    >
                      <item.icon className="mr-3 h-5 w-5 shrink-0" aria-hidden="true" />
                      {item.name}
                    </Link>
                  </li>
                ))}
              </ul>
              <AdminGate>
                <span className="mb-2 ml-3 mt-6 block border-t border-gray-700 pt-4 text-xs font-semibold uppercase text-gray-400">Quản trị</span>
                <ul className="space-y-1.5">
                  <PermissionGate permission={PERMISSIONS.MANAGE_USERS}>
                    <li>
                      <Link
                        to="/admin"
                        aria-current={location.pathname === '/admin' ? 'page' : undefined}
                        className={`flex items-center rounded-lg px-3 py-2.5 text-sm font-medium focus-visible:outline-white ${location.pathname === '/admin' ? 'bg-red-600 text-white' : 'text-gray-300 hover:bg-gray-700'}`}
                      >
                        <Users className="mr-3 h-5 w-5 shrink-0" aria-hidden="true" />
                        Quản lý người dùng
                      </Link>
                    </li>
                  </PermissionGate>
                </ul>
              </AdminGate>
            </nav>
            <div className="mt-auto border-t border-gray-700 pt-4">
              <button
                type="button"
                onClick={() => logout()}
                className="flex w-full items-center rounded-lg bg-red-600 px-3 py-2.5 text-sm font-medium text-white hover:bg-red-500 focus-visible:outline-white"
              >
                <LogOut className="mr-3 h-5 w-5" aria-hidden="true" />
                Đăng xuất
              </button>
            </div>
          </>
        )}
      </aside>
    </>
  );
};

export default Sidebar;
