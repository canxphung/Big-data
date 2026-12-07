import { createContext, useContext } from "react";
import { PERMISSIONS as APP_PERMISSIONS } from "../utils/constants";

export const AuthContext = createContext();

export const PERMISSIONS = APP_PERMISSIONS;

export const DEFAULT_ROLES = {
  ADMIN: "admin",
  CUSTOMER: "customer",
  USER: "user",
  MANAGER: "manager",
  OPERATOR: "operator",
};

export const DEFAULT_ROLE_PERMISSIONS = {
  admin: [
    PERMISSIONS.ADMIN_ACCESS,
    PERMISSIONS.MANAGE_USERS,
    PERMISSIONS.MANAGE_DEVICES,
    PERMISSIONS.VIEW_DASHBOARD,
    PERMISSIONS.VIEW_REPORTS,
    PERMISSIONS.MANAGE_SCHEDULES,
    PERMISSIONS.VIEW_SETTINGS,
    PERMISSIONS.EDIT_PROFILE,
    PERMISSIONS.MANAGE_ROLES,
    PERMISSIONS.MANAGE_PERMISSIONS,
  ],
  user: [
    PERMISSIONS.VIEW_DASHBOARD,
    PERMISSIONS.VIEW_REPORTS,
    PERMISSIONS.MANAGE_SCHEDULES,
    PERMISSIONS.VIEW_SETTINGS,
    PERMISSIONS.EDIT_PROFILE,
  ],
  customer: [
    PERMISSIONS.VIEW_DASHBOARD,
    PERMISSIONS.VIEW_REPORTS,
    PERMISSIONS.EDIT_PROFILE,
  ],
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
};
