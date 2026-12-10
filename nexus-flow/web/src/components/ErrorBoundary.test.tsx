import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ErrorBoundary from "./ErrorBoundary";
import NotFoundPage from "../pages/NotFound";

describe("ErrorBoundary", () => {
  it("渲染崩溃时显示错误面板而不是白屏", () => {
    // React 会在错误边界接住之前把组件栈打到 console.error，压掉测试噪音。
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const Boom = () => {
      throw new Error("render exploded");
    };

    render(
      <ErrorBoundary label="测试页">
        <Boom />
      </ErrorBoundary>,
    );

    expect(screen.getByText("这个页面没能正常显示")).toBeTruthy();
    expect(screen.getByText(/render exploded/)).toBeTruthy();
    expect(screen.getByText("重试")).toBeTruthy();
    spy.mockRestore();
  });

  it("正常子树不受影响", () => {
    render(
      <ErrorBoundary>
        <p>healthy</p>
      </ErrorBoundary>,
    );
    expect(screen.getByText("healthy")).toBeTruthy();
  });
});

describe("NotFoundPage", () => {
  it("给出 404 提示与返回入口", () => {
    render(
      <MemoryRouter>
        <NotFoundPage />
      </MemoryRouter>,
    );
    expect(screen.getByText(/404/)).toBeTruthy();
    expect(screen.getByText("回到概览")).toBeTruthy();
  });
});
