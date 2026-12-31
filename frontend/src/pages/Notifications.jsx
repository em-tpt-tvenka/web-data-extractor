import { useState } from "react";
import { useNavigate } from "react-router-dom";
import Alert from "../components/Alert.jsx";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import LoadingSpinner from "../components/LoadingSpinner.jsx";
import NotificationItem from "../components/NotificationItem.jsx";
import PageLayout from "../components/PageLayout.jsx";
import SegmentedControl from "../components/SegmentedControl.jsx";
import { BellIcon } from "../components/icons.jsx";
import { NOTIFICATION_KINDS } from "../lib/notifications.js";

const FILTERS = [{ value: "all", label: "All" }, { value: "unread", label: "Unread" }, ...NOTIFICATION_KINDS];

/** Every notification. `feed`: what App.jsx's useNotifications returns. */
export default function Notifications({ feed }) {
  const { notifications, unreadCount, loading, failedSources, markRead, markAllRead } = feed;
  const [filter, setFilter] = useState("all");
  const navigate = useNavigate();

  const matches = (value) =>
    notifications.filter((n) => value === "all" || (value === "unread" ? !n.read : n.kind === value));
  const shown = matches(filter);

  function open(notification) {
    markRead(notification.id);
    navigate(notification.to);
  }

  return (
    <PageLayout
      title="Notifications"
      description="Jobs waiting for you, finished and failed jobs, access anomalies, reports and guidance documents."
    >
      {failedSources.length > 0 && (
        <Alert tone="error">
          Could not load the latest {failedSources.join(", ")}. The list may be incomplete.
        </Alert>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl
          label="Notifications to show"
          value={filter}
          onChange={setFilter}
          options={FILTERS.map((f) => ({ value: f.value, label: `${f.label} (${matches(f.value).length})` }))}
        />
        <Button
          size="sm" variant="secondary" onClick={markAllRead}
          disabled={unreadCount === 0}
        >
          Mark all as read
        </Button>
      </div>

      <div className="rounded-xl bg-white border border-violet/20 relative flex-1 min-h-[16rem] overflow-y-auto">
        {shown.length > 0 ? (
          <ul className="divide-y divide-violet/10">
            {shown.map((n) => (
              <li key={n.id}><NotificationItem notification={n} onOpen={open} /></li>
            ))}
          </ul>
        ) : loading ? (
          <LoadingSpinner label="Loading notifications…" />
        ) : (
          <EmptyState icon={BellIcon} message="No notifications here." />
        )}
      </div>
    </PageLayout>
  );
}
