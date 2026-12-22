import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { BellIcon, TrendUpIcon } from "./icons.jsx";

export default function Header({ interventionCount = 0 }) {
  const [healthy, setHealthy] = useState(null);
  const navigate = useNavigate();

  useEffect(() => {
    let cancelled = false;
    fetch("/health")
      .then((r) => r.json())
      .then((d) => !cancelled && setHealthy(d.status === "ok"))
      .catch(() => !cancelled && setHealthy(false));
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <header className="flex items-center justify-between bg-lavender/40 border-b border-violet/20 px-6 py-3">
      <div className="flex items-center gap-2.5">
        <div className="w-9 h-9 rounded-xl bg-violet/20 flex items-center justify-center text-plum">
          <TrendUpIcon width={18} height={18} />
        </div>
        <div>
          <h1 className="text-base font-bold leading-tight text-plum">DATAVANTIS AI</h1>
          <p className="text-[10px] tracking-widest text-plum/60 font-medium">
            DATA INTELLIGENCE PLATFORM
          </p>
        </div>
      </div>
      <div className="flex items-center gap-3">
        <span
          className={`text-[11px] font-semibold px-2.5 py-1 rounded-full ${
            healthy === null
              ? "bg-plum/10 text-plum/50"
              : healthy
              ? "bg-emerald-100 text-emerald-700"
              : "bg-red-100 text-red-700"
          }`}
          title="Live /health check"
        >
          {healthy === null ? "CHECKING" : healthy ? "API ONLINE" : "API DOWN"}
        </span>
        <button
          className="relative text-plum/60 hover:text-plum"
          aria-label={interventionCount > 0
            ? `${interventionCount} action${interventionCount === 1 ? "" : "s"} needed`
            : "Notifications"}
          onClick={() => navigate("/captcha")}
        >
          <BellIcon />
          {interventionCount > 0 && (
            <span className="absolute -top-1.5 -right-1.5 min-w-[18px] h-[18px] px-1 rounded-full bg-coral text-white text-[10px] font-bold flex items-center justify-center">
              {interventionCount > 9 ? "9+" : interventionCount}
            </span>
          )}
        </button>
      </div>
    </header>
  );
}
