import { Suspense, lazy, useEffect, useState } from "react";
import { Routes, Route, useLocation, useNavigate } from "react-router-dom";
import Sidebar from "./components/Sidebar.jsx";
import Header from "./components/Header.jsx";
import Button from "./components/Button.jsx";
import EmptyState from "./components/EmptyState.jsx";
import ErrorBoundary from "./components/ErrorBoundary.jsx";
import InterventionPopup from "./components/InterventionPopup.jsx";
import LoadingSpinner from "./components/LoadingSpinner.jsx";
import { PageTitleSlot } from "./components/PageLayout.jsx";
import { useInterventions } from "./lib/useInterventions.js";
import { useNotifications } from "./lib/useNotifications.js";

// Each page is its own file, downloaded when it is first opened.
const Overview = lazy(() => import("./pages/Overview.jsx"));
const NewExtraction = lazy(() => import("./pages/NewExtraction.jsx"));
const JobsMonitor = lazy(() => import("./pages/JobsMonitor.jsx"));
const DataExplorer = lazy(() => import("./pages/DataExplorer.jsx"));
const AnalyticsReports = lazy(() => import("./pages/AnalyticsReports.jsx"));
const Platforms = lazy(() => import("./pages/Platforms.jsx"));
const PlatformDetail = lazy(() => import("./pages/PlatformDetail.jsx"));
const CaptchaAccess = lazy(() => import("./pages/CaptchaAccess.jsx"));
const ReportGuidance = lazy(() => import("./pages/ReportGuidance.jsx"));
const Notifications = lazy(() => import("./pages/Notifications.jsx"));

function NotFound() {
  const navigate = useNavigate();
  return (
    <EmptyState
      title="Page not found"
      message="This address does not match any page."
      action={<Button onClick={() => navigate("/")}>Go to Overview</Button>}
    />
  );
}

export default function App() {
  const { interventions, refresh } = useInterventions();
  const feed = useNotifications(interventions);
  const { pathname } = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);
  const [titleSlot, setTitleSlot] = useState(null);

  // A new page starts with the (small screen) menu closed.
  useEffect(() => {
    setMenuOpen(false);
  }, [pathname]);

  return (
    <div className="h-screen bg-lilac flex overflow-hidden">
      <Sidebar open={menuOpen} onClose={() => setMenuOpen(false)} />
      <div className="flex-1 min-w-0 h-screen flex flex-col overflow-hidden">
        <Header feed={feed} titleRef={setTitleSlot} onMenu={() => setMenuOpen(true)} />
        {/* Each page scrolls inside its own PageLayout. */}
        <main className="flex-1 min-h-0">
          <PageTitleSlot.Provider value={titleSlot}>
            <ErrorBoundary key={pathname}>
              <Suspense fallback={<LoadingSpinner label="Loading page…" />}>
                <Routes>
                  <Route path="/" element={<Overview />} />
                  <Route path="/new-extraction" element={<NewExtraction />} />
                  <Route path="/jobs" element={<JobsMonitor />} />
                  <Route path="/data-explorer" element={<DataExplorer />} />
                  <Route path="/analytics" element={<AnalyticsReports />} />
                  <Route path="/report-guidance" element={<ReportGuidance />} />
                  <Route path="/platforms" element={<Platforms />} />
                  <Route path="/platforms/:platform" element={<PlatformDetail />} />
                  <Route path="/captcha" element={<CaptchaAccess challenges={interventions} onRefresh={refresh} />} />
                  <Route path="/notifications" element={<Notifications feed={feed} />} />
                  <Route path="*" element={<NotFound />} />
                </Routes>
              </Suspense>
            </ErrorBoundary>
          </PageTitleSlot.Provider>
        </main>
      </div>
      {/* The CAPTCHA page already lists the same requests. */}
      {pathname !== "/captcha" && <InterventionPopup interventions={interventions} />}
    </div>
  );
}
