// src/routes/routers.jsx
import { lazy } from "react";
import { createBrowserRouter, Navigate } from "react-router-dom";
import AppShell from "../components/AppShell";
import Home from "../pages/Home/Home";
import Login from "../pages/Login/Login";
import SignUp from "../pages/SignUp/SignUp";
import Unauthorized from "../pages/Authentication/Unauthorized";
import NotFound from "../pages/Authentication/NotFound";
import LandingPage from "../pages/LandingPage/LandingPage";
import { AdminOnlyRoute, AuthLayout, ProtectedRoute } from "./RouteGuards";

const About = lazy(() => import("../pages/FAQ/About"));
const Reports = lazy(() => import("../pages/Reports/Reports"));
const Schedule = lazy(() => import("../pages/Schedule/Schedule"));
const User = lazy(() => import("../pages/Authentication/User"));
const Admin = lazy(() => import("../pages/Authentication/Admin"));
const ConfigDevice = lazy(() => import("../pages/Configdevice/ConfigDevice"));
const AIRecommendations = lazy(() => import("../pages/AI/AIRecommendations"));
const AIChat = lazy(() => import("../pages/AI/AIChat"));
const AdvancedAnalytics = lazy(() => import("../pages/AI/AdvancedAnalytics"));
const ZonesDashboard = lazy(() => import("../pages/Zones/ZonesDashboard"));
const ZoneDetail = lazy(() => import("../pages/Zones/ZoneDetail"));
const AlertsPage = lazy(() => import("../pages/Zones/AlertsPage"));
const Styleguide = import.meta.env.DEV ? lazy(() => import("../pages/Styleguide/Styleguide")) : null;

export const router = createBrowserRouter([
  {
    element: <AuthLayout />,
    children: [
      // Public routes
      {
        path: "/login-as",
        element: <LandingPage />,
      },
      {
        path: "/login/:userType",
        element: <Login />,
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
                path: "/ai-recommendations",
                element: <AIRecommendations />,
              },
              {
                path: "/ai-chat",
                element: <AIChat />,
              },
              {
                path: "/advanced-analytics",
                element: <AdvancedAnalytics />,
              },
              {
                element: <AdminOnlyRoute />,
                children: [
                  {
                    path: "/admin",
                    element: <Admin />,
                  },
                ],
              },
            ],
          },
        ],
      },

      // Fallback for /login to redirect to /login-as (unified to /login in Stage 3)
      {
        path: "/login",
        element: <Navigate to="/login-as" replace />,
      },

      // Not Found Route - must be last
      {
        path: "*",
        element: <NotFound />,
      },
    ],
  },
]);
