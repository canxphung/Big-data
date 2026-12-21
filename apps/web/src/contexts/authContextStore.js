import { createContext, useContext } from "react";
import { PERMISSIONS as APP_PERMISSIONS } from "../utils/constants";
import { ROLE_PERMISSION_KEYS } from "../utils/roles";

export const AuthContext = createContext();

export const PERMISSIONS = APP_PERMISSIONS;

export const DEFAULT_ROLES = {
  ADMIN: "admin",
  CUSTOMER: "customer",
  USER: "user",
  MANAGER: "manager",
  OPERATOR: "operator",
};

// Bảng chuẩn nằm ở utils/roles.js (thuần JS, có test); ở đây đổi tên khóa ra giá trị quyền.
export const DEFAULT_ROLE_PERMISSIONS = Object.fromEntries(
  Object.entries(ROLE_PERMISSION_KEYS).map(([role, keys]) => [role, keys.map((key) => PERMISSIONS[key])])
);

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
};
