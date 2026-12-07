import React from "react";
import { Link } from "react-router-dom";
import { LogOut } from "lucide-react";
import logo from "../assets/picture/water.png";
import { useAuth } from "../contexts/authContextStore";

const Header = () => {
  const { logout } = useAuth();

  const handleLogout = () => {
    logout();
  };

  return (
    <header className="sticky top-0 z-30 border-b border-gray-700 bg-gray-800 px-4 py-3 pl-14 text-white md:pl-6">
      <div className="container mx-auto flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <Link
            to="/about"
            aria-label="Giới thiệu SmartWater"
            className="shrink-0 rounded focus-visible:outline-white"
          >
            <img src={logo} alt="Logo SmartWater" className="h-9 w-9 object-contain" />
          </Link>
          <Link
            to="/"
            className="truncate text-lg font-bold tracking-tight hover:text-brand-200 focus-visible:outline-white rounded"
          >
            SmartWater
          </Link>
        </div>

        <button
          type="button"
          onClick={handleLogout}
          className="inline-flex shrink-0 items-center gap-2 whitespace-nowrap rounded-lg bg-red-600 px-3 py-2 text-sm font-medium text-white transition-colors hover:bg-red-500 focus-visible:outline-white"
        >
          <LogOut size={16} aria-hidden="true" />
          <span>Đăng xuất</span>
        </button>
      </div>
    </header>
  );
};

export default Header;
