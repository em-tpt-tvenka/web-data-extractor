import { Component } from "react";
import Button from "./Button.jsx";
import EmptyState from "./EmptyState.jsx";

/** Keeps the menu usable when one page crashes or its code fails to load
 * (e.g. after a new deployment). App.jsx keys it by route, so moving to
 * another page clears the error. */
export default class ErrorBoundary extends Component {
  state = { error: null };

  static getDerivedStateFromError(error) {
    return { error };
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <EmptyState
        title="This page could not be shown"
        message={this.state.error.message}
        action={<Button onClick={() => window.location.reload()}>Reload</Button>}
      />
    );
  }
}
