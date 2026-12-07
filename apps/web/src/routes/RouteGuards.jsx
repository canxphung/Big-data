import React, { Suspense } from "react";
import { Navigate, Outlet } from "react-router-dom";
import { AuthProvider } from "../contexts/AuthContext";
import { useAuth } from "../contexts/authContextStore";

export const RouteFallback = () => (
  <div className="flex justify-center items-center min-h-screen" role="status" aria-live="polite">
    <div className="animate-spin rounded-full h-12 w-12 border-t-2 border-b-2 border-blue-500"></div>
    <span className="ml-3 text-lg">Đang tải...</span>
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
