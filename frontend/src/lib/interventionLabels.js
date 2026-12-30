import { toUTCDate } from "./formatTime.js";

// Human-readable labels for app.captcha.models.InterventionType values,
// written into CaptchaChallenge.challenge_type. Same pattern as Badge.jsx's
// STATUS_LABELS. Falls back to the raw value (title-cased) for anything
// unmapped, so a future backend-only addition never renders blank.
export const INTERVENTION_TYPE_LABELS = {
  AUTHENTICATION_REQUIRED: "Login required",
  OTP_REQUIRED: "Verification code required",
  CAPTCHA_REQUIRED: "CAPTCHA",
  ACCOUNT_CHECKPOINT: "Account checkpoint",
  ADDITIONAL_VERIFICATION_REQUIRED: "Additional verification",
  ACCESS_RESTRICTED: "Access restricted",
  RATE_LIMITED: "Rate limited",
  SESSION_EXPIRED: "Session expired",
};

export function interventionTypeLabel(value) {
  if (!value) return "—";
  return INTERVENTION_TYPE_LABELS[value] || value.replaceAll("_", " ");
}

export function remainingTime(deadlineAt) {
  if (!deadlineAt) return null;
  const ms = toUTCDate(deadlineAt).getTime() - Date.now();
  if (ms <= 0) return "expired";
  const minutes = Math.floor(ms / 60000);
  const seconds = Math.floor((ms % 60000) / 1000);
  return minutes > 0 ? `${minutes}m ${seconds}s` : `${seconds}s`;
}
