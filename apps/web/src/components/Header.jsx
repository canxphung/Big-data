import React from "react";
import { Link } from "react-router-dom";
import { LogOut } from "lucide-react";
import logo from "../assets/picture/water.png";
import { useAuth } from "../contexts/authContextStore";

const Header = ({ actions = null }) => {
  const { logout } = useAuth();

  const handleLogout = () => {
    logout();
  };

  return (
    <header className="sticky top-0 z-30 border-b border-gray-700 bg-gray-800 px-3 py-3 pl-14 text-white sm:px-4 md:pl-6">
      <div className="container mx-auto flex items-center justify-between gap-2 sm:gap-3">
        <div className="flex min-w-0 items-center gap-2 sm:gap-2.5">
          <Link
            to="/about"
            aria-label="Giới thiệu SmartWater"
            className="shrink-0 rounded focus-visible:outline-white"
          >
            <img src={logo} alt="Logo SmartWater" className="h-8 w-8 object-contain sm:h-9 sm:w-9" />
          </Link>
          <Link
            to="/"
            className="truncate rounded text-base font-bold tracking-tight hover:text-brand-200 focus-visible:outline-white sm:text-lg"
          >
            SmartWater
          </Link>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {actions}
          <button
            type="button"
            onClick={handleLogout}
            className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg bg-red-600 px-2.5 py-2 text-sm font-medium text-white transition-colors hover:bg-red-500 focus-visible:outline-white sm:gap-2 sm:px-3"
          >
            <LogOut size={16} aria-hidden="true" />
            <span>Đăng xuất</span>
          </button>
        </div>
      </div>
    </header>
  );
};

export default Header;
