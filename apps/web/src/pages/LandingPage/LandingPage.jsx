import React from "react";
import { useNavigate, Link } from "react-router-dom";
import avatar from "../../assets/picture/water.png";

const LandingPage = () => {
  const navigate = useNavigate();
  const handleClick = (value) => {
    navigate(`/login/${value}`);
  };

  return (
    <div className="relative w-full min-h-screen flex items-center justify-center overflow-hidden bg-gradient-to-br from-brand-700 to-brand-accent">
      <div className="absolute top-[-10%] left-[-5%] w-1/3 h-1/3 rounded-full bg-white/10 blur-xl" />
      <div className="absolute bottom-[-10%] right-[-5%] w-1/2 h-1/2 rounded-full bg-white/10 blur-xl" />

      <div className="relative z-10 flex flex-col md:flex-row w-full max-w-5xl mx-auto p-6">
        <div className="w-full md:w-1/2 flex flex-col justify-center items-center md:items-start text-white mb-8 md:mb-0 md:pr-10">
          <div className="flex items-center mb-6">
            <div className="flex font-bold text-4xl">
              <span className="text-brand-100">Smart</span>
              <span className="text-white">Water</span>
            </div>
          </div>

          <div className="hidden md:block mt-10">
            <img
              src={avatar}
              alt="Biểu tượng SmartWater"
              className="w-64 h-64 object-cover rounded-full border-4 border-white shadow-2xl"
            />
          </div>
        </div>

        <div className="w-full md:w-1/2">
          <div className="bg-surface rounded-2xl p-6 sm:p-8 shadow-2xl border border-border">
            <div className="flex flex-col items-center">
              <div className="md:hidden mb-8">
                <img
                  src={avatar}
                  alt="Biểu tượng SmartWater"
                  className="w-36 h-36 object-cover rounded-full border-4 border-brand-600 shadow-lg"
                />
              </div>

              <h1 className="text-3xl sm:text-5xl text-brand-700 font-semibold">
                Đăng nhập
              </h1>
              <p className="text-lg sm:text-2xl font-semibold text-ink-muted mb-8 mt-2">
                với tư cách
              </p>

              <div className="w-full space-y-5 mb-8">
                <button
                  type="button"
                  onClick={() => handleClick("customer")}
                  className="w-full py-4 px-6 bg-surface border-2 border-brand-600 text-brand-700 rounded-2xl
                  text-lg font-medium hover:bg-brand-50 transition-all duration-300 shadow-sm hover:shadow-md
                  focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-2"
                >
                  Khách hàng
                </button>

                <button
                  type="button"
                  onClick={() => handleClick("admin")}
                  className="w-full py-4 px-6 bg-brand-600 text-white rounded-2xl
                  text-lg font-medium hover:bg-brand-700 transition-all duration-300 shadow-md hover:shadow-lg
                  focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 focus-visible:ring-offset-2"
                >
                  Quản trị viên
                </button>
              </div>

              <Link
                to="/register"
                className="text-base font-medium text-brand-700 hover:text-brand-800 hover:underline focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500 rounded px-1"
              >
                Yêu cầu đăng ký tài khoản!
              </Link>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export default LandingPage;
