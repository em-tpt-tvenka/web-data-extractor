import { Routes, Route } from "react-router-dom";
import Sidebar from "./components/Sidebar.jsx";
import Header from "./components/Header.jsx";
import InterventionPopup from "./components/InterventionPopup.jsx";
import Overview from "./pages/Overview.jsx";
import NewExtraction from "./pages/NewExtraction.jsx";
import JobsMonitor from "./pages/JobsMonitor.jsx";
import DataExplorer from "./pages/DataExplorer.jsx";
import AnalyticsReports from "./pages/AnalyticsReports.jsx";
import Platforms from "./pages/Platforms.jsx";
import PlatformDetail from "./pages/PlatformDetail.jsx";
import CaptchaAccess from "./pages/CaptchaAccess.jsx";
import ReportGuidance from "./pages/ReportGuidance.jsx";
import { useInterventions } from "./lib/useInterventions.js";

export default function App() {
  const { interventions, refresh } = useInterventions();

  return (
    <div className="h-screen bg-lilac flex overflow-hidden">
      <Sidebar />
      <div className="flex-1 min-w-0 h-screen flex flex-col overflow-hidden">
        <Header interventionCount={interventions.length} />
        <div className="flex-1 overflow-y-auto">
          <main className="px-6 py-5">
            <Routes>
              <Route path="/" element={<Overview />} />
              <Route path="/new-extraction" element={<NewExtraction />} />
              <Route path="/jobs" element={<JobsMonitor />} />
              <Route path="/data-explorer" element={<DataExplorer />} />
              <Route path="/analytics" element={<AnalyticsReports />} />
              <Route path="/report-guidance" element={<ReportGuidance />} />
              <Route path="/platforms" element={<Platforms />} />
              <Route path="/platforms/:platform" element={<PlatformDetail />} />
              <Route path="/captcha" element={<CaptchaAccess />} />
            </Routes>
          </main>
        </div>
      </div>
      <InterventionPopup interventions={interventions} onRefresh={refresh} />
    </div>
  );
}
