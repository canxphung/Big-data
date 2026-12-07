import React, { useEffect, useState } from 'react';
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
  { name: 'AI Chatbot', icon: Bot, path: '/ai-chat', permission: PERMISSIONS.VIEW_DASHBOARD },
  { name: 'Khuyến nghị AI', icon: Lightbulb, path: '/ai-recommendations', permission: PERMISSIONS.VIEW_REPORTS },
  { name: 'Phân tích', icon: Activity, path: '/advanced-analytics', permission: PERMISSIONS.VIEW_REPORTS },
  { name: 'Hồ sơ', icon: User, path: '/profile', permission: PERMISSIONS.EDIT_PROFILE },
];

const Sidebar = () => {
  const { logout, currentUser, loading } = useAuth();
  const location = useLocation();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    setOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!open) return undefined;
    const closeOnEscape = (event) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [open]);

  return (
    <>
      <button type="button" onClick={() => setOpen(true)} aria-label="Mở menu điều hướng" aria-controls="main-sidebar" aria-expanded={open}
        className="fixed left-3 top-3 z-50 rounded-lg bg-gray-800 p-2 text-white shadow-lg md:hidden">
        <Menu size={22} />
      </button>
      {open && (
        <button type="button" aria-label="Đóng menu điều hướng" onClick={() => setOpen(false)}
          className="fixed inset-0 z-40 bg-black/50 md:hidden" />
      )}
      <aside id="main-sidebar" aria-label="Điều hướng chính"
        className={`fixed left-0 top-0 z-50 flex h-screen w-64 flex-col overflow-y-auto bg-gray-800 p-4 text-white shadow-lg transition-transform md:translate-x-0 ${open ? 'translate-x-0' : '-translate-x-full'}`}>
        <div className="mb-6 flex shrink-0 items-center justify-between gap-2">
          <div className="min-w-0">
            <h1 className="text-3xl font-bold text-green-400">SmartWater</h1>
            {currentUser && <p className="truncate text-sm text-gray-400 mt-1">Chào, {currentUser.firstName || currentUser.email?.split('@')[0] || 'User'}!</p>}
          </div>
          <button type="button" onClick={() => setOpen(false)} aria-label="Đóng menu" className="rounded p-1 hover:bg-gray-700 md:hidden"><X size={22} /></button>
        </div>

        {loading ? (
          <div className="flex flex-grow items-center justify-center" aria-label="Đang tải quyền người dùng">
            <div className="h-8 w-8 animate-spin rounded-full border-b-2 border-t-2 border-green-400" />
          </div>
        ) : (
          <>
            <nav className="flex-grow">
              <span className="ml-3 mb-2 block text-xs font-semibold uppercase text-gray-500">Chức năng</span>
              <ul className="space-y-2">
                {navItems.map((item) => (
                  <li key={item.path}>
                    <Link to={item.path} aria-current={location.pathname === item.path ? 'page' : undefined}
                      className={`flex items-center rounded-lg px-3 py-2.5 text-sm font-medium transition-colors ${location.pathname === item.path ? 'bg-blue-600 text-white shadow-md' : 'text-gray-300 hover:bg-gray-700'}`}>
                      <item.icon className="mr-3 h-5 w-5 shrink-0" />{item.name}
                    </Link>
                  </li>
                ))}
              </ul>
              <AdminGate>
                <span className="ml-3 mb-2 mt-6 block border-t border-gray-700 pt-4 text-xs font-semibold uppercase text-gray-500">Quản trị</span>
                <ul className="space-y-2">
                  <PermissionGate permission={PERMISSIONS.MANAGE_USERS}>
                    <li>
                      <Link to="/admin" aria-current={location.pathname === '/admin' ? 'page' : undefined}
                        className={`flex items-center rounded-lg px-3 py-2.5 text-sm font-medium ${location.pathname === '/admin' ? 'bg-red-600 text-white' : 'text-gray-300 hover:bg-gray-700'}`}>
                        <Users className="mr-3 h-5 w-5 shrink-0" />Quản lý người dùng
                      </Link>
                    </li>
                  </PermissionGate>
                </ul>
              </AdminGate>
            </nav>
            <div className="mt-auto border-t border-gray-700 pt-4">
              <button type="button" onClick={() => logout()} className="flex w-full items-center rounded-lg bg-red-500 px-3 py-2.5 text-sm font-medium text-white hover:bg-red-600">
                <LogOut className="mr-3 h-5 w-5" />Đăng xuất
              </button>
            </div>
          </>
        )}
      </aside>
    </>
  );
};

export default Sidebar;
