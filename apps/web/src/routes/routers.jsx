// src/routes/routers.jsx
import { lazy } from "react";
import { createBrowserRouter, Navigate } from "react-router-dom";
import AppShell from "../components/AppShell";
import Home from "../pages/Home/Home";
import Login from "../pages/Login/Login";
import SignUp from "../pages/SignUp/SignUp";
import Unauthorized from "../pages/Authentication/Unauthorized";
import NotFound from "../pages/Authentication/NotFound";
import { AdminOnlyRoute, AuthLayout, ProtectedRoute } from "./RouteGuards";
import RouteError from "./RouteError";
import { AI_ENABLED } from "../utils/constants";

const About = lazy(() => import("../pages/FAQ/About"));
const Reports = lazy(() => import("../pages/Reports/Reports"));
const Schedule = lazy(() => import("../pages/Schedule/Schedule"));
const User = lazy(() => import("../pages/Authentication/User"));
const Admin = lazy(() => import("../pages/Authentication/Admin"));
const Greenhouses = lazy(() => import("../pages/Greenhouses/Greenhouses"));
const ConfigDevice = lazy(() => import("../pages/Configdevice/ConfigDevice"));
const AuditLog = lazy(() => import("../pages/AuditLog/AuditLog"));
const IrrigationAnalytics = lazy(() => import("../pages/IrrigationAnalytics/IrrigationAnalytics"));
// Trang AI chỉ có khi build với VITE_AI_ENABLED=true (utils/constants.js); tắt thì /ai-* rơi vào NotFound.
const AIRecommendations = AI_ENABLED ? lazy(() => import("../pages/AI/AIRecommendations")) : null;
const AIChat = AI_ENABLED ? lazy(() => import("../pages/AI/AIChat")) : null;
const AdvancedAnalytics = AI_ENABLED ? lazy(() => import("../pages/AI/AdvancedAnalytics")) : null;
const ZonesDashboard = lazy(() => import("../pages/Zones/ZonesDashboard"));
const ZoneDetail = lazy(() => import("../pages/Zones/ZoneDetail"));
const AlertsPage = lazy(() => import("../pages/Zones/AlertsPage"));
const Styleguide = import.meta.env.DEV ? lazy(() => import("../pages/Styleguide/Styleguide")) : null;

export const router = createBrowserRouter([
  {
    element: <AuthLayout />,
    errorElement: <RouteError />,
    children: [
      // Public routes
      {
        path: "/login",
        element: <Login />,
      },
      {
        path: "/login-as",
        element: <Navigate to="/login" replace />,
      },
      {
        path: "/login/:userType",
        element: <Navigate to="/login" replace />,
      },
      {
        path: "/register",
        element: <SignUp />,
      },
      {
        path: "/unauthorized",
        element: <Unauthorized />,
      },
      ...(import.meta.env.DEV && Styleguide
        ? [{ path: "/styleguide", element: <Styleguide /> }]
        : []),

      // Protected routes wrapped in unified AppShell
      {
        element: <ProtectedRoute />,
        children: [
          {
            element: <AppShell />,
            children: [
              {
                path: "/",
                element: <Home />,
              },
              {
                path: "/zones/:gh/:zone",
                element: <ZoneDetail />,
              },
              {
                path: "/bigdata",
                element: <ZonesDashboard />,
              },
              {
                path: "/alerts",
                element: <AlertsPage />,
              },
              {
                path: "/devices",
                element: <Navigate to="/bigdata" replace />,
              },
              {
                path: "/about",
                element: <About />,
              },
              {
                path: "/profile",
                element: <User />,
              },
              {
                path: "/reports",
                element: <Reports />,
              },
              {
                path: "/schedule",
                element: <Schedule />,
              },
              {
                path: "/config-device",
                element: <ConfigDevice />,
              },
              {
                path: "/irrigation-analytics",
                element: <IrrigationAnalytics />,
              },
              {
                path: "/audit-log",
                element: <AuditLog />,
              },
              ...(AI_ENABLED
                ? [
                    { path: "/ai-recommendations", element: <AIRecommendations /> },
                    { path: "/ai-chat", element: <AIChat /> },
                    { path: "/advanced-analytics", element: <AdvancedAnalytics /> },
                  ]
                : []),
              {
                element: <AdminOnlyRoute />,
                children: [
                  {
                    path: "/admin",
                    element: <Admin />,
                  },
                  {
                    path: "/greenhouses",
                    element: <Greenhouses />,
                  },
                ],
              },
            ],
          },
        ],
      },

      // Not Found Route - must be last
      {
        path: "*",
        element: <NotFound />,
      },
    ],
  },
]);
