import { Component, type ReactNode } from "react";

/** A chart that throws shows a note in its own box. Orders, positions and the other chart keep working. */
export class ChartGuard extends Component<{ children: ReactNode; name: string }, { error: string }> {
  state = { error: "" };

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error.message : String(error) };
  }

  componentDidCatch(error: unknown) {
    console.error("Chart %s failed", this.props.name, error);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <section className="pane chart-failed">
        <div className="plot-empty">
          <p>This chart hit an error and stopped. Orders and the rest of the desk still work.</p>
          <p className="faint">{this.state.error}</p>
          <button className="btn" onClick={() => this.setState({ error: "" })}>
            Reload chart
          </button>
        </div>
      </section>
    );
  }
}
