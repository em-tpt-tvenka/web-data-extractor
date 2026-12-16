import { Routes, Route } from "react-router-dom";
import Sidebar from "./components/Sidebar.jsx";
import Header from "./components/Header.jsx";
import Overview from "./pages/Overview.jsx";
import NewExtraction from "./pages/NewExtraction.jsx";
import JobsMonitor from "./pages/JobsMonitor.jsx";
import DataExplorer from "./pages/DataExplorer.jsx";
import AnalyticsReports from "./pages/AnalyticsReports.jsx";
import Platforms from "./pages/Platforms.jsx";
import CaptchaAccess from "./pages/CaptchaAccess.jsx";
import SystemOperations from "./pages/SystemOperations.jsx";

export default function App() {
  return (
    <div className="min-h-screen bg-lilac flex">
      <Sidebar />
      <div className="flex-1 min-w-0">
        <Header />
        <main className="px-8 py-8 max-w-6xl">
          <Routes>
            <Route path="/" element={<Overview />} />
            <Route path="/new-extraction" element={<NewExtraction />} />
            <Route path="/jobs" element={<JobsMonitor />} />
            <Route path="/data-explorer" element={<DataExplorer />} />
            <Route path="/analytics" element={<AnalyticsReports />} />
            <Route path="/platforms" element={<Platforms />} />
            <Route path="/captcha" element={<CaptchaAccess />} />
            <Route path="/system" element={<SystemOperations />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
