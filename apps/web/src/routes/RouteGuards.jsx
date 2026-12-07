import React, { Suspense } from "react";
import { Navigate, Outlet } from "react-router-dom";
import { AuthProvider } from "../contexts/AuthContext";
import { useAuth } from "../contexts/authContextStore";

export const RouteFallback = () => (
  <div className="flex min-h-screen items-center justify-center bg-canvas text-ink-muted" role="status" aria-live="polite">
    <div className="h-9 w-9 animate-spin rounded-full border-2 border-border border-t-brand-700" aria-hidden="true" />
    <span className="ml-3 text-sm font-semibold">Đang tải...</span>
  </div>
);

export const ProtectedRoute = () => {
  const { currentUser, loading } = useAuth();

  if (loading) {
    return <RouteFallback />;
  }

  if (!currentUser) {
    return <Navigate to="/login-as" replace />;
  }

  return <Outlet />;
};

export const AuthLayout = () => (
  <AuthProvider>
    <Suspense fallback={<RouteFallback />}>
      <Outlet />
    </Suspense>
  </AuthProvider>
);

export const AdminOnlyRoute = () => {
  const { currentUser, isAdmin, loading } = useAuth();

  if (loading) {
    return <RouteFallback />;
  }

  if (!currentUser) {
    return <Navigate to="/login-as" replace />;
  }

  if (!isAdmin()) {
    return <Navigate to="/unauthorized" replace />;
  }

  return <Outlet />;
};
