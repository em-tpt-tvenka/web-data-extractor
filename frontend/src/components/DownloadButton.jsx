import { useState } from "react";
import Button from "./Button.jsx";
import { downloadFile } from "../api/client.js";

/** Saves `url` as a file without leaving the page. `onError(message)` gets
 * the server's reason if it can't; null when a new attempt starts. */
export default function DownloadButton({ url, onError, children, ...props }) {
  const [busy, setBusy] = useState(false);

  async function download() {
    setBusy(true);
    onError(null);
    try {
      await downloadFile(url);
    } catch (err) {
      onError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return <Button size="sm" variant="secondary" disabled={busy} aria-busy={busy} onClick={download} {...props}>{children}</Button>;
}
