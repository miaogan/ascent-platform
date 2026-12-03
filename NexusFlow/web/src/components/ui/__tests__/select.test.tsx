import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { Select } from "../Select";

const OPTIONS = [
  { value: "a", label: "选项 A" },
  { value: "b", label: "选项 B" },
  { value: "c", label: "选项 C" },
];

function mockMatchMedia(matches: boolean): void {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia;
}

beforeEach(() => {
  mockMatchMedia(false);
  Element.prototype.scrollIntoView = vi.fn();
});

describe("Select（桌面自绘）", () => {
  it("↓ + Enter 选择下一项，并维护 aria-activedescendant", () => {
    const onChange = vi.fn();
    render(<Select value="a" options={OPTIONS} onChange={onChange} ariaLabel="选择" />);
    const trigger = screen.getByRole("button", { name: "选择" });

    fireEvent.click(trigger);
    expect(screen.queryByRole("listbox")).not.toBeNull();
    expect(trigger.getAttribute("aria-activedescendant")).toContain("-opt-0");

    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    expect(trigger.getAttribute("aria-activedescendant")).toContain("-opt-1");
    fireEvent.keyDown(trigger, { key: "Enter" });
    expect(onChange).toHaveBeenCalledWith("b");
  });

  it("Home / End 跳到首尾，Esc 与 Tab 关闭弹层", () => {
    const onChange = vi.fn();
    render(<Select value="a" options={OPTIONS} onChange={onChange} ariaLabel="选择" />);
    const trigger = screen.getByRole("button", { name: "选择" });

    fireEvent.click(trigger);
    fireEvent.keyDown(trigger, { key: "End" });
    fireEvent.keyDown(trigger, { key: "Enter" });
    expect(onChange).toHaveBeenLastCalledWith("c");

    fireEvent.click(trigger);
    fireEvent.keyDown(trigger, { key: "Home" });
    fireEvent.keyDown(trigger, { key: "Enter" });
    expect(onChange).toHaveBeenLastCalledWith("a");

    fireEvent.click(trigger);
    fireEvent.keyDown(trigger, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();

    fireEvent.click(trigger);
    fireEvent.keyDown(trigger, { key: "Tab" });
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("跳过 disabled 选项", () => {
    const onChange = vi.fn();
    render(
      <Select
        value="a"
        options={[OPTIONS[0], { value: "x", label: "禁用", disabled: true }, OPTIONS[2]]}
        onChange={onChange}
        ariaLabel="选择"
      />,
    );
    const trigger = screen.getByRole("button", { name: "选择" });
    fireEvent.click(trigger);
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    fireEvent.keyDown(trigger, { key: "Enter" });
    expect(onChange).toHaveBeenCalledWith("c");
  });
});

describe("Select（粗指针原生回退）", () => {
  it("matchMedia 命中时渲染原生 select", () => {
    mockMatchMedia(true);
    const onChange = vi.fn();
    render(<Select value="a" options={OPTIONS} onChange={onChange} ariaLabel="选择" />);

    expect(screen.queryByRole("button", { name: "选择" })).toBeNull();
    const native = screen.getByRole("combobox", { name: "选择" });
    fireEvent.change(native, { target: { value: "b" } });
    expect(onChange).toHaveBeenCalledWith("b");
  });
});
