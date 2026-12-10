import { Component, type ErrorInfo, type ReactNode } from "react";

type Props = {
  children: ReactNode;
  /** 出错区域的名字，便于用户报告是哪一页崩了。 */
  label?: string;
};

type State = { error: Error | null; info: string };

/**
 * 路由级错误边界。没有它时任意页面的渲染异常会让整个控制台白屏，
 * 用户只能通过刷新页面恢复——而刷新往往再次触发同一个错误。
 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null, info: "" };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // 保留组件栈但不把整个栈塞给用户；控制台可用于排障。
    console.error(`[nexusflow-console] ${this.props.label ?? "page"} crashed`, error, info);
    this.setState({ info: info.componentStack?.split("\n").slice(0, 6).join("\n") ?? "" });
  }

  private reset = () => {
    this.setState({ error: null, info: "" });
  };

  render() {
    const { error, info } = this.state;
    if (!error) return this.props.children;

    return (
      <div className="flex min-h-[60vh] items-center justify-center px-4">
        <div className="panel w-full max-w-lg p-6">
          <p className="text-[10px] uppercase tracking-widest text-rose-400">
            {this.props.label ?? "页面"} · 运行时错误
          </p>
          <h2 className="mt-2 text-base font-semibold text-slate-100">
            这个页面没能正常显示
          </h2>
          <p className="mt-2 text-xs leading-relaxed text-slate-400">
            其余功能不受影响。你可以重试当前页面；如果反复出现，请把下面的错误信息反馈给管理员。
          </p>
          <pre className="mt-4 max-h-40 overflow-auto rounded-lg border border-white/5 bg-ink-950 p-3 text-[10px] leading-relaxed text-rose-300">
            {error.message || String(error)}
            {info ? `\n\n${info}` : ""}
          </pre>
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              onClick={this.reset}
              className="rounded-lg bg-accent px-3.5 py-2 text-xs font-medium text-ink-950 transition hover:bg-accent/90"
            >
              重试
            </button>
            <button
              type="button"
              onClick={() => window.location.assign("/admin/engine/")}
              className="rounded-lg border border-white/10 px-3.5 py-2 text-xs text-slate-300 transition hover:border-accent/40"
            >
              回到概览
            </button>
          </div>
        </div>
      </div>
    );
  }
}
