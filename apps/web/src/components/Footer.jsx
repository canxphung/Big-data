import React from "react";
import { Link } from "react-router-dom";
import { Facebook, Twitter, Linkedin } from "lucide-react";
import logo from "../assets/picture/water.png";

const Footer = () => {
  return (
    <footer className="bg-gray-700 py-4 text-white">
      <div className="container mx-auto px-4">
        <div className="flex flex-col items-center justify-between gap-3 sm:flex-row">
          <div className="flex items-center">
            <img src={logo} alt="Logo SmartWater" className="mr-3 h-9 w-9 object-contain" />
            <p className="text-lg font-bold">SmartWater</p>
          </div>

          <div className="flex space-x-4">
            <a href="#footer-facebook" aria-label="Facebook SmartWater" className="text-gray-300 hover:text-brand-400 focus-visible:outline-white rounded p-1">
              <Facebook size={20} aria-hidden="true" />
            </a>
            <a href="#footer-twitter" aria-label="Twitter SmartWater" className="text-gray-300 hover:text-brand-400 focus-visible:outline-white rounded p-1">
              <Twitter size={20} aria-hidden="true" />
            </a>
            <a href="#footer-linkedin" aria-label="LinkedIn SmartWater" className="text-gray-300 hover:text-brand-400 focus-visible:outline-white rounded p-1">
              <Linkedin size={20} aria-hidden="true" />
            </a>
          </div>

          <nav aria-label="Liên kết chân trang">
            <ul className="flex flex-wrap justify-center gap-4 text-xs">
              <li>
                <Link to="/about" className="text-gray-300 hover:text-brand-200 focus-visible:outline-white rounded">
                  Giới thiệu
                </Link>
              </li>
              <li>
                <a href="mailto:info@smartwater.com" className="text-gray-300 hover:text-brand-200 focus-visible:outline-white rounded">
                  Liên hệ
                </a>
              </li>
            </ul>
          </nav>
        </div>

        <div className="mt-2 text-center text-xs text-gray-300">
          &copy; 2026 SmartWater. Bảo lưu mọi quyền.
        </div>
      </div>
    </footer>
  );
};

export default Footer;
