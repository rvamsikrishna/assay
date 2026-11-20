import { Component, type ErrorInfo, type ReactNode } from "react";

interface State {
  error: Error | null;
}

/** A page that fails to draw says so, instead of leaving a blank screen. */
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  override state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  override componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(error, info.componentStack);
  }

  override render(): ReactNode {
    const { error } = this.state;
    if (error === null) return this.props.children;
    return (
      <main className="page">
        <section className="card empty-state" role="alert">
          <h1>This page could not be shown</h1>
          <p className="sub">
            If you updated Assay, stop <code>assay serve</code> and start it again: the page may be newer than the
            running server.
          </p>
          <p className="mono xs muted">{error.message}</p>
          <button
            type="button"
            className="btn"
            onClick={() => {
              window.location.reload();
            }}
          >
            Reload
          </button>
        </section>
      </main>
    );
  }
}
